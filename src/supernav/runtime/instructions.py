"""Task instructions supplied to an agent runtime."""

from pathlib import Path
from typing import Any, Mapping


def agent_instructions(config: Mapping[str, Any], backend: str) -> str:
    return config["agent_instructions"]


def agent_policy(
    config: Mapping[str, Any], *, native_skill_path: Path | None = None,
    arm_cfg: Mapping[str, Any] | None = None,
) -> str:
    return config["agent_policy"]
