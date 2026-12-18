# Settings shared by the packaging scripts. Each one can be overridden from the environment.

# The app's identity. macOS ties Microphone / Accessibility / Screen Recording grants to it:
# changing it later means every user grants the permissions again.
: "${OPENDIVE_BUNDLE_ID:=com.sahilmahendrakar.opendive}"
: "${OPENDIVE_MIN_MACOS:=14.0}"

# The Python inside the app: python-build-standalone (relocatable CPython builds), pinned with its sha256
# from the release's SHA256SUMS. To move to a newer one: change the three values, run build.sh.
: "${PBS_TAG:=20261215}"
: "${PBS_PYTHON:=3.12.16}"
: "${PBS_SHA256:=608715a9847420a9928bdf8d2fb8138b85fdd688880a5f957c25513160597255}"
PBS_FILE="cpython-${PBS_PYTHON}+${PBS_TAG}-aarch64-apple-darwin-install_only_stripped.tar.gz"
PBS_URL="https://github.com/astral-sh/python-build-standalone/releases/download/${PBS_TAG}/${PBS_FILE//+/%2B}"
PY_MM="${PBS_PYTHON%.*}"            # 3.12

# Signing and notarization (sign.sh, notarize.sh). The identity is the full certificate name as
# `security find-identity -v -p codesigning` prints it, or "-" for an ad-hoc signature (this Mac only).
: "${OPENDIVE_SIGN_IDENTITY:=}"
: "${OPENDIVE_NOTARY_PROFILE:=OpenDive}"    # made once with `xcrun notarytool store-credentials OpenDive ...`

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PACKAGING="$REPO_ROOT/packaging/macos"
: "${OPENDIVE_DIST:=$REPO_ROOT/dist}"
: "${OPENDIVE_BUILD:=$REPO_ROOT/build/macos}"
APP="$OPENDIVE_DIST/OpenDive.app"
VERSION="$(sed -n 's/^__version__ = "\(.*\)".*/\1/p' "$REPO_ROOT/opendive/__init__.py")"

die() { echo "error: $*" >&2; exit 1; }
step() { printf '\n==> %s\n' "$*"; }
