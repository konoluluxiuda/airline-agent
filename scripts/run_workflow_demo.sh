#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
output=${1:?Usage: scripts/run_workflow_demo.sh runtime/NEW_DEMO_DIRECTORY}
env -i PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 ONYX_AIRGAPPED=true \
 LOG_TO_FILE=false LITELLM_LOCAL_MODEL_COST_MAP=True \
 TIKTOKEN_CACHE_DIR="$PWD/runtime/tokenizer-cache" \
 PYTHONPATH="$PWD/reference/onyx/backend:$PWD/src" \
 unshare --user --map-root-user --net prlimit --as=4294967296 --cpu=60 \
 timeout 60 .venv-onyx/bin/python scripts/local_workflow_demo.py "$output"
