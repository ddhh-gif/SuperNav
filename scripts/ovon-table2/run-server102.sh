#!/usr/bin/env bash
set -euo pipefail
if [ "$#" -ne 1 ]; then
  echo "Usage: run-server102.sh COMPLETE_EXPERIMENT_JSON" >&2
  exit 2
fi
script_dir=$(cd -- "$(dirname -- "$0")" && pwd)
config=$(realpath -- "$1")
python=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["environment"]["python"])' "$config")
workspace=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["workspace_root"])' "$config")
export PYTHONPATH="$workspace/src"
exec "$python" -u "$script_dir/launch_configured.py" --config "$config"
