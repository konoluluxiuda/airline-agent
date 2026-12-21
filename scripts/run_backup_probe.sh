#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
output=${1:?Usage: scripts/run_backup_probe.sh NEW_EVIDENCE_DIRECTORY}
case "$output" in evidence/*) ;; *) exit 2;; esac
if [ -e "$output" ]; then echo 'Output already exists' >&2; exit 2; fi
mkdir -p "$output"
output=$(realpath "$output")
exec env -i PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 \
 PROBE_OUTPUT="$output" PYTHONPATH="$PWD/src" \
 .venv-onyx/bin/python -m unittest discover -s integration/backup_probe -v \
 > "$output/tests.log" 2>&1
