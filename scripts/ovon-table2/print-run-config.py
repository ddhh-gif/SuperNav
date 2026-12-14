"""Print the effective OVON evaluation configuration without credentials."""

import argparse
import json
import os
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from supernav.experiments.config import load_experiment_config


def public_url(value):
    if not value:
        return None
    url = urlsplit(value)
    return urlunsplit((url.scheme, url.netloc.rsplit("@", 1)[-1], url.path, "", ""))


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("launch_config", type=Path)
parser.add_argument("--config", dest="override_config", type=Path)
parser.add_argument("--task-ids")
parser.add_argument("--bridge-port", type=int, default=19045)
parser.add_argument("--prune-port", type=int, default=8997)
parser.add_argument("--skill-snapshot-root", type=Path)
parser.add_argument("--output-dir")
parser.add_argument("--reps", type=int, default=1)
args, _ = parser.parse_known_args()

path = args.override_config or args.launch_config
config = load_experiment_config(path)
agent = config["agents"]["codex"]
provider = agent.get("provider", {})
arm = config["arms"]["default"]
env = config["mcp"]["environment"]
instructions_path = Path(config["instructions_file"])
instructions = json.loads(instructions_path.read_text())["instructions"]
skill_root = Path(config["skill_runtime"]["root"])
settings = json.loads((skill_root.parent / "run-settings.json").read_text())
reasoning = next(
    (value.split("=", 1)[1].strip('"') for value in agent.get("extra_args", [])
     if value.startswith("model_reasoning_effort=")),
    None,
)

print(json.dumps({
    "experiment_config": str(path),
    "workspace": config["workspace_root"],
    "benchmark_profile": config["benchmark_profile"],
    "instruction_manifest": str(instructions_path),
    "task_count": len(args.task_ids.split(",")) if args.task_ids else len(instructions),
    "reps": args.reps,
    "codex_cli_from_archive": settings["cli_version"],
    "codex_command": agent["command"],
    "model": config["model"]["name"],
    "reasoning_effort": reasoning,
    "timeout_s": agent["timeout_s"],
    "provider_mode": agent["provider_mode"],
    "provider": provider.get("id"),
    "responses_relay": public_url(os.environ.get("HAB_BENCH_RELAY_BASE_URL")),
    "relay_upstream": public_url(os.environ.get("PRUNE_UPSTREAM")),
    "skill_root": str(skill_root),
    "skill_snapshot_root": str(args.skill_snapshot_root) if args.skill_snapshot_root else None,
    "skills": arm["skill_names"],
    "mcp_tools": arm["tool_whitelist"],
    "gpu": env.get("HAB_GPU_DEVICE_ID"),
    "bridge_port": args.bridge_port,
    "prune_port": args.prune_port,
    "scene_dataset_config": config["scene_dataset_config_file"],
    "official_navmesh_root": os.environ.get("SUPERNAV_HM3D_SCENES_ROOT"),
    "rebuild_navmesh": env.get("HAB_DEFAULT_AGENT_NAVMESH") == "1",
    "post_episode_review": config.get("post_episode_review", {}).get("enabled", False),
    "output_dir": args.output_dir or config["output_dir"],
    "visuals_root": config["visuals_root"],
}, indent=2, ensure_ascii=False), flush=True)
