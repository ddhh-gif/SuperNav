# Navigation skill and tool diagnostics — 2026-12-20

## Reproduction context

Two isolated diagnostic episodes on HM3D-OVON scene `bxsVRursffK`, targeting window blinds. Code revision `9f662e5`, Codex CLI 0.153.4, GPT-5.6 Terra High, and the archived Table 2 navigation skills. The first arm exposed the original four navigation tools. The second also exposed `hab_ranging` and `hab_world_model`, with the observation-tool skill. Both agents read every selected skill and reference and completed a successful close.

The following findings were confirmed against the recorded tool results and archived skill text.

## 1. World-model RGB observations are missing

**Expected:** four inline RGB images, front/right/back/left, from the requested preview position.

**Reproduction:** initialize, turn to a safe view, then call

```json
{"position":[0,0,0.25],"relative":true}
```

with `hab_world_model`.

**Observed:** four 640×480 panorama image records with direction metadata, but zero image content blocks in the actual MCP result. The agent cannot inspect the preview pixels. This violates the observation-tool contract. The identical normalized ROI before and after preview returned identical depth statistics and valid-pixel counts, supporting pose restoration. Independent pose verification was outside this diagnostic.

## 2. Point-navigation overlay is unavailable

The archived `localnav-pointnav-gt-planner/SKILL.md` and `references/failure-playbook.md` require inspecting `overlay_image` for unexpected motion and several failure statuses.

Across both arms, successful point-navigation calls returned `overlay_available: true`, but no `overlay_image` field, image reference, or separate overlay image. They returned four fresh navigation RGB images. The skill's overlay-dependent decisions cannot use the promised visual evidence.

## 3. Archived instructions reference an unavailable panorama tool

The archived user prompt and both navigation skills mention `hab_panorama` for re-capture or recovery. The four-tool Geo-based Executor whitelist contains `hab_init_scene`, `hab_turn`, `hab_visual_point_navigate`, and `hab_close_session`. The observation arm adds only ranging and world-model preview. The panorama tool was unavailable in both arms.

This is an instruction/interface inconsistency. The intended four-view observation workflow already returns fresh surrounds after initialization, turns and navigation.

## 4. Achieved-close token wording disagrees with observed behavior

Archived `global-navigation-gt-planner/SKILL.md`, rule NM-TERM-001, states that the first achieved close returns `achieved_close_audit_required` with a token and requires a retry.

Both agents called `hab_close_session(outcome="achieved", arrival_confirmation={...})` and received `closed=true` on the first call. The unconditional wording does not match this successful path. The behavior when arrival confirmation is omitted was not exercised.

## 5. Turn tool description advertises absent fields

`hab_turn(direction="right", degrees=20, include_images=true)` returned two turn steps, collision status, and four new RGB views. Neither result contained the advertised heading or Euclidean distance-to-goal fields. The description should reflect the observable interface and the benchmark's restriction on evaluator information.

## 6. Smaller schema and terminology discrepancies

- The gated point-navigation tool still accepts an optional compatibility `confirm_token` parameter. Both diagnostic calls executed immediately with no preview/confirmation round trip.
- The local navigation skill says to close with a “not-found report”; the documented benchmark outcomes are `achieved` and `blocked`.

## Confirmed functioning behavior

- Original arm: all four exposed tools successfully called.
- Observation arm: all six exposed tools successfully called. Ranging full frame and normalized ROI returned valid meter-valued depth statistics.
- Every actual initialization, turn and point-navigation result contained four image blocks with pixels. The model's final report about earlier navigation images being absent reflected the pruned historical context; the original tool results retained those images. World-model preview had zero image blocks in its original result.
- Both episodes closed successfully on their first achieved-close call.

## Current evaluation impact

The ongoing AstraNav-mesh OVON reproduction uses only the original four navigation tools and archived two skills. The world-model and ranging tools are excluded from its whitelist. The original skill/interface discrepancies remain relevant. This record distinguishes observed errors from untested edge cases.
