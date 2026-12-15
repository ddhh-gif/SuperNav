"""Run the archived-prompt OVON cohort with AstraNav NavMesh assets."""

import json
import os
import shutil
import subprocess
import sys
from collections import defaultdict
from itertools import product
from math import comb
from pathlib import Path

import run_prompt_workers as workers


def scene_overlay(inputs, astra, output, dataset):
    source = inputs / "scenes/val"
    target = output / "scenes/val"
    meshes = {}
    for path in sorted(source.rglob("*")):
        relative = path.relative_to(source)
        destination = target / relative
        if path.is_dir():
            destination.mkdir(parents=True, exist_ok=True)
        elif path.suffix == ".navmesh":
            mesh = (astra / "val" / relative).resolve(strict=True)
            destination.symlink_to(mesh)
            meshes[str(relative)] = str(mesh)
        elif path.suffix == ".json":
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, destination)
        else:
            destination.symlink_to(path.resolve(strict=True))
    workers.write_json(output / "navmesh-files.json", meshes)
    return target / dataset.name


def score(output, instructions, root, threshold, name):
    result = output / f"{name}-score-{threshold}.json"
    subprocess.run(
        [sys.executable, "-m", "supernav", "score-objectnav", "--mtu3d-replica",
         "--success-distance", threshold, "--runs-root", str(output / "episodes"),
         "--instructions", str(instructions), "--scenes-root", str(root),
         "--visuals-root", str(output / "visuals"), "--out-json", str(result),
         "--out-md", str(result.with_suffix(".md"))],
        check=True,
    )
    return json.loads(result.read_text())


def paired_effect(reference, candidate):
    before = {row["task_id"]: row for row in reference["episodes"]}
    after = {row["task_id"]: row for row in candidate["episodes"]}
    if before.keys() != after.keys():
        raise SystemExit("Paired scores must use the same task IDs")
    gains = [task for task in before if after[task]["success"] and not before[task]["success"]]
    losses = [task for task in before if before[task]["success"] and not after[task]["success"]]
    discordant = len(gains) + len(losses)
    p_mcnemar = min(1.0, 2 * sum(comb(discordant, i) for i in range(min(len(gains), len(losses)) + 1))
                    / 2 ** discordant)
    by_scene = defaultdict(lambda: [0, 0.0])
    for task, old in before.items():
        new = after[task]
        changes = by_scene[old["scene"]]
        changes[0] += int(new["success"]) - int(old["success"])
        changes[1] += new["spl"] - old["spl"]

    def scene_p(metric_index):
        deltas = [value[metric_index] for value in by_scene.values()]
        observed = abs(sum(deltas))
        return sum(abs(sum(sign * delta for sign, delta in zip(signs, deltas))) >= observed - 1e-12
                   for signs in product((-1, 1), repeat=len(deltas))) / 2 ** len(deltas)

    return {
        "episodes": len(before),
        "scenes": len(by_scene),
        "success_gained": gains,
        "success_lost": losses,
        "sr_delta": (len(gains) - len(losses)) / len(before),
        "spl_delta": sum(change[1] for change in by_scene.values()) / len(before),
        "sr_p_mcnemar_two_sided": p_mcnemar,
        "sr_p_scene_sign_flip_two_sided": scene_p(0),
        "spl_p_scene_sign_flip_two_sided": scene_p(1),
    }


