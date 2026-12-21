#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
exec env -i PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 ONYX_AIRGAPPED=true \
 LOG_TO_FILE=false LITELLM_LOCAL_MODEL_COST_MAP=True \
 TIKTOKEN_CACHE_DIR="$PWD/runtime/tokenizer-cache" \
 PYTHONPATH="$PWD/reference/onyx/backend:$PWD/src" \
 .venv-onyx/bin/python scripts/local_worker.py "$@"
