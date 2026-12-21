#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
output=${1:?Usage: scripts/run_delivery_replay.sh NEW_EVIDENCE_DIRECTORY}
case "$output" in evidence/*) ;; *) echo 'Use a project evidence directory' >&2; exit 2;; esac
if [ -e "$output" ]; then echo 'Output already exists' >&2; exit 2; fi
mkdir -p "$output"
output=$(realpath "$output")
sh scripts/run_delivery_check.sh --output "$output/preflight.json" > "$output/preflight.log" 2>&1
exec env -i PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 \
 PROBE_OUTPUT="$output" PYTHONPATH="$PWD/src:$PWD/integration/delivery_probe" \
 PLAYWRIGHT_BROWSERS_PATH="$PWD/runtime/browser-cache" \
 FONTCONFIG_FILE="$PWD/runtime/browser-fonts/fonts.conf" \
 .venv-onyx/bin/python -m unittest \
 test_replay.DeliveryReplay.test_walkthrough \
 test_replay.DeliveryReplay.test_07_editor_upload_preview_download_and_member_controls \
 test_replay.DeliveryReplay.test_04_restart_queue_and_unknown_receipt -v \
 > "$output/tests.log" 2>&1
