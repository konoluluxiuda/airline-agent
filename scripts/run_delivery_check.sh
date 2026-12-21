#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
exec env -i PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 \
 PYTHONPATH="$PWD/src" PLAYWRIGHT_BROWSERS_PATH="$PWD/runtime/browser-cache" \
 FONTCONFIG_FILE="$PWD/runtime/browser-fonts/fonts.conf" \
 .venv-onyx/bin/python scripts/check_delivery.py "$@"
