#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
output=${1:?Usage: scripts/run_onyx_probe.sh NEW_OUTPUT_DIRECTORY}
# Refuse overwriting a previous run, preserving first failures and retests.
if [ -e "$output" ]; then echo "Output already exists: $output" >&2; exit 2; fi
mkdir -p "$output"
output=$(realpath "$output")
/usr/bin/time -v -o "$output/resources.txt" env -i \
 PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 ONYX_AIRGAPPED=true \
 LOG_TO_FILE=false LITELLM_LOCAL_MODEL_COST_MAP=True \
 TIKTOKEN_CACHE_DIR="$PWD/runtime/tokenizer-cache" PROBE_OUTPUT="$output" \
 PYTHONPATH="$PWD/reference/onyx/backend:$PWD/src" \
 unshare --user --map-root-user --net \
 prlimit --as=4294967296 --cpu=60 \
 timeout 60 .venv-onyx/bin/python -m unittest discover -s integration/onyx_probe -v \
 > "$output/tests.log" 2>&1