def continue_full(inputs, baseline, output, resume):
    task_ids = (resume / "task-ids.txt").read_text().splitlines()
    config = json.loads((resume / "w1/experiment.json").read_text())
    runtime = json.loads((resume / "w1/runtime-config.log").read_text())
    manifest = Path(config["instructions_file"])
    rows = json.loads(manifest.read_text())["instructions"]
    full_ids = [row["task_id"] for row in rows]
    (output / "task-ids.txt").write_text("\n".join(full_ids) + "\n")
    astra = resume / "scenes"
    official = Path((inputs / "official-scenes-root.txt").read_text().strip())
    os.environ["TABLE2_HM3D_SCENES_ROOT"] = str(astra)
    os.environ["TABLE2_SCENE_DATASET_CONFIG"] = config["scene_dataset_config_file"]

    paired40 = output / "paired40"
    for folder in (output, paired40):
        (folder / "episodes").mkdir(parents=True)
        (folder / "visuals").mkdir()
    retained = []
    for lane in sorted(resume.glob("w[1-4]")):
        completed = workers.completed(lane)
        retained.extend(completed)
        workers.publish(lane, completed, paired40 / "episodes", paired40 / "visuals")
        workers.publish(lane, completed, output / "episodes", output / "visuals")
    retained_ids = {row["task_id"] for row in retained}
    if len(retained) != len(task_ids) or retained_ids != set(task_ids):
        raise SystemExit("Previous AstraNav run does not cover the 40-task cohort")
    workers.write_json(paired40 / "nonzero_exit.json", [
        {key: row.get(key) for key in ("task_id", "returncode", "formal_task_outcome", "session_id")}
        for row in retained if row["returncode"] != 0
    ])

    comparison = {}
    for threshold in ("0.25", "1.0"):
        reference = json.loads((baseline / f"original-score-{threshold}.json").read_text())
        astra_score = score(paired40, manifest, astra, threshold, "astranav")
        common_score = score(paired40, manifest, official, threshold, "astranav-on-official")
        comparison[threshold] = {
            "official": reference["summary"],
            "astranav": astra_score["summary"],
            "astranav_on_official_scoring": common_score["summary"],
            "paired_same_scoring": paired_effect(reference, common_score),
        }
    workers.write_json(paired40 / "comparison.json", comparison)

    remaining = [task for task in full_ids if task not in retained_ids]
    workers.run_workers(inputs, output, remaining, Path(runtime["skill_snapshot_root"]), config, retained)
    full = {}
    for threshold in ("0.25", "1.0"):
        astra_score = score(output, manifest, astra, threshold, "astranav")
        common_score = score(output, manifest, official, threshold, "astranav-on-official")
        for result in (astra_score, common_score):
            if {row["task_id"] for row in result["episodes"]} != set(full_ids):
                raise SystemExit(f"Incomplete full-cohort scores at {threshold} m")
        full[threshold] = {"astranav": astra_score["summary"],
                           "astranav_on_official_scoring": common_score["summary"]}
    workers.write_json(output / "summary-120.json", full)


def main():
    inputs, baseline, astra, output = map(Path, sys.argv[1:])
    task_ids = (baseline / "task-ids.txt").read_text().splitlines()
    (output / "task-ids.txt").write_text("\n".join(task_ids) + "\n")
    config = json.loads((baseline / "w1/experiment.json").read_text())
    runtime = json.loads((baseline / "w1/runtime-config.log").read_text())
    dataset = scene_overlay(inputs, astra, output, Path(config["scene_dataset_config_file"]))
    instructions = json.loads(Path(config["instructions_file"]).read_text())
    for row in instructions["instructions"]:
        row["scene_dataset_config_file"] = str(dataset)
    manifest = output / "instructions.json"
    workers.write_json(manifest, instructions)
    config["instructions_file"] = str(manifest)
    config["scene_dataset_config_file"] = str(dataset)
    official = Path((inputs / "official-scenes-root.txt").read_text().strip())
    os.environ["TABLE2_HM3D_SCENES_ROOT"] = str(output / "scenes")
    os.environ["TABLE2_SCENE_DATASET_CONFIG"] = str(dataset)
    workers.run_workers(inputs, output, task_ids, Path(runtime["skill_snapshot_root"]), config)

    comparison = {}
    for threshold in ("0.25", "1.0"):
        official_score = json.loads((baseline / f"original-score-{threshold}.json").read_text())
        astra_score = score(output, manifest, output / "scenes", threshold, "astranav")
        common_score = score(output, manifest, official, threshold, "astranav-on-official")
        runs = {
            "official": official_score,
            "astranav": astra_score,
            "astranav_on_official_scoring": common_score,
        }
        paired = {}
        for name, result in runs.items():
            rows = {row["task_id"]: row for row in result["episodes"]}
            if set(rows) != set(task_ids):
                raise SystemExit(f"{name} at {threshold} m did not score the complete cohort")
            paired[name] = {
                "episodes": result["summary"]["episodes"],
                "sr": result["summary"]["sr"],
                "spl": result["summary"]["spl"],
                "successful_task_ids": [task for task in task_ids if rows[task]["success"]],
            }
        comparison[threshold] = paired
    workers.write_json(output / "comparison.json", comparison)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--continue-full"]:
        continue_full(*map(Path, sys.argv[2:]))
    else:
        main()
