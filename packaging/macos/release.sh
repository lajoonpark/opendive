#!/usr/bin/env bash
# The whole release on an Apple Silicon Mac: build, sign with Developer ID, notarize and staple the app,
# make the DMG, sign, notarize and staple it. Ends with dist/OpenDive-<version>.dmg and its sha256.
#
#   packaging/macos/release.sh
#
# One-time setup (packaging/macos/README.md, "Signing setup"): a Developer ID Application certificate in the
# login keychain, and the notary profile "OpenDive". packaging/macos/check_setup.sh says what is missing.
set -euo pipefail
source "$(dirname "$0")/config.sh"

"$PACKAGING/check_setup.sh"
export OPENDIVE_SIGN_IDENTITY="${OPENDIVE_SIGN_IDENTITY:-$(security find-identity -v -p codesigning | sed -n 's/.*"\(Developer ID Application: .*\)"/\1/p' | head -1)}"

OPENDIVE_SKIP_SIGN=1 "$PACKAGING/build.sh"
"$PACKAGING/sign.sh" "$APP"
"$PACKAGING/notarize.sh" "$APP"
"$PACKAGING/make_dmg.sh" "$APP"
DMG="$OPENDIVE_DIST/OpenDive-$VERSION.dmg"
"$PACKAGING/notarize.sh" "$DMG"

step "Gatekeeper's verdict (what a downloaded copy will get)"
spctl --assess --type execute --verbose "$APP"
spctl --assess --type open --context context:primary-signature --verbose "$DMG"
shasum -a 256 "$DMG" | tee "$DMG.sha256"
echo
echo "Release ready: $DMG"
