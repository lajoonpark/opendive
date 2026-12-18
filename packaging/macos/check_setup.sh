#!/usr/bin/env bash
# What a signed, notarized release needs on this Mac, and what is missing. Changes nothing.
set -uo pipefail
source "$(dirname "$0")/config.sh"
ok=1
say() { printf '%-4s %s\n' "$1" "$2"; }

if [[ "$(uname -s)" == Darwin && "$(uname -m)" == arm64 ]]; then say ok "Apple Silicon Mac"; else say NO "needs an Apple Silicon Mac"; ok=0; fi
if xcode-select -p >/dev/null 2>&1 && command -v clang >/dev/null; then say ok "Command Line Tools ($(xcode-select -p))"
else say NO "Command Line Tools: run xcode-select --install"; ok=0; fi
if xcrun --find notarytool >/dev/null 2>&1; then say ok "notarytool"; else say NO "notarytool (comes with Xcode or the Command Line Tools)"; ok=0; fi

ids="$(security find-identity -v -p codesigning 2>/dev/null | sed -n 's/.*"\(Developer ID Application: .*\)"/\1/p')"
if [[ -n "${OPENDIVE_SIGN_IDENTITY:-}" ]]; then
  if security find-identity -v -p codesigning | grep -qF "\"$OPENDIVE_SIGN_IDENTITY\""; then say ok "signing identity: $OPENDIVE_SIGN_IDENTITY"
  else say NO "OPENDIVE_SIGN_IDENTITY is not a valid identity in the keychain: $OPENDIVE_SIGN_IDENTITY"; ok=0; fi
elif [[ -n "$ids" ]]; then say ok "Developer ID Application certificate: $(echo "$ids" | head -1)"
else say NO "no Developer ID Application certificate with its private key in the keychain (README: Signing setup, step 1)"; ok=0; fi

if [[ -n "${NOTARY_KEY_PATH:-}" ]]; then say ok "notary key from the environment ($NOTARY_KEY_ID)"
elif xcrun notarytool history --keychain-profile "$OPENDIVE_NOTARY_PROFILE" >/dev/null 2>&1; then
  say ok "notary profile \"$OPENDIVE_NOTARY_PROFILE\" (Apple accepted the credentials)"
else say NO "notary profile \"$OPENDIVE_NOTARY_PROFILE\" missing or refused (README: Signing setup, step 2)"; ok=0; fi

[[ -f "$REPO_ROOT/assets/icon/OpenDive.icns" ]] && say ok "app icon" || say "--" "assets/icon/OpenDive.icns missing: generic icon"
[[ $ok == 1 ]] && { echo "Ready for release.sh"; exit 0; }
echo "Not ready: fix the NO lines above"; exit 1
