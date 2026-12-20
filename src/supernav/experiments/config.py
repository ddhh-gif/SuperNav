"""Read a complete, explicit experiment configuration."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping

from supernav.paths import asset_root


class ExperimentConfigError(ValueError):
    """Invalid or incomplete experiment input."""


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ExperimentConfigError(f"Duplicate configuration key: {key}")
        result[key] = value
    return result


def load_experiment_config(path: str | Path, *, source_paths: list[Path] | None = None) -> dict[str, Any]:
    """Read exactly the JSON file supplied by the caller."""
    path = Path(path).expanduser().resolve()
    try:
        config = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
    except (OSError, json.JSONDecodeError) as exc:
        raise ExperimentConfigError(f"Cannot read experiment configuration {path}: {exc}") from exc
    if not isinstance(config, dict):
        raise ExperimentConfigError("Experiment configuration must be an object")
    if "extends" in config:
        raise ExperimentConfigError("Experiment inheritance is unsupported; supply one complete configuration")
    for name, arm in config.get("arms", {}).items():
        if "extends" in arm:
            raise ExperimentConfigError(f"arms.{name}.extends is unsupported; supply the complete arm")
    if source_paths is not None:
        source_paths.append(path)
    return config


def required(mapping: Mapping[str, Any], key: str, prefix: str = "") -> Any:
    value = mapping.get(key)
    if value is None or (isinstance(value, str) and not value.strip()):
        raise ExperimentConfigError(f"Missing explicit configuration: {prefix}{key}")
    return value


def validate_experiment_config(config: Mapping[str, Any]) -> None:
    """Validate experiment inputs before starting an agent or simulator."""
    from supernav.runtime.agents import selected_agent_config
    from supernav.runtime.mcp import validate_mcp_config

    for key in ("workspace_root", "output_dir", "environment", "benchmark_profile",
                "prompts_dir", "agent", "agents", "model", "arms", "bridge", "mcp"):
        required(config, key)
    for key in ("agent_instructions", "agent_policy"):
        if not isinstance(config.get(key), str):
            raise ExperimentConfigError(f"Specify {key} as text (empty text is allowed)")
    backend = required(config["environment"], "backend", "environment.")
    agent_name, agent, model = selected_agent_config(config)
    required(agent, "timeout_s", f"agents.{agent_name}.")
    if agent["timeout_s"] <= 0:
        raise ExperimentConfigError("Agent timeout_s must be positive")
    duplicates = {"extra_args", "model", "model_reasoning_effort", "thinking_level",
                  "reasoning_effort", "variant", "profile"} & agent.keys()
    if duplicates:
        raise ExperimentConfigError(f"Remove competing agent parameters: {sorted(duplicates)}")
    required(model, "reasoning_effort", "model.")
    if agent_name in ("codex", "codex_profile"):
        for key in ("command", "provider_mode", "provider", "sandbox", "approval",
                    "skip_git_repo_check", "mcp_tools_approval", "mcp_startup_timeout_s",
                    "mcp_tool_timeout_s"):
            required(agent, key, f"agents.{agent_name}.")
        provider = agent["provider"]
        if "mode" in provider:
            raise ExperimentConfigError("Specify provider_mode only at the agent level")
        for key in ("id", "base_url"):
            required(provider, key, "provider.")
        if agent["provider_mode"] == "user":
            required(agent, "auth_file", f"agents.{agent_name}.")
            if provider["id"] != "openai":
                raise ExperimentConfigError("Codex user mode requires provider.id=openai")
        elif agent["provider_mode"] == "experiment":
            for key in ("name", "wire_api", "env_key"):
                required(provider, key, "provider.")
        else:
            raise ExperimentConfigError("Codex provider_mode must be user or experiment")
        image_history = required(agent, "image_history", f"agents.{agent_name}.")
        for key in ("keep_latest_items", "retry_max", "retry_budget_s", "retry_statuses"):
            required(image_history, key, "image_history.")
        if "web_proxy" not in image_history:
            raise ExperimentConfigError("Specify image_history.web_proxy (URL or null for direct)")
        if image_history["keep_latest_items"] < 1:
            raise ExperimentConfigError("image_history.keep_latest_items must be positive")
    else:
        required(agent, "provider", f"agents.{agent_name}.")
        if agent_name == "pi":
            for key in ("node_command", "module_root", "context_window", "max_tokens"):
                required(agent, key, "agents.pi.")
        elif agent_name in ("opencode", "kimi"):
            required(agent, "command", f"agents.{agent_name}.")
    for key in ("host", "port", "per_episode", "startup_timeout_s"):
        required(config["bridge"], key, "bridge.")
    mcp = config["mcp"]
    validate_mcp_config(mcp)
    if backend == "habitat":
        for key in ("scene_dataset_config_file", "visuals_root", "instructions_file"):
            required(config, key)
        dataset = str(config["scene_dataset_config_file"])
        if "$" in dataset:
            raise ExperimentConfigError("scene_dataset_config_file must be an explicit path")
        if "scene_dataset_config_file" in (config.get("deployment") or {}):
            raise ExperimentConfigError("Set scene_dataset_config_file only at the experiment root")
        for key in ("name", "transport", "sensor_depth", "environment"):
            required(mcp, key, "mcp.")
        for key in ("HAB_DEFAULT_AGENT_NAVMESH", "HAB_GPU_DEVICE_ID", "HAB_ALLOW_SLIDING",
                    "HAB_SENSOR_WIDTH", "HAB_SENSOR_HEIGHT", "HAB_SENSOR_HFOV",
                    "HAB_MCP_SPATIAL_MEMORY_JUNCTIONS", "HAB_MCP_SPATIAL_MEMORY_LONG_MOVE_M",
                    "HAB_MCP_VISIBLE_TARGET_OVERLAY_MAX_OBJECTS"):
            required(mcp["environment"], key, "mcp.environment.")
        required(config["environment"], "python", "environment.")
        required(config["environment"], "process_env", "environment.")
        if "habitat_root" not in config["environment"]:
            raise ExperimentConfigError("Specify environment.habitat_root (path or null for installed SDK)")
        if "command" in mcp or "args" in mcp or "http_args" in mcp:
            raise ExperimentConfigError("Habitat MCP uses environment.python and mcp.transport")
    global_env = mcp.get("environment", {})
    for name, arm in config["arms"].items():
        for key in ("movement", "skill_mode", "prompt_mode", "tool_whitelist"):
            required(arm, key, f"arms.{name}.")
        if arm["prompt_mode"] not in {"full", "minimal", "archived"}:
            raise ExperimentConfigError(f"Unsupported prompt_mode for arm {name}")
        overlap = set(global_env) & set(arm.get("environment", {}))
        if overlap:
            raise ExperimentConfigError(f"Duplicate MCP settings for arm {name}: {sorted(overlap)}")
        if backend == "habitat":
            env = {**global_env, **arm.get("environment", {})}
            for key in ("HAB_MCP_GATE_ENABLED", "HAB_MCP_SPATIAL_MEMORY",
                        "HAB_MCP_VISIBLE_TARGET_OVERLAYS", "HAB_MCP_MINIMAL_TASK",
                        "HAB_VISUAL_POINT_POINT_ONLY", "HAB_VISUAL_POINT_GEO_BASED_EXECUTOR",
                        "HAB_DEFAULT_AGENT_NAVMESH", "HAB_ALLOW_SLIDING"):
                if required(env, key, "MCP environment.") not in ("0", "1"):
                    raise ExperimentConfigError(f"{key} must be explicitly '0' or '1'")
            if required(env, "HAB_MCP_OBSERVATION_MODE", "MCP environment.") not in ("front", "surround"):
                raise ExperimentConfigError("HAB_MCP_OBSERVATION_MODE must be front or surround")
        if arm["skill_mode"] == "native":
            required(arm, "skill_name", f"arms.{name}.")
            required(arm, "skill_names", f"arms.{name}.")
            runtime = required(config, "skill_runtime")
            if bool(runtime.get("root")) == bool(runtime.get("snapshot_root")):
                raise ExperimentConfigError("Specify exactly one of skill_runtime.root or snapshot_root")
            for key in ("skill_set_id", "visibility_gate", "visibility_timeout_s"):
                required(runtime, key, "skill_runtime.")
    derived = {"HAB_MCP_GLOBAL_TASK", "HAB_MCP_TOOL_WHITELIST", "HAB_MCP_INIT_DEFAULTS_JSON",
               "HAB_MCP_NAV_GOALS_JSON", "HAB_SENSOR_DEPTH", "NAV_BRIDGE_HOST", "NAV_BRIDGE_PORT",
               "NAV_ARTIFACTS_DIR", "HAB_SENSOR_CAM_HEIGHT"}
    for environment in [global_env, *(a.get("environment", {}) for a in config["arms"].values())]:
        if conflicts := derived & set(environment):
            raise ExperimentConfigError(f"Configure these fields through the experiment, not MCP environment: {sorted(conflicts)}")


def list_experiments() -> list[str]:
    directory = asset_root() / "configs" / "experiments"
    return sorted(
        path.stem for path in directory.glob("*.json")
        if path.is_file() and re.fullmatch(r"[a-z0-9][a-z0-9_-]*", path.stem)
    )


def resolve_experiment(name: str) -> Path:
    if name not in list_experiments():
        raise ExperimentConfigError(f"Unknown configuration template: {name}")
    return asset_root() / "configs" / "experiments" / f"{name}.json"
