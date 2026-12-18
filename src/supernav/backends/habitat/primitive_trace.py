"""Private, append-only simulator evidence for the public GS benchmark.

Unlike the display trajectory this retains turns, collisions and tiny motions.
Only the bridge writes it; paths/positions are never added to policy responses.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import time


def record_simulator_provenance(session, dataset_config, dataset_navmesh, initially_loaded):
    """Record each distinct simulator configuration once per sweep."""
    output = os.environ.get("SUPERNAV_SIMULATOR_PROVENANCE_FILE")
    if not output:
        return
    pathfinder = session.simulator.pathfinder
    settings = getattr(pathfinder, "nav_mesh_settings", None) if pathfinder.is_loaded else None
    names = (
        "cell_size", "cell_height", "agent_height", "agent_radius", "agent_max_climb",
        "agent_max_slope", "region_min_size", "region_merge_size", "edge_max_len",
        "edge_max_error", "verts_per_poly", "detail_sample_dist", "detail_sample_max_error",
        "filter_low_hanging_obstacles", "filter_ledge_spans", "filter_walkable_low_height_spans",
        "include_static_objects",
    )
    mesh = Path(dataset_navmesh).resolve() if dataset_navmesh else None
    mesh_stat = mesh.stat() if mesh and mesh.is_file() else None
    agent = session.simulator.get_agent(session.agent_id)
    record = {
        "scene": session.scene,
        "python": sys.executable,
        "dataset_config": dataset_config, "dataset_navmesh": dataset_navmesh,
        "resolved_navmesh": str(mesh) if mesh else None,
        "navmesh_file": {"size_bytes": mesh_stat.st_size, "mtime_ns": mesh_stat.st_mtime_ns} if mesh_stat else None,
        "pathfinder_loaded_at_creation": bool(initially_loaded),
        "pathfinder_loaded": bool(pathfinder.is_loaded),
        "loaded_navmesh_settings": {name: getattr(settings, name) for name in names if hasattr(settings, name)},
        "simulator_settings": session.settings,
        "actions": {str(name): {"name": spec.name, "amount": getattr(spec.actuation, "amount", None)}
                    for name, spec in agent.agent_config.action_space.items()},
    }
    path = Path(output)
    normalized = json.loads(json.dumps(record, default=str))
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            previous = json.loads(line)
            if previous.get("configuration") == normalized:
                return
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"first_session_id": session.session_id,
                                 "configuration": normalized}) + "\n")


def _append(session, action: str, position=None, **extra) -> None:
    path = getattr(session, "primitive_trace_path", None)
    if not path or getattr(session, "primitive_trace_terminal", False):
        return
    event = {"action": action, "step_count": session.step_count,
             "time_ns": time.time_ns(), **extra}
    if position is not None:
        event["position"] = [float(v) for v in position]
    with Path(path).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, allow_nan=False) + "\n")
    if action in {"stop", "runtime_error"}:
        session.primitive_trace_terminal = True


def start_trace(session, position) -> None:
    root = os.environ.get("SUPERNAV_PRIMITIVE_TRACE_DIR")
    if not root:
        return
    path = Path(root) / f"{session.session_id}.primitive.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    # A reused session ID must not overwrite earlier evidence.
    with path.open("x"):
        pass
    session.primitive_trace_path = str(path)
    session.primitive_trace_last_step = 0
    _append(session, "start", position, scene=session.scene, schema="supernav_primitive_trace/v1")


def record_step(session, position) -> None:
    if not getattr(session, "primitive_trace_path", None):
        return
    if session.step_count == session.primitive_trace_last_step:
        return  # Some observation tools also ask for a pose without stepping.
    _append(session, str(session.last_action), position)
    session.primitive_trace_last_step = session.step_count


def stop_trace(session, position) -> None:
    _append(session, "stop", position)


def invalidate_trace(session, reason: str) -> None:
    _append(session, "runtime_error", reason=reason)
