"""Score HabitatGS submissions for SuperNav Table 1 or public benchmark v1."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from supernav.evaluation.objectnav._habitatgs_v1 import aggregate, score_episode
from supernav.evaluation.objectnav.habitatgs_data import (
    TASKS, asset_path, load_release, navmesh_name, read_json, sha256, verify_file, write_new,
)
from supernav.experiments.provenance import record_provenance
from supernav.paths import workspace_root


DEFAULT_PROTOCOL = "paper-table1"
PROTOCOL_THRESHOLDS_M = {"paper-table1": 1.0, "public-v1": 0.1}


def stage_success_rates(results: list[dict], *, include_runtime_errors=False) -> list[dict]:
    """Prefix completion does not require STOP; use eligible evaluated episodes.

    Report eligible episodes, scored episodes and runtime errors alongside each rate.
    """
    rows = []
    for k in range(1, max((r["target_count"] for r in results), default=0) + 1):
        eligible = [r for r in results if r["target_count"] >= k]
        runtime_errors = sum(r["status"] == "runtime_error" for r in eligible)
        evaluated = eligible if include_runtime_errors else [r for r in eligible if r["status"] != "runtime_error"]
        successes = sum(r["visited_targets"] >= k for r in evaluated)
        rows.append({"stage": k, "eligible_total": len(eligible), "evaluated": len(evaluated),
                     "runtime_errors": runtime_errors, "successes": successes,
                     "success_rate": successes / len(evaluated) if evaluated else None})
    return rows


def score_submissions(episodes, submissions, geometry, reference="global_shortest", *, protocol="public-v1"):
    """geometry(episode) supplies evaluator-only (geodesic-nearest, navigable)."""
    include_runtime_errors = protocol == "paper-table1"
    if include_runtime_errors:
        reference = "global_shortest"
    threshold_m = PROTOCOL_THRESHOLDS_M[protocol]
    ids = {e["episode_id"] for e in episodes}
    by_id = {}
    for row in submissions["episodes"]:
        ident = row["episode_id"]
        if ident not in ids or ident in by_id:
            raise ValueError(f"unknown or duplicate submission ID: {ident}")
        by_id[ident] = row
    results = []
    for episode in episodes:
        submission = by_id.get(episode["episode_id"])
        # Missing submissions still use the full denominator but need no mesh.
        nearest, navigable = geometry(episode) if submission is not None else (None, None)
        results.append(score_episode(
            episode, submission, nearest, navigable, reference,
            threshold_m=threshold_m, include_runtime_errors=include_runtime_errors,
        ))
    payload = {
        "schema": "supernav_habitatgs_scores/v1",
        "scoring_protocol": {"name": protocol, "threshold_m": threshold_m, "comparator": "<",
                             "include_runtime_errors": include_runtime_errors},
        "summary": aggregate(results, include_runtime_errors=include_runtime_errors),
        "episodes": results,
    }
    if any(e["ordered"] for e in episodes):
        payload["stage_sr"] = stage_success_rates(results, include_runtime_errors=include_runtime_errors)
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--task", choices=TASKS, required=True)
    parser.add_argument("--scene-root", type=Path, required=True)
    parser.add_argument("--submissions", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--reference", choices=("global_shortest", "local_shortest"), default="global_shortest")
    parser.add_argument("--protocol", default=DEFAULT_PROTOCOL,
                        help="paper-table1 uses <1 m; public-v1 uses <0.1 m (default: %(default)s)")
    args = parser.parse_args()
    if args.protocol == "paper-table1":
        args.reference = "global_shortest"
    if args.output.exists():
        parser.error("output exists; choose a new file")
    episodes, assets, provenance = load_release(args.dataset_root, args.task)
    submissions = read_json(args.submissions)
    supplied = submissions.get("provenance", {})
    if supplied and any(supplied.get(k) != provenance[k] for k in ("episodes_sha256", "scene_manifest_sha256")):
        raise ValueError("submission and scoring dataset hashes differ")
    submitted_ids = {row["episode_id"] for row in submissions["episodes"]}
    scoring_inputs = [(args.submissions, "submissions"),
                      (args.dataset_root / "manifest.json", "dataset_manifest"),
                      (args.dataset_root / args.task / "v1/episodes.json", "evaluation_episodes"),
                      (args.dataset_root / args.task / "v1/episode_v1.schema.json", "episode_schema"),
                      (args.dataset_root / "scene-assets/v1/manifest.json", "asset_manifest")]
    scoring_inputs.extend((asset_path(args.scene_root, name), "scoring_navmesh") for name in sorted({
        navmesh_name(episode) for episode in episodes if episode["episode_id"] in submitted_ids
    }))
    record_provenance(args.output.with_suffix(".provenance.json"), root=workspace_root(), config={},
                      additional_inputs=scoring_inputs)
    # No scene rendering or policy/model dependencies are needed for scoring.
    from supernav.backends.habitat.loader import prepare_simulator_import
    prepare_simulator_import()
    import habitat_sim

    current = None
    pf = habitat_sim.PathFinder()
    checked = set()

    def geometry(episode):
        nonlocal current
        name = navmesh_name(episode)
        path = asset_path(args.scene_root, name)
        if name not in checked:
            verify_file(path, assets[name])
            checked.add(name)
        if name != current:
            if not pf.load_nav_mesh(str(path)):
                raise ValueError(f"cannot load navmesh: {path}")
            current = name

        def nearest(start, goals):
            query = habitat_sim.MultiGoalShortestPath()
            query.requested_start, query.requested_ends = start, goals
            return float(query.geodesic_distance) if pf.find_path(query) else math.inf

        return nearest, pf.is_navigable

    payload = score_submissions(episodes, submissions, geometry, args.reference, protocol=args.protocol)
    payload["provenance"] = {**provenance, "submissions_sha256": sha256(args.submissions),
                             "reference": args.reference, "navmesh_checksums_verified": True,
                             "verified_navmeshes": sorted(checked)}
    write_new(args.output, payload)
    print(json.dumps({k: v for k, v in payload.items() if k in ("scoring_protocol", "summary", "stage_sr")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
