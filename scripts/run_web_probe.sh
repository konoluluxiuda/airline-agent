#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
output=${1:?Usage: scripts/run_web_probe.sh NEW_OUTPUT_DIRECTORY}
if [ -e "$output" ]; then echo "Output already exists: $output" >&2; exit 2; fi
mkdir -p "$output"
output=$(realpath "$output")
/usr/bin/time -v -o "$output/resources.txt" env -i \
 PATH=/usr/bin:/bin:/usr/sbin:/sbin PYTHONDONTWRITEBYTECODE=1 ONYX_AIRGAPPED=true \
 LOG_TO_FILE=false LITELLM_LOCAL_MODEL_COST_MAP=True \
 TIKTOKEN_CACHE_DIR="$PWD/runtime/tokenizer-cache" PROBE_OUTPUT="$output" \
 PLAYWRIGHT_BROWSERS_PATH="$PWD/runtime/browser-cache" \
 FONTCONFIG_FILE="$PWD/runtime/browser-fonts/fonts.conf" \
 PYTHONPATH="$PWD/reference/onyx/backend:$PWD/src" \
 unshare --user --map-root-user --net sh -c \
 'ip link set lo up; exec timeout 120 .venv-onyx/bin/python -m unittest discover -s integration/web_probe -v' \
 > "$output/tests.log" 2>&1
