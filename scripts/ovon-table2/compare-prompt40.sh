#!/usr/bin/env bash
set -e -o pipefail
workspace=$(cd -- "$(dirname -- "$0")/../.." && pwd)
inputs=$1
before=$2
output=$3
resume=$4

source /hdd6/yangyu/supernav-setup/activate-supernav15-server102-habitatgs033.sh
export PYTHONPATH="$workspace/src" PYTHONUNBUFFERED=1
export LD_PRELOAD=/usr/lib/x86_64-linux-gnu/libGLdispatch.so.0:/usr/lib/x86_64-linux-gnu/libEGL.so.1
export PRUNE_UPSTREAM=https://api-slb.micuapi.ai/v1
export SUPERNAV_HM3D_SCENES_ROOT
SUPERNAV_HM3D_SCENES_ROOT=$(cat "$inputs/official-scenes-root.txt")
export HAB_DEFAULT_AGENT_NAVMESH=0
set -a
source /hdd6/yangyu/.supernav-micu.env
set +a
python=$SUPERNAV_HABITAT_PYTHON
cd "$workspace"

git log -1 --format='%H %s' > "$output/git-state.txt"
git status --short --branch >> "$output/git-state.txt"
"$python" "$workspace/scripts/ovon-table2/run-prompt-workers.py" "$inputs" "$before" "$output" "$resume"

for threshold in 0.25 1.0; do
  "$python" -m supernav score-objectnav --mtu3d-replica --success-distance "$threshold" \
    --runs-root "$output/closeup-episodes" --instructions "$inputs/instructions.json" \
    --scenes-root "$SUPERNAV_HM3D_SCENES_ROOT" --visuals-root "$before/visuals" \
    --out-json "$output/closeup-score-$threshold.json" --out-md "$output/closeup-score-$threshold.md"
  "$python" -m supernav score-objectnav --mtu3d-replica --success-distance "$threshold" \
    --runs-root "$output/episodes" --instructions "$inputs/instructions.json" \
    --scenes-root "$SUPERNAV_HM3D_SCENES_ROOT" --visuals-root "$output/visuals" \
    --out-json "$output/original-score-$threshold.json" --out-md "$output/original-score-$threshold.md"
done

"$python" - "$output" <<'PY'
import json
import sys
from pathlib import Path

output = Path(sys.argv[1])
task_ids = (output / 'task-ids.txt').read_text().splitlines()
comparison = {}
for threshold in ('0.25', '1.0'):
    before = json.loads((output / f'closeup-score-{threshold}.json').read_text())
    after = json.loads((output / f'original-score-{threshold}.json').read_text())
    closeup = {row['task_id']: row for row in before['episodes']}
    original = {row['task_id']: row for row in after['episodes']}
    if set(closeup) != set(task_ids) or set(original) != set(task_ids):
        raise SystemExit(f'Incomplete matched scores at {threshold} m')
    for task_id in task_ids:
        episode = Path(original[task_id]['run_dir'])
        if not (episode / 'metrics.json').is_file():
            raise SystemExit(f'Missing rerun metrics for {task_id}')
        metrics = json.loads((episode / 'metrics.json').read_text())
        trajectory = output / 'visuals' / f"{metrics['session_id']}.trajectory.json"
        if not trajectory.is_file():
            raise SystemExit(f'Missing rerun trajectory for {task_id}')
    comparison[threshold] = {
        'closeup_sr': before['summary']['sr'],
        'original_sr': after['summary']['sr'],
        'closeup_spl': before['summary']['spl'],
        'original_spl': after['summary']['spl'],
        'success_gained': [key for key in task_ids if original[key]['success'] and not closeup[key]['success']],
        'success_lost': [key for key in task_ids if closeup[key]['success'] and not original[key]['success']],
    }
(output / 'comparison.json').write_text(json.dumps(comparison, indent=2) + '\n')
print(json.dumps(comparison, indent=2))
PY
