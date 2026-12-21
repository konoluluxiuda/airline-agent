#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
output=${1:?Usage: scripts/run_version_evidence_probe.sh NEW_EVIDENCE_DIRECTORY}
exec env -i PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PWD/src" \
 .venv-onyx/bin/python scripts/run_postgres_probe.py "$output" --suite version_data
