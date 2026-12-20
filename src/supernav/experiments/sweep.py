#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import traceback

from supernav.runtime.agents import INLINE_SKILL_AGENTS
from supernav.runtime.config import merged_arm, resolve_path, row_task_id, slugify, write_json
from supernav.experiments.deployment import deploy_task
from supernav.experiments.arguments import add_config_arguments
from supernav.experiments.config import load_experiment_config, required, validate_experiment_config
from supernav.experiments.provenance import record_provenance
from supernav.runtime.skill_runtime import create_skill_snapshot, load_skill_snapshot
from supernav.backends import get_backend
from supernav.backends.base import BridgeStartupError
from supernav.experiments.episode import make_run_id, run_one
from pathlib import Path


def main(*, single: bool = False) -> int:
    parser = argparse.ArgumentParser(description="Run an explicitly configured benchmark.")
    add_config_arguments(parser)
    args = parser.parse_args()
    config_sources = []
    cfg = load_experiment_config(args.config, source_paths=config_sources)
    validate_experiment_config(cfg)
    selection = required(cfg, "selection")
    for key in ("arms", "task_ids", "reps", "rep_start", "include_hard", "sweep_id"):
        required(selection, key, "selection.")
    arms = selection["arms"]
    if not isinstance(arms, list) or not arms:
        raise ValueError("selection.arms must be a nonempty list")
    reps, rep_start = selection["reps"], selection["rep_start"]
    if reps < 1 or rep_start < 1:
        raise ValueError("selection.reps and rep_start must be at least 1")
    selected_task_ids = selection["task_ids"]
    if not isinstance(selected_task_ids, list):
        raise ValueError("selection.task_ids must be a list (empty means all)")
    backend = get_backend(cfg)
    for arm_name in arms:
        backend.validate_config(cfg, merged_arm(cfg, arm_name))
    root = Path(cfg["workspace_root"]).expanduser().resolve()
    instructions_path = resolve_path(cfg.get("instructions_file"), base=root)
    out_root = resolve_path(cfg["output_dir"], base=root)
    rows = [
        deploy_task(cfg, row)
        for row in backend.tasks(cfg, str(instructions_path) if instructions_path else None, root)
        if selection["include_hard"] or not row.get("hard")
    ]
    if selected_task_ids:
        selected = set(selected_task_ids)
        available = {row_task_id(row) for row in rows}
        unknown = sorted(selected - available)
        if unknown:
            raise ValueError(f"Unknown task IDs: {unknown}")
        rows = [row for row in rows if row_task_id(row) in selected]
    if not rows:
        raise ValueError("No tasks selected")
    if single and (len(rows) != 1 or len(arms) != 1 or reps != 1):
        raise ValueError("run-one requires exactly one task, arm and repetition in selection")
    if backend.name == "habitat":
        if any("scene_dataset_config_file" in row for row in rows):
            raise ValueError("Remove scene_dataset_config_file from the task manifest; set it once in the experiment JSON")
        dataset = resolve_path(cfg["scene_dataset_config_file"], base=root)
        if not dataset.is_file():
            raise ValueError(f"Scene dataset configuration does not exist: {dataset}")
        cfg["scene_dataset_config_file"] = str(dataset)

    sweep_id = selection["sweep_id"]
    sweep_root = out_root / "_sweeps" / sweep_id
    snapshot_root = None
    visibility_cache_dir = None
    if cfg["agent"] not in INLINE_SKILL_AGENTS and any(
        merged_arm(cfg, name)["skill_mode"] == "native" for name in arms
    ):
        runtime = cfg["skill_runtime"]
        if runtime.get("snapshot_root"):
            snapshot = load_skill_snapshot(resolve_path(runtime["snapshot_root"], base=root))
        else:
            snapshot = create_skill_snapshot(
                resolve_path(runtime["root"], base=root),
                run_root=sweep_root, skill_set_id=runtime["skill_set_id"],
            )
        snapshot_root = str(snapshot.snapshot_root)
        visibility_cache_dir = str(sweep_root / "visibility")

    write_json(sweep_root / "experiment.resolved.json", cfg)
    write_json(sweep_root / "instructions.resolved.json", {"instructions": rows})
    write_json(sweep_root / "selection.json", selection)
    provenance_file = sweep_root / "provenance.json"
    record_provenance(provenance_file, root=root, config=cfg, config_sources=config_sources,
                      rows=rows, instructions=instructions_path, skill_snapshot=snapshot_root)
    total = len(rows) * len(arms) * reps
    print(f"[harness-dev] {len(rows)} instructions x {len(arms)} arms x {reps} reps = {total}", flush=True)
    idx = failures = 0
    for rep in range(rep_start, rep_start + reps):
        rep_s = str(rep) if reps > 1 or rep_start != 1 else None
        for row in rows:
            for arm in arms:
                idx += 1
                task_id = row_task_id(row)
                run_id = make_run_id(arm, row["slug"], rep_s, task_id)
                if selection.get("run_tag"):
                    run_id += "_" + slugify(selection["run_tag"])
                arm_root = out_root / arm if cfg.get("separate_arm_outputs") else out_root
                if (arm_root / run_id).exists():
                    print(f"[skip] {run_id}: already exists")
                    continue
                print(f"\n========== [{idx}/{total}] {run_id} ==========")
                ns = argparse.Namespace(
                    arm=arm, slug=row["slug"], instruction=row["text"], rep=rep_s,
                    run_id=run_id, task_id=task_id, scene=row.get("scene"),
                    metadata=json.dumps(row, ensure_ascii=False),
                    dry_run=False, overwrite=False,
                    skill_snapshot_root=snapshot_root,
                    skill_visibility_cache_dir=visibility_cache_dir,
                    sweep_id=sweep_id, provenance_file=str(provenance_file),
                )
                try:
                    result = run_one(ns, config=cfg)
                    if result.get("metrics", {}).get("returncode", 0) != 0:
                        failures += 1
                except BridgeStartupError:
                    raise
                except SystemExit as exc:
                    failures += 1
                    print(f"[skip/fail] {run_id}: {exc}")
                except Exception:
                    failures += 1
                    print(f"[error] {run_id}: episode raised; continuing sweep")
                    traceback.print_exc()
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
