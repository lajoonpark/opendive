#!/usr/bin/env bash
# Build dist/OpenDive.app on an Apple Silicon Mac: a self-contained app with its own Python inside.
#
#   packaging/macos/build.sh            # build, then sign ad-hoc (runs on this Mac only)
#   packaging/macos/release.sh          # build, sign with Developer ID, notarize, make the DMG
#
# Needs: macOS on Apple Silicon, the Xcode Command Line Tools (clang, codesign: `xcode-select --install`),
# internet for the first build (the Python download is cached in build/macos/cache, wheels in pip's cache).
#
# What goes where inside the app (see packaging/macos/README.md):
#   Contents/MacOS/OpenDive          launcher.c: runs the bundled Python in-process on `opendive.app`
#   Contents/Resources/python/       python-build-standalone + the pinned wheels (requirements-app.txt)
#   Contents/Resources/app/          the fastcu and opendive packages, LICENSE, the build's pip freeze
#   Contents/Resources/OpenDive.icns assets/icon/OpenDive.icns
set -euo pipefail
source "$(dirname "$0")/config.sh"

[[ "$(uname -s)" == Darwin ]] || die "build.sh runs on macOS (it compiles the launcher and signs the app)"
[[ "$(uname -m)" == arm64 ]] || die "build.sh needs an Apple Silicon Mac (the app is arm64 only)"
command -v clang >/dev/null || die "clang not found: run xcode-select --install"
[[ -n "$VERSION" ]] || die "no __version__ in opendive/__init__.py"

BUILD_NUMBER="${OPENDIVE_BUILD_NUMBER:-$(git -C "$REPO_ROOT" rev-list --count HEAD 2>/dev/null || echo 1)}"
CACHE="$OPENDIVE_BUILD/cache"
RES="$APP/Contents/Resources"
PYHOME="$RES/python"
PY="$PYHOME/bin/python$PY_MM"
SITE="$PYHOME/lib/python$PY_MM/site-packages"
mkdir -p "$CACHE" "$OPENDIVE_DIST"

step "Python $PBS_PYTHON (python-build-standalone $PBS_TAG)"
TARBALL="$CACHE/$PBS_FILE"
if [[ ! -f "$TARBALL" ]]; then
  curl -fL --retry 3 -o "$TARBALL.part" "$PBS_URL"
  mv "$TARBALL.part" "$TARBALL"
fi
echo "$PBS_SHA256  $TARBALL" | shasum -a 256 -c - >/dev/null || { rm -f "$TARBALL"; die "sha256 mismatch for $PBS_FILE (removed; run again)"; }

step "Fresh bundle at $APP"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$RES/app"
tar -xzf "$TARBALL" -C "$RES"                     # -> Resources/python
# Not needed in the app: Tk (tkinter, IDLE and their Tcl/Tk libraries), the test suite, the dev tools
rm -rf "$PYHOME"/lib/{itcl*,tcl*,tk*,thread*,libtcl*,libtk*} "$PYHOME/share" \
       "$PYHOME"/lib/python"$PY_MM"/{tkinter,idlelib,turtledemo,test,ensurepip} \
       "$PYHOME"/lib/python"$PY_MM"/lib-dynload/_tkinter* \
       "$PYHOME"/bin/{idle3*,2to3*,pydoc3*}

step "Packages (requirements-app.txt)"
"$PY" -m pip install --disable-pip-version-check --no-warn-script-location --only-binary=:all: \
  --no-compile -q -r "$PACKAGING/requirements-app.txt"
"$PY" -m pip freeze --disable-pip-version-check > "$RES/app/BUILD-REQUIREMENTS.txt"
"$PY" -m pip uninstall --disable-pip-version-check -y -q pip setuptools wheel 2>/dev/null || true
rm -rf "$SITE"/torch/include "$SITE"/torch/share/cmake          # C++ headers for building extensions: 65 MB
find "$SITE" -name '__pycache__' -type d -prune -exec rm -rf {} +

step "OpenDive itself"
for pkg in fastcu opendive; do
  rsync -a --exclude '__pycache__' --exclude '*.pyc' "$REPO_ROOT/$pkg" "$RES/app/"
done
cp "$REPO_ROOT/LICENSE" "$RES/app/"
echo "../../../../app" > "$SITE/opendive-app.pth"                  # Resources/app on sys.path
git -C "$REPO_ROOT" rev-parse HEAD > "$RES/app/BUILD-COMMIT" 2>/dev/null || echo unknown > "$RES/app/BUILD-COMMIT"

step "Bytecode (the signed bundle is read-only, so it is compiled now)"
"$PY" -m compileall -q -j 0 --invalidation-mode unchecked-hash "$RES/app" "$PYHOME/lib/python$PY_MM" >/dev/null || true

step "Launcher"
clang -O2 -Wall -arch arm64 -mmacosx-version-min="$OPENDIVE_MIN_MACOS" \
  -I"$PYHOME/include/python$PY_MM" "$PACKAGING/launcher.c" \
  -L"$PYHOME/lib" -lpython"$PY_MM" -Wl,-rpath,@executable_path/../Resources/python/lib \
  -o "$APP/Contents/MacOS/OpenDive"
rm -rf "$PYHOME/include" "$PYHOME"/lib/pkgconfig "$PYHOME"/lib/libpython*.tbd* "$PYHOME"/bin/python*-config

step "Info.plist and icon"
sed -e "s/@BUNDLE_ID@/$OPENDIVE_BUNDLE_ID/" -e "s/@VERSION@/$VERSION/" -e "s/@BUILD@/$BUILD_NUMBER/" \
    -e "s/@MIN_MACOS@/$OPENDIVE_MIN_MACOS/" "$PACKAGING/Info.plist.in" > "$APP/Contents/Info.plist"
printf 'APPL????' > "$APP/Contents/PkgInfo"
if [[ -f "$REPO_ROOT/assets/icon/OpenDive.icns" ]]; then
  cp "$REPO_ROOT/assets/icon/OpenDive.icns" "$RES/OpenDive.icns"
  cp "$REPO_ROOT/assets/icon/"MenuBarIconTemplate*.png "$RES/"     # the bird in the menu bar
else
  echo "warning: assets/icon/OpenDive.icns not found: the app gets the generic icon" >&2
  plutil -remove CFBundleIconFile "$APP/Contents/Info.plist"
fi
plutil -lint "$APP/Contents/Info.plist" >/dev/null

step "Smoke test: the bundled Python imports OpenDive and its models' libraries"
OPENDIVE_SMOKE=1 "$PY" -I -c '
import sys; sys.path.insert(0, sys.argv[1])
import opendive, opendive.app, fastcu.live.__main__, fastcu.models.d1_2b, fastcu.posttrain.model, fastcu.live.voice
import torch, torchvision, PIL, transformers, sentence_transformers, sounddevice, soundfile, AppKit, Quartz, WebKit
from transformers import MoonshineStreamingForConditionalGeneration   # Earlybird: fails if torchvision and torch disagree
torchvision.ops.nms
print("ok: OpenDive", opendive.__version__, "| torch", torch.__version__, "| mps", torch.backends.mps.is_available())
' "$RES/app"

if [[ "${OPENDIVE_SKIP_SIGN:-}" != 1 ]]; then
  OPENDIVE_SIGN_IDENTITY="${OPENDIVE_SIGN_IDENTITY:--}" "$PACKAGING/sign.sh" "$APP"
fi

step "Built $APP ($(du -sh "$APP" | cut -f1), version $VERSION build $BUILD_NUMBER)"
