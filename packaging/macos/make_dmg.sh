#!/usr/bin/env bash
# Put OpenDive.app in a compressed disk image: a styled drag-to-Applications window (dmg/background.png,
# dmg/settings.py, through dmgbuild), signed when a Developer ID identity is set.
#
#   packaging/macos/make_dmg.sh [path/to/OpenDive.app]     -> dist/OpenDive-<version>.dmg
#
# dmgbuild runs in its own small Python under build/macos/tools (never inside the app). If it cannot be
# installed (offline), the image is made with hdiutil alone: same contents, plain window.
set -euo pipefail
source "$(dirname "$0")/config.sh"
SRC="${1:-$APP}"
[[ -d "$SRC" ]] || die "no app at $SRC"
DMG="$OPENDIVE_DIST/OpenDive-$VERSION.dmg"
DMGBUILD_VERSION=2.0.0
TOOLS="$OPENDIVE_BUILD/tools"
rm -f "$DMG"

dmgbuild_python() {
  local py="$TOOLS/python/bin/python$PY_MM"
  if [[ ! -x "$py" ]]; then
    local tarball="$OPENDIVE_BUILD/cache/$PBS_FILE"
    [[ -f "$tarball" ]] || curl -fsSL --retry 3 -o "$tarball" "$PBS_URL"
    echo "$PBS_SHA256  $tarball" | shasum -a 256 -c - >/dev/null || return 1
    rm -rf "$TOOLS" && mkdir -p "$TOOLS" && tar -xzf "$tarball" -C "$TOOLS" || return 1
  fi
  "$py" -c "import dmgbuild" 2>/dev/null ||
    "$py" -m pip install -q --disable-pip-version-check "dmgbuild==$DMGBUILD_VERSION" >/dev/null || return 1
  echo "$py"
}

step "Disk image $DMG"
if PY_TOOLS="$(dmgbuild_python)"; then
  ICON=""
  [[ -f "$REPO_ROOT/assets/icon/OpenDive.icns" ]] && ICON="$REPO_ROOT/assets/icon/OpenDive.icns"
  "$PY_TOOLS" -m dmgbuild -s "$PACKAGING/dmg/settings.py" -D app="$SRC" \
    -D background="$PACKAGING/dmg/background.png" -D icon="$ICON" "OpenDive" "$DMG"
else
  echo "warning: dmgbuild unavailable: plain disk image" >&2
  STAGE="$OPENDIVE_BUILD/dmg"
  rm -rf "$STAGE" && mkdir -p "$STAGE"
  ditto "$SRC" "$STAGE/OpenDive.app"               # ditto keeps the signature and the stapled ticket
  ln -s /Applications "$STAGE/Applications"
  hdiutil create -quiet -volname "OpenDive" -srcfolder "$STAGE" -fs HFS+ -format ULFO -ov "$DMG"
  rm -rf "$STAGE"
fi

IDENTITY="${OPENDIVE_SIGN_IDENTITY:-}"
if [[ -n "$IDENTITY" && "$IDENTITY" != "-" ]]; then
  codesign --force --sign "$IDENTITY" --timestamp "$DMG"
  codesign --verify --verbose=1 "$DMG"
fi
echo "$(du -h "$DMG" | cut -f1)  $DMG"
