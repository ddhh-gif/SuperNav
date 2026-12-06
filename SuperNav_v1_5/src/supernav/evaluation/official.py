"""Inline official OVON SR/SPL scoring.

Reuses ``supernav.evaluation.objectnav.score_hm3d`` (the official geometric
rescorer) to score each episode right after it finishes, storing results under
``metrics.json["official"]``. A run-level summary can be produced with
``supernav official-summary --runs-root <dir>`` or automatically at the end of
a sweep.

The scorer reads ``metrics.json`` (``close_called``, ``session_id``) and
``<visuals_root>/<session_id>.trajectory.json``; both exist by the time the
episode's post-replay ``metrics.json`` is written.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from supernav.backends.habitat.geometry import NavmeshGeodesic
from supernav.evaluation.objectnav.score_hm3d import (
    CRITERION_EUCLIDEAN_VIEWPOINT,
    CRITERION_VIEWPOINT_GEODESIC,
    L_SOURCE_EPISODE,
    L_SOURCE_VIEWPOINT_GEODESIC,
    MTU3D_UNREACHABLE_EPISODES,
    load_goal_geometry,
    score_run,
)
from supernav.runtime.config import load_instruction_manifest, resolve_path, slugify

DEFAULT_PROTOCOLS: Dict[str, Dict[str, Any]] = {
    "1m": {
        "criterion": CRITERION_EUCLIDEAN_VIEWPOINT,
        "success_distance_m": 1.0,
        "l_source": L_SOURCE_EPISODE,
        "stop_required": True,
        "unreachable_freebie": False,
    },
    "025m": {
        "criterion": CRITERION_VIEWPOINT_GEODESIC,
        "success_distance_m": 0.25,
        "l_source": L_SOURCE_VIEWPOINT_GEODESIC,
        "stop_required": False,
        "unreachable_freebie": True,
    },
}


def _scoring_cfg(cfg: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    value = (cfg or {}).get("official_scoring")
    return dict(value) if isinstance(value, Mapping) else {}


def official_enabled(cfg: Optional[Mapping[str, Any]]) -> bool:
    return bool(_scoring_cfg(cfg).get("enabled", True))


def protocols(cfg: Optional[Mapping[str, Any]]) -> Dict[str, Dict[str, Any]]:
    result = {name: dict(spec) for name, spec in DEFAULT_PROTOCOLS.items()}
    overrides = _scoring_cfg(cfg).get("protocols") or {}
    if isinstance(overrides, Mapping):
        for name, override in overrides.items():
            spec = result.get(str(name), {})
            spec.update(dict(override) if isinstance(override, Mapping) else {})
            result[str(name)] = spec
    return result


def _scenes_root(cfg: Optional[Mapping[str, Any]], root: Path) -> Optional[Path]:
    configured = _scoring_cfg(cfg).get("scenes_root") or os.environ.get(
        "SUPERNAV_HM3D_SCENES_ROOT"
    )
    if not configured:
        return None
    resolved = resolve_path(configured, base=root)
    return Path(resolved) if resolved is not None else Path(str(configured))


def _visuals_root(cfg: Optional[Mapping[str, Any]], root: Path) -> Optional[Path]:
    configured = (cfg or {}).get("visuals_root")
    if not configured:
        return None
    resolved = resolve_path(configured, base=root)
    return Path(resolved) if resolved is not None else None


class OfficialScorer:
    def __init__(self, cfg: Optional[Mapping[str, Any]], root: Path) -> None:
        self.cfg = cfg or {}
        self.root = Path(root)
        self.protocols = protocols(cfg)
        self.scenes_root = _scenes_root(cfg, self.root)
        self._rows: Optional[Dict[str, Dict[str, Any]]] = None
        self._geodesic: Optional[NavmeshGeodesic] = None
        self._geometry: Dict[tuple[str, str], tuple] = {}

    def _rows_map(self) -> Dict[str, Dict[str, Any]]:
        if self._rows is not None:
            return self._rows
        instructions = self.cfg.get("instructions_file")
        if not instructions:
            self._rows = {}
            return self._rows
        path = resolve_path(instructions, base=self.root)
        if path is None:
            self._rows = {}
            return self._rows
        manifest = load_instruction_manifest(path)
        self._rows = {
            slugify(row.get("task_id")): row
            for row in manifest.get("instructions", [])
            if isinstance(row, Mapping)
        }
        return self._rows

    def _geodesic_provider(self) -> NavmeshGeodesic:
        if self._geodesic is None:
            if self.scenes_root is None:
                raise RuntimeError(
                    "official scoring requires SUPERNAV_HM3D_SCENES_ROOT or official_scoring.scenes_root"
                )
            self._geodesic = NavmeshGeodesic(self.scenes_root)
        return self._geodesic

    def _view_points(self, row: Mapping[str, Any]) -> list:
        key = (str(row.get("source_episode")), str(row.get("goal_key")))
        cached = self._geometry.get(key)
        if cached is None:
            cached = load_goal_geometry(*key)
            self._geometry[key] = cached
        return cached[1]

    def score_episode(self, run_dir: Path, task_id: str, visuals_root: Path) -> Dict[str, Any]:
        row = self._rows_map().get(slugify(task_id))
        if row is None:
            return {}
        if not row.get("source_episode") or not row.get("goal_key"):
            return {}
        ground_truth = row.get("ground_truth") or {}
        if "initial_geodesic_distance_m" not in ground_truth:
            return {}
        try:
            view_points = self._view_points(row)
            if not view_points:
                return {}
            geodesic = self._geodesic_provider()
        except Exception:  # noqa: BLE001 - scoring must never break the episode
            return {}
        results: Dict[str, Any] = {}
        for name, spec in self.protocols.items():
            unreachable = bool(spec.get("unreachable_freebie"))
            if unreachable:
                index = ground_truth.get("mtu3d_episode_index")
                unreachable = (row.get("scene"), index) in MTU3D_UNREACHABLE_EPISODES
            try:
                record = score_run(
                    Path(run_dir),
                    dict(row),
                    view_points,
                    geodesic,
                    Path(visuals_root),
                    criterion=str(spec.get("criterion") or CRITERION_EUCLIDEAN_VIEWPOINT),
                    success_distance=float(spec.get("success_distance_m", 1.0)),
                    l_source=str(spec.get("l_source") or L_SOURCE_EPISODE),
                    stop_required=bool(spec.get("stop_required", True)),
                    unreachable_freebie=unreachable,
                )
            except Exception:  # noqa: BLE001
                continue
            results[name] = {
                "success": bool(record.get("success")),
                "spl": float(record.get("spl") or 0.0),
                "dtg_geodesic_m": record.get("dtg_geodesic_m"),
                "reason": record.get("reason"),
                "criterion": record.get("criterion"),
                "success_distance_m": record.get("success_distance_m"),
            }
        return results


_SCORER_CACHE: Dict[tuple[str, str, str], OfficialScorer] = {}


def get_scorer(cfg: Optional[Mapping[str, Any]], root: Path) -> OfficialScorer:
    cfg = cfg or {}
    key = (
        str(cfg.get("instructions_file")),
        str(_scoring_cfg(cfg).get("scenes_root") or os.environ.get("SUPERNAV_HM3D_SCENES_ROOT")),
        str(Path(root)),
    )
    scorer = _SCORER_CACHE.get(key)
    if scorer is None:
        scorer = OfficialScorer(cfg, Path(root))
        _SCORER_CACHE[key] = scorer
    return scorer


def score_episode_into_metrics(
    cfg: Optional[Mapping[str, Any]], root: Path, run_dir: Path, metrics: Dict[str, Any]
) -> bool:
    """Score one finished episode and attach ``metrics["official"]`` in place."""
    if not official_enabled(cfg):
        return False
    task_id = metrics.get("task_id")
    session_id = metrics.get("session_id")
    if not task_id or not session_id:
        return False
    visuals_root = _visuals_root(cfg, Path(root))
    if visuals_root is None:
        return False
    scorer = get_scorer(cfg, Path(root))
    results = scorer.score_episode(Path(run_dir), str(task_id), visuals_root)
    if not results:
        return False
    metrics["official"] = results
    return True


def aggregate_official(
    runs_root: Path, cfg: Optional[Mapping[str, Any]] = None
) -> Dict[str, Any]:
    root = Path(runs_root)
    specs = protocols(cfg)
    latest: Dict[str, tuple[float, Dict[str, Any]]] = {}
    for metrics_path in root.rglob("metrics.json"):
        try:
            data = json.loads(metrics_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        task_id = data.get("task_id")
        official = data.get("official")
        if not task_id or not isinstance(official, Mapping):
            continue
        stamp = metrics_path.stat().st_mtime
        if task_id not in latest or stamp > latest[task_id][0]:
            latest[task_id] = (stamp, dict(official))

    summary: Dict[str, Any] = {
        "runs_root": str(root),
        "episodes_scored": len(latest),
        "protocols": {},
    }
    for name in specs:
        episodes = 0
        successes = 0
        spl_sum = 0.0
        reasons: Dict[str, int] = {}
        for _task_id, (_stamp, official) in latest.items():
            entry = official.get(name)
            if not isinstance(entry, Mapping):
                continue
            episodes += 1
            if entry.get("success"):
                successes += 1
            spl_sum += float(entry.get("spl") or 0.0)
            if not entry.get("success"):
                reason = str(entry.get("reason") or "unknown")
                reasons[reason] = reasons.get(reason, 0) + 1
        summary["protocols"][name] = {
            "episodes": episodes,
            "success": successes,
            "sr": round(successes / episodes, 4) if episodes else None,
            "spl": round(spl_sum / episodes, 4) if episodes else None,
            "failure_reasons": reasons,
        }
    return summary


def write_official_summary(summary: Dict[str, Any], out_dir: Path) -> None:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "official_summary.json").write_text(
        json.dumps(summary, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    lines = ["# Official OVON SR/SPL", "", f"- runs root: `{summary.get('runs_root')}`",
             f"- episodes scored: {summary.get('episodes_scored')}"]
    for name, spec in summary.get("protocols", {}).items():
        lines.append(
            f"- **{name}**: SR={spec.get('sr')} SPL={spec.get('spl')} "
            f"({spec.get('success')}/{spec.get('episodes')})"
        )
    (out_dir / "official_summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Compute official OVON SR/SPL from run metrics.")
    parser.add_argument("--runs-root", type=Path, required=True)
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args(argv)
    cfg: Optional[Mapping[str, Any]] = None
    if args.config:
        from supernav.experiments.config import load_experiment_config
        cfg = load_experiment_config(args.config)
    summary = aggregate_official(args.runs_root, cfg)
    write_official_summary(summary, args.runs_root)
    print(json.dumps(summary, indent=1, ensure_ascii=False))
    return 0
