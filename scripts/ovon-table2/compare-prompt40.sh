#!/usr/bin/env bash
set -e -o pipefail
workspace=$(cd -- "$(dirname -- "$0")/../.." && pwd)
inputs=$1
before=$2
output=$3

source /hdd6/yangyu/supernav-setup/activate-supernav15-server102-habitatgs033.sh
export PYTHONPATH="$workspace/src" PYTHONUNBUFFERED=1
export LD_PRELOAD=/usr/lib/x86_64-linux-gnu/libGLdispatch.so.0:/usr/lib/x86_64-linux-gnu/libEGL.so.1
export SUPERNAV_TABLE2_RUN_DIR="$output"
export PRUNE_UPSTREAM=https://api-slb.micuapi.ai/v1
export HAB_BENCH_RELAY_BASE_URL="http://127.0.0.1:$PRUNE_PORT/v1"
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
"$python" - "$before" "$output" <<'PY'
import json
import os
import sys
from itertools import islice
from pathlib import Path

before, output = map(Path, sys.argv[1:])
with (before / 'episodes/results.jsonl').open() as file:
    cohort = [json.loads(line) for line in islice(file, 40)]
task_ids = [row['task_id'] for row in cohort]
if len(set(task_ids)) != 40:
    raise SystemExit('Expected the first 40 completed episodes to have distinct task IDs')

baseline = output / 'closeup-episodes'
baseline.mkdir()
for row in cohort:
    episode = before / 'episodes' / row['run_id']
    trajectory = before / 'visuals' / f"{row['session_id']}.trajectory.json"
    if not (episode / 'metrics.json').is_file() or not trajectory.is_file():
        raise SystemExit(f"Missing baseline episode data for {row['task_id']}")
    (baseline / episode.name).symlink_to(episode, target_is_directory=True)

(output / 'task-ids.txt').write_text('\n'.join(task_ids) + '\n')
config = json.loads((before / 'experiment.json').read_text())
config['mcp']['environment']['HAB_GPU_DEVICE_ID'] = os.environ['EVAL_GPU']
config['output_dir'] = str(output / 'episodes')
config['visuals_root'] = str(output / 'visuals')
(output / 'experiment.json').write_text(json.dumps(config, indent=2) + '\n')
PY

"$python" -V
bash "$inputs/run.sh" --task-ids "$(paste -sd, "$output/task-ids.txt")"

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
