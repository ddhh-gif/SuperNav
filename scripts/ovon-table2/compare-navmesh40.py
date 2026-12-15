"""Run the archived-prompt OVON cohort with AstraNav NavMesh assets."""

import json
import os
import shutil
import subprocess
import sys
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
    main()
