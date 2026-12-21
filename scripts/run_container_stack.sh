#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
exec env -i PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 \
 PYTHONPATH="$PWD/src" .venv-onyx/bin/python scripts/container_stack.py "$@"
