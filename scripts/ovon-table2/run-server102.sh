#!/usr/bin/env bash
set -e -o pipefail
script_dir=$(cd -- "$(dirname -- "$0")" && pwd)
workspace=$(cd -- "$script_dir/../.." && pwd)
inputs=$(realpath -- "$1")
run_root=$(realpath -- "$2")
shift 2
name=$(basename -- "$run_root")

source /hdd6/yangyu/supernav-setup/activate-supernav15-server102-habitatgs033.sh
export PYTHONPATH="$workspace/src"
export SUPERNAV_TABLE2_INPUT_ROOT="$inputs"
export SUPERNAV_HM3D_SCENES_ROOT
SUPERNAV_HM3D_SCENES_ROOT=$(cat "$inputs/official-scenes-root.txt")
export SUPERNAV_SCENE_DATASET_CONFIG="$inputs/scenes/val/hm3d_ovon_mtu3d120.scene_dataset_config.json"
export HAB_DEFAULT_AGENT_NAVMESH=0
export LD_PRELOAD=/usr/lib/x86_64-linux-gnu/libGLdispatch.so.0:/usr/lib/x86_64-linux-gnu/libEGL.so.1
export HTTPS_PROXY=http://127.0.0.1:7890 HTTP_PROXY=http://127.0.0.1:7890 ALL_PROXY=http://127.0.0.1:7890
export https_proxy="$HTTPS_PROXY" http_proxy="$HTTP_PROXY" all_proxy="$ALL_PROXY"
export NO_PROXY=127.0.0.1,localhost,::1
export no_proxy="$NO_PROXY"

cd "$workspace"
python="$SUPERNAV_HABITAT_PYTHON"
config="$run_root/experiment.json"
"$python" - "$inputs" "$run_root" "$script_dir" <<'PY'
import json
from pathlib import Path
import sys

inputs, run, scripts = map(Path, sys.argv[1:])
config = json.loads((inputs / "experiment.json").read_text())
config["output_dir"] = str(run / "episodes")
config["visuals_root"] = str(run / "visuals")
config["skill_runtime"] = {
    "root": str(inputs / "table2-inputs/skills"),
    "skill_set_id": "ovon-table2-archived",
}
config["arms"] = {"default": {
    "skill_name": "global-navigation-gt-planner",
    "skill_names": ["global-navigation-gt-planner", "localnav-pointnav-gt-planner"],
}}
config["agents"]["codex"].update(
    command=str(scripts / "codex-table2"),
    provider_mode="user",
    extra_args=[
        "-c", 'model_reasoning_effort="high"',
        "-c", "model_provider=openai",
        "-c", 'openai_base_url="http://127.0.0.1:8997/backend-api/codex"',
        "-c", "features.enable_request_compression=false",
    ],
)
with (run / "experiment.json").open("x") as output:
    json.dump(config, output, indent=2)
PY
git log -1 --format='%H %s' >"$run_root/git-state.txt"
git status --short --branch >>"$run_root/git-state.txt"

if ss -H -ltn 'sport = :8997' | grep -q .; then
  echo "Port 8997 is already in use" >&2
  exit 1
fi
setsid nohup "$python" "$script_dir/prune.py" --listen-port 8997 \
  --upstream https://chatgpt.com/backend-api/codex \
  </dev/null >"$run_root/prune.log" 2>&1 &
proxy_pid=$!
printf '%s\n' "$proxy_pid" >"$run_root/prune.pid"
trap 'kill "$proxy_pid" 2>/dev/null || :' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
for _ in {1..30}; do
  if ss -H -ltn 'sport = :8997' | grep -q .; then break; fi
  kill -0 "$proxy_pid"
  sleep 0.2
done
if ! ss -H -ltn 'sport = :8997' | grep -q .; then
  echo "Image proxy startup failed. See $run_root/prune.log" >&2
  exit 1
fi

"$python" -m supernav run --config "$config" --arms default --reps 1 \
  --bridge-port 19045 --run-tag "$name" --sweep-id "$name" "$@"
for threshold in 0.25 1.0; do
  "$python" -m supernav score-objectnav --mtu3d-replica --success-distance "$threshold" \
    --runs-root "$run_root/episodes" --instructions "$inputs/instructions.json" \
    --scenes-root "$SUPERNAV_HM3D_SCENES_ROOT" --visuals-root "$run_root/visuals" \
    --out-json "$run_root/score-$threshold.json" --out-md "$run_root/score-$threshold.md"
done
