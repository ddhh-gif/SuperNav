"""Run and score the OVON cohort from one explicit configuration."""

import argparse
import copy
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

from supernav.evaluation.objectnav.score_hm3d import (
    CRITERION_VIEWPOINT_GEODESIC, L_SOURCE_VIEWPOINT_GEODESIC,
    MTU3D_UNREACHABLE_EPISODES, NavmeshGeodesic, load_goal_geometry, score_run,
)
from supernav.experiments.config import load_experiment_config
from supernav.runtime.config import load_instruction_manifest, slugify, write_json


def strip_images(value):
    if isinstance(value, list):
        return sum(strip_images(child) for child in value)
    if not isinstance(value, dict):
        return 0
    removed = 0
    if isinstance(value.get("image_url"), str) and value["image_url"].startswith("data:image/"):
        value["image_url"] = None
        removed += 1
    mime = value.get("mimeType") or value.get("mime_type") or ""
    if mime.startswith("image/") and isinstance(value.get("data"), str):
        value["data"] = None
        removed += 1
    if removed:
        value["image_removed_after_scoring"] = True
    return removed + sum(strip_images(child) for child in value.values())


def cleanup(run, session, visuals, success):
    home = run / "codex_project/.codex_home"
    if success:
        for path in (run / "codex_session.jsonl", run / "raw.jsonl", run / "canonical.jsonl",
                     *home.glob("sessions/**/*.jsonl")):
            if not path.is_file():
                continue
            temp = path.with_suffix(path.suffix + ".pruning")
            with path.open() as source, temp.open("w") as target:
                for line in source:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        target.write(line)
                        continue
                    target.write(json.dumps(event, ensure_ascii=False) + "\n" if strip_images(event) else line)
            temp.replace(path)
        if session == Path(session).name:
            for path in (visuals / session).rglob("*"):
                if not path.is_symlink() and path.is_file() and path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
                    path.unlink()
    if home.is_dir():
        for path in home.glob("*.sqlite*"):
            if path.is_file() and not path.is_symlink():
                path.unlink()
        for name in ("cache", "plugins", "tmp", "shell_snapshots"):
            path = home / name
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    cfg = load_experiment_config(parser.parse_args().config)
    root = Path(cfg["workspace_root"]).resolve()
    out = Path(cfg["output_dir"]).resolve()
    visuals = Path(cfg["visuals_root"]).resolve()
    scenes = Path(cfg["scoring"]["scenes_root"]).resolve()
    if cfg["scoring"]["protocol"] != "mtu3d-replica":
        raise ValueError("OVON runner requires explicit mtu3d-replica scoring")
    workers = cfg["workers"]
    if "port" in cfg["bridge"] or "HAB_GPU_DEVICE_ID" in cfg["mcp"]["environment"]:
        raise ValueError("Declare worker GPU and bridge port only in workers")
    ids = cfg["selection"]["task_ids"]
    if not ids or len(ids) != len(set(ids)):
        raise ValueError("Supply the explicit cohort task IDs")
    thresholds = cfg["scoring"]["success_distances"]
    if thresholds != [0.25, 1.0]:
        raise ValueError("OVON Table 2 uses 0.25 m and 1.0 m")
    rows = {
        slugify(row["task_id"]): row
        for row in load_instruction_manifest(Path(cfg["instructions_file"]))["instructions"]
    }
    if set(ids) - rows.keys():
        raise ValueError("Cohort contains unknown task IDs")
    out.mkdir(parents=True, exist_ok=True)
    visuals.mkdir(parents=True, exist_ok=True)
    score_log = out / "scores.jsonl"
    scores = {}
    if score_log.is_file():
        for line in score_log.open():
            item = json.loads(line)
            scores[item["task_id"]] = item["scores"]
    geodesic = NavmeshGeodesic(scenes)
    goals = {}

    def update():
        for path in sorted((out / "runs").glob("**/default_*/metrics.json")):
            run = path.parent
            try:
                metrics = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            task = metrics["task_id"]
            session = metrics.get("session_id")
            if task in scores or task not in ids:
                continue
            if (metrics.get("returncode") not in (0, 124) or not session
                    or not (run / "manifest.json").is_file()
                    or not (visuals / f"{session}.trajectory.json").is_file()):
                continue
            row = rows[task]
            key = (row["source_episode"], row["goal_key"])
            if key not in goals:
                goals[key] = load_goal_geometry(*key)[1]
            unreachable = (row["scene"], row["ground_truth"].get("mtu3d_episode_index")) in MTU3D_UNREACHABLE_EPISODES
            result = {
                str(t): score_run(
                    run, row, goals[key], geodesic, visuals,
                    criterion=CRITERION_VIEWPOINT_GEODESIC, success_distance=t,
                    l_source=L_SOURCE_VIEWPOINT_GEODESIC, stop_required=False,
                    unreachable_freebie=unreachable,
                )
                for t in thresholds
            }
            with score_log.open("a") as file:
                file.write(json.dumps({"task_id": task, "scores": result}) + "\n")
            scores[task] = result
            cleanup(run, session, visuals, result["0.25"]["success"])
            print("scored", len(scores), "/", len(ids), task, flush=True)
        pending = [task for task in ids if task not in scores]
        progress = {"completed": len(scores), "scored": len(scores), "pending": pending}
        for t in thresholds:
            if scores:
                records = [v[str(t)] for v in scores.values()]
                progress[str(t)] = {
                    "sr": sum(x["success"] for x in records) / len(records),
                    "spl": sum(x["spl"] for x in records) / len(records),
                }
        write_json(out / "progress.json", progress)
        return pending

    round_id = 0
    while (out / f"batch-{round_id}").exists():
        round_id += 1
    pending = update()
    while pending:
        previous = len(scores)
        jobs = []
        for index, worker in enumerate(workers):
            tasks = pending[index::len(workers)]
            if not tasks:
                continue
            lane = out / f"batch-{round_id}" / f"lane-{index}"
            lane.mkdir(parents=True)
            lane_cfg = copy.deepcopy(cfg)
            lane_cfg.pop("workers")
            lane_cfg["output_dir"] = str(out / "runs" / f"batch-{round_id}" / f"lane-{index}")
            lane_cfg["mcp"]["environment"]["HAB_GPU_DEVICE_ID"] = str(worker["gpu_id"])
            lane_cfg["bridge"]["port"] = worker["bridge_port"]
            lane_cfg["selection"]["task_ids"] = tasks
            lane_cfg["selection"]["sweep_id"] = f'{cfg["selection"]["sweep_id"]}-{round_id}-{index}'
            write_json(lane / "experiment.json", lane_cfg)
            command = ["setsid", "nohup", cfg["environment"]["python"], "-u", "-m", "supernav", "run",
                       "--config", str(lane / "experiment.json")]
            with (lane / "run.log").open("w") as log:
                job = subprocess.Popen(command, cwd=root, stdin=subprocess.DEVNULL, stdout=log,
                                       stderr=subprocess.STDOUT)
            (lane / "pid").write_text(str(job.pid) + "\n")
            print(lane.name, "GPU", worker["gpu_id"], "PID", job.pid, "tasks", len(tasks), flush=True)
            jobs.append((lane, job))
        while any(job.poll() is None for _, job in jobs):
            update()
            time.sleep(5)
        for lane, job in jobs:
            (lane / "exit").write_text(str(job.wait()) + "\n")
        pending = update()
        if len(scores) == previous:
            raise RuntimeError("No episodes completed in the batch; inspect the lane logs before resuming")
        round_id += 1
    for t in thresholds:
        subprocess.run([
            cfg["environment"]["python"], "-m", "supernav", "score-objectnav", "--mtu3d-replica",
            "--success-distance", str(t), "--runs-root", str(out / "runs"),
            "--instructions", cfg["instructions_file"], "--scenes-root", str(scenes),
            "--visuals-root", str(visuals), "--out-json", str(out / f"score-{t}.json"),
            "--out-md", str(out / f"score-{t}.md"),
        ], cwd=root, check=True)


if __name__ == "__main__":
    main()
