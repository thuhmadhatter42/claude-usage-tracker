#!/bin/bash
set -e
DEST="$(cd "${1:?usage: build.sh <checkout>}" && pwd -P)"
APPS="${JUSAGE_APPS_DIR:-/Applications}"
JUSAGE_APPS_DIR="$APPS" bash "$DEST/install.sh" --no-launch
[ -d "$APPS/jusage.app" ] || exit 1
ditto "$APPS/jusage.app" "$DEST/jusage.app"
