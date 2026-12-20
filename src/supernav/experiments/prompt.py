#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path

from supernav.runtime.config import (
    merged_arm,
    resolve_prompts_dir,
    resolve_path,
    row_task_id,
)
from supernav.runtime.agents import selected_agent_config
from supernav.experiments.arguments import add_config_arguments
from supernav.experiments.config import load_experiment_config, validate_experiment_config
from supernav.backends import get_backend
from supernav.experiments.deployment import deploy_task


def main() -> int:
    parser = argparse.ArgumentParser(description="Build one portable harness prompt.")
    add_config_arguments(parser)
    args = parser.parse_args()
    cfg = load_experiment_config(args.config)
    validate_experiment_config(cfg)
    root = Path(cfg["workspace_root"]).expanduser().resolve()
    selection = cfg["selection"]
    if len(selection["arms"]) != 1 or len(selection["task_ids"]) != 1:
        raise ValueError("Select exactly one task and arm in the configuration")
    arm_name = selection["arms"][0]
    arm_cfg = merged_arm(cfg, arm_name)
    agent_name, _agent_cfg, _model_cfg = selected_agent_config(cfg)
    arm_cfg["_agent_backend"] = agent_name
    backend = get_backend(cfg)
    instructions = resolve_path(cfg["instructions_file"], base=root)
    rows = [deploy_task(cfg, row) for row in backend.tasks(cfg, str(instructions), root)
            if row_task_id(row) == selection["task_ids"][0]]
    if len(rows) != 1:
        raise ValueError("Selected task must exist exactly once")
    row = rows[0]
    task = backend.prepare_task(cfg, argparse.Namespace(
        task_id=row_task_id(row), instruction=row["text"], metadata=json.dumps(row)
    ), arm_cfg, root)
    prompts_dir = resolve_prompts_dir(cfg, workspace_root=root)
    print(backend.prompt(task=task, arm_name=arm_name, arm_cfg=arm_cfg,
                         workspace_root=root, prompts_dir=prompts_dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
