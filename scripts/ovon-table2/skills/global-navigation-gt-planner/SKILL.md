---
name: global-navigation-gt-planner
description: Mapless long-horizon Habitat-GS navigation for global tasks driven by the RGBD-backprojected navmesh local walker (hab_visual_point_navigate). Use when an episode requires searching across rooms, maintaining target evidence, choosing visible proxies, tracking unexplored openings, recovering from stalls, and stopping only on final visual evidence.
---

# Global Navigation (GT-Planner Walker)

Use MUST, MUST NOT, SHOULD, and MAY literally. Rule IDs are stable audit labels.

## Load the Needed Rules

- Before leaving the local area, taking a long return, or committing to a long hop,
  read [references/exploration-and-return.md](references/exploration-and-return.md)
  completely.
- When the target or its room is visible only through glass, or no passable entrance is
  visible near the spawn, read [references/entrance-search.md](references/entrance-search.md)
  completely before searching the building perimeter or closing blocked.
- At the first stall, or before any blocked close, read
  [references/recovery-and-stop.md](references/recovery-and-stop.md) completely.

These references are part of this skill. Read them from the same run-local skill bundle;
never substitute a user-level copy.

## Episode Contract

- **NM-LIFE-001 — One initialization.** MUST read this file before scene action and call
  the prompt's exact `hab_init_scene` once. MUST NOT use init as observation refresh or
  blindly retry a failed/timed-out init.
- **NM-LIFE-002 — Walker rules.** MUST read the complete run-local
  `localnav-pointnav-gt-planner/SKILL.md` before the first `hab_visual_point_navigate`.
- **NM-LIFE-003 — Mapless evidence boundary.** MUST perceive and act only through the
  whitelisted MCP tools and their latest returned images. MUST NOT use shell, Python,
  files, artifact directories, maps, coordinates, goal metadata, trajectories, evaluator
  data, or hidden simulator state.
- **NM-LIFE-004 — Formal finish.** MUST obtain exactly one close result with
  `closed=true`, then answer. A close call without `closed=true` is not a finish and
  MUST be resolved as specified under NM-TERM-002.

## Target and Observation Gate

- **NM-OBS-001 — Complete target hypothesis.** MUST keep a compact hypothesis containing
  the requested object/region, distinguishing appearance or material, required relations,
  room context, and final visual evidence. A category match alone is insufficient.
- **NM-OBS-002 — Observe–decide–act.** After init and every successful hop or turn,
  MUST inspect front, right, back, and left, including both horizontal edges; test the
  full target hypothesis; census every visible transition; choose one bounded action;
  and repeat on its returned surround. Init, every hop, and every turn already return
  the full surround — a `hab_panorama` or `hab_turn` called just to look around is
  almost always redundant.
- **NM-OBS-003 — Census before decision.** MUST classify each doorway, side opening,
  corridor continuation, and room interior as traversed, meaningfully inspected, or
  new/uncertain. MUST list new/uncertain choices before selecting a proxy. Use this
  compact trace form:

  `census: front=...; right=...; back=...; left=... | new=... | frontier=... | next=... | why=...`

- **NM-OBS-004 — HM3D v2 plant label.** When the requested category is `plant`,
  MUST treat indoor decorative plants, potted plants, flower arrangements, and
  vase/planter displays as target candidates, including cases where the vase is
  more visually prominent than the foliage. MUST NOT pursue trees, shrubs, or
  landscaping seen outdoors or through windows/glass; the target is an indoor,
  reachable instance.

Current pixels outrank what you noted earlier. An empty list of noted openings is not
house exhaustion. A hop that empties the list may expose the next junction. MUST NOT
close blocked or start a return in the same decision as a successful hop; first report
the fresh surround with NM-OBS-003.

## Core Navigation Decisions

- **NM-MOVE-001 — Relevance before novelty.** SHOULD prefer current target evidence or a
  target-relevant current route, then a safe unfamiliar opening, a current unentered
  sibling, and finally a bounded return to one exact older noted opening. A clearly
  mismatched room MAY be deferred while a stronger route exists, but MUST stay on the
  noted list. MUST NOT call an unfamiliar opening exhausted only because its guessed
  room type seems unlikely.
- **NM-MOVE-002 — Visible bounded movement.** MUST mark a point only on a target or
  proxy visible in the selected latest view. The mark is not restricted to floor: the
  tool back-projects the pixel through depth and snaps to the nearest reachable
  navmesh point, so the object itself, a wall, a doorframe, or a doorway opening are
  all legal marks. All locomotion is `hab_visual_point_navigate`; each call executes
  immediately — there is no preview/confirm round-trip and no map. Reaching a proxy is
  not completion. Any hop, turn, or fresh panorama expires old image refs and points.
- **NM-MOVE-003 — Hop-length gate.** The follower walks the navmesh shortest path and
  arrives whenever a path exists, but a hop yields exactly one surround at its end: a
  long hop skips every junction observation in between and can carry you past an
  unrecorded opening. SHOULD keep each hop within 4 m. Before any planned hop of at
  least 4 m, MUST compare it with the current census and local unentered siblings. It
  is allowed when it approaches the target itself or a target-relevant current route,
  provided no more relevant local choice or unrecorded opening is skipped. Otherwise
  hop to an intermediate visible proxy instead. Note lower-relevance siblings for
  later. Read the exploration reference before committing.
- **NM-MOVE-004 — Information gain when nothing matches.** When no current view shows
  target evidence, MUST place the point where the hop buys the most new information:
  through the most promising new/uncertain census opening, far enough past the
  threshold that the next surround reveals genuinely new area. MUST NOT spend a hop on
  a spot that re-shows the current room (a nearby wall, the middle of the same floor)
  while an unentered opening is visible.

## Stop Gates

- **NM-TERM-001 — Achieved.** Approach the verified target as closely as the
  visible, safe route permits. For the final approach, mark the target's body
  or base with `hab_visual_point_navigate`. Take a clearly safe nearer position
  whenever it advances the approach.

  Prefer a tight close-up that shows only part of the target. Use the visible
  features and scene context to verify the same instance in the returned
  surround. If the remaining evidence is unreadable, apply NM-TERM-012.
  When the target is verified and no clear, safe closer approach remains,
  close promptly with `outcome="achieved"`.
- **NM-TERM-002 — Blocked.** MUST read the recovery reference and exhaust its bounded
  gate before blocked close. Before calling `hab_close_session(outcome="blocked")`,
  MUST write the blocked audit from the recovery reference with every clause true.
  MUST NOT answer until a close result has `closed=true`.
