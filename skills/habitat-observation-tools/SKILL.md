---
name: habitat-observation-tools
description: Measure depth in a current front-view region or preview four RGB views at an agent-relative candidate position during Habitat-GS navigation.
---

# Habitat-GS Observation Tools

- **Measure.** Use `hab_ranging` to estimate distance to a front-view region.
  Pass `roi=[x1,y1,x2,y2]` with normalized left-to-right and top-to-bottom
  coordinates. Omit it for the full front frame. Read the depth statistics in
  meters and use the valid pixel count to detect missing measurements.
- **Preview.** Use `hab_world_model(position=[right,up,forward], relative=true)`
  when a view from a visually grounded candidate would inform your next move.
  Offsets are in meters from the current pose. For example, `[0,0,1]` previews
  one meter ahead at the current floor height. Read the returned front, right,
  back, and left RGB images in that order.
- **Act.** The preview restores your current pose. Ground any actual hop in the
  latest surround from init, a turn, or the walker. Use the active walker to
  move, then use its returned surround for goal or stop evidence.
