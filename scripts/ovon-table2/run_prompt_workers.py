"""Run OVON episodes across four independent workers."""

import json
import os
import subprocess
import sys
from itertools import islice
from pathlib import Path


def completed(run, count=None):
    with (run / "episodes/results.jsonl").open() as stream:
        return [json.loads(line) for line in islice(stream, count)]


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n")


def publish(run, rows, episodes, visuals=None):
    for row in rows:
        episode = run / "episodes" / row["run_id"]
        trajectory = run / "visuals" / f"{row['session_id']}.trajectory.json"
        if not (episode / "metrics.json").is_file() or not trajectory.is_file():
            raise SystemExit(f"Missing episode data for {row['task_id']} in {run}")
        (episodes / episode.name).symlink_to(episode, target_is_directory=True)
        if visuals is not None:
            (visuals / trajectory.name).symlink_to(trajectory)


def main():
    inputs, before, output, resume = map(Path, sys.argv[1:])
    baseline = completed(before, 40)
    task_ids = [row["task_id"] for row in baseline]
    if len(set(task_ids)) != 40 or task_ids != (resume / "task-ids.txt").read_text().splitlines():
        raise SystemExit("Baseline and original-prompt run must have the same 40 task IDs")

    baseline_episodes = output / "closeup-episodes"
    episodes = output / "episodes"
    visuals = output / "visuals"
    for folder in (baseline_episodes, episodes, visuals):
        folder.mkdir()
    publish(before, baseline, baseline_episodes)
    (output / "task-ids.txt").write_text("\n".join(task_ids) + "\n")

    reused = completed(resume)
    reused_ids = {row["task_id"] for row in reused}
    if len(reused_ids) != len(reused) or not reused_ids <= set(task_ids):
        raise SystemExit("The previous original-prompt results must belong to the 40-task cohort")
    publish(resume, reused, episodes, visuals)

    remaining = [task_id for task_id in task_ids if task_id not in reused_ids]
    snapshot = resume / "episodes/_sweeps" / resume.name / "skill_snapshot"
    if not (snapshot / "manifest.json").is_file():
        raise SystemExit(f"Missing original-prompt skill snapshot: {snapshot}")
    config = json.loads((resume / "experiment.json").read_text())
    run_workers(inputs, output, remaining, snapshot, config, reused)


def run_workers(inputs, output, remaining, snapshot, config, reused=()):
    episodes = output / "episodes"
    visuals = output / "visuals"
    episodes.mkdir(exist_ok=True)
    visuals.mkdir(exist_ok=True)
    workers = []
    assignments = {"reused": [row["task_id"] for row in reused], "workers": {}}
    gpu_ids = (7, 0, 4, 5)
    for index, gpu in enumerate(gpu_ids):
        shard = remaining[index::len(gpu_ids)]
        if not shard:
            continue
        lane = output / f"w{index + 1}"
        lane.mkdir()
        prune_port, bridge_port = 8998 + index, 19046 + index
        config["mcp"]["environment"]["HAB_GPU_DEVICE_ID"] = str(gpu)
        config["output_dir"] = str(lane / "episodes")
        config["visuals_root"] = str(lane / "visuals")
        write_json(lane / "experiment.json", config)
        (lane / "task-ids.txt").write_text("\n".join(shard) + "\n")
        assignments["workers"][lane.name] = {
            "gpu": gpu, "prune_port": prune_port, "bridge_port": bridge_port, "task_ids": shard,
        }
        external_inputs = [
            inputs / "run.sh", inputs / "codex-table2", inputs / "prune-table2.py",
            inputs / "official-scenes-root.txt", inputs / "scene-inputs.tsv",
            inputs / "table2-inputs/run-settings.json", lane / "task-ids.txt",
            inputs.parent / "activate-supernav15-server102-habitatgs033.sh",
            inputs.parent / "activate-supernav15-server102.sh",
        ]
        for task_id in shard:
            external_inputs.extend(inputs / "table2-inputs/episodes" / task_id / name
                                   for name in ("prompt.txt", "AGENTS.md"))
        env = dict(
            os.environ,
            SUPERNAV_TABLE2_RUN_DIR=str(lane),
            PRUNE_PORT=str(prune_port),
            BRIDGE_PORT=str(bridge_port),
            HAB_BENCH_RELAY_BASE_URL=f"http://127.0.0.1:{prune_port}/v1",
            SUPERNAV_PROVENANCE_INPUTS=json.dumps(
                json.loads(os.environ.get("SUPERNAV_PROVENANCE_INPUTS", "[]"))
                + [str(path) for path in external_inputs]
            ),
        )
        with (lane / "run.log").open("x") as log:
            worker = subprocess.Popen(
                ["setsid", "nohup", "bash", str(inputs / "run.sh"),
                 "--task-ids", ",".join(shard), "--skill-snapshot-root", str(snapshot)],
                env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            )
        (lane / "launch.pid").write_text(f"{worker.pid}\n")
        print(f"{lane.name}: GPU {gpu}, PID {worker.pid}, {len(shard)} episodes")
        workers.append((worker, lane, shard))
    write_json(output / "assignment.json", assignments)

    failed = []
    for worker, lane, shard in workers:
        status = worker.wait()
        print(f"{lane.name}: exit {status}")
        if not (lane / "episodes/results.jsonl").is_file():
            failed.append(lane.name)
            continue
        rows = completed(lane)
        if len(rows) != len(shard) or {row["task_id"] for row in rows} != set(shard):
            failed.append(lane.name)
            continue
        publish(lane, rows, episodes, visuals)
    if failed:
        raise SystemExit(f"Workers with incomplete results: {', '.join(failed)}")


if __name__ == "__main__":
    main()
