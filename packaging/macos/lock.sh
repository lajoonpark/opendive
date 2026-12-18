#!/usr/bin/env bash
# Pin requirements-app.in into requirements-app.txt for an Apple Silicon Mac (macOS 14+, the app's Python),
# wheels only. Runs on any OS with uv (https://docs.astral.sh/uv/). Run it after changing requirements.txt.
set -euo pipefail
source "$(dirname "$0")/config.sh"
cd "$PACKAGING"
grep -v '^pytest' ../../requirements.txt > build-requirements.tmp
sed 's#-r ../../requirements.txt#-r build-requirements.tmp#' requirements-app.in > requirements-app.tmp.in
MACOSX_DEPLOYMENT_TARGET="$OPENDIVE_MIN_MACOS" uv pip compile requirements-app.tmp.in \
  --python-platform aarch64-apple-darwin --python-version "$PY_MM" --only-binary :all: \
  --no-header --annotation-style line -q -o requirements-app.txt
rm -f build-requirements.tmp requirements-app.tmp.in
{ echo "# Pinned by packaging/macos/lock.sh from requirements-app.in (macOS $OPENDIVE_MIN_MACOS+, arm64, Python $PY_MM)."
  echo "# Do not edit by hand: change requirements.txt or requirements-app.in and run lock.sh."
  cat requirements-app.txt; } > requirements-app.tmp && mv requirements-app.tmp requirements-app.txt
echo "wrote $PACKAGING/requirements-app.txt ($(grep -c '==' requirements-app.txt) packages)"
