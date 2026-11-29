#!/bin/bash
# Build Amigent.app for macOS, sign it with a Developer ID, notarize and staple it.
# The result goes to src/amigent/macos/Amigent.zip; `amigent-viewer --install`
# takes the app from there, so it carries the signature to every Mac.
#
# Needs: Xcode command line tools, a "Developer ID Application" certificate in the
# keychain and a notarytool keychain profile (AMIGENT_NOTARY_PROFILE, default
# fxchain-notary; make one with `xcrun notarytool store-credentials`).
# With several teams in the keychain, AMIGENT_SIGN_TEAM picks the identity by team ID.
# Instead of the profile, an App Store Connect API key: ASC_KEY_PATH, ASC_KEY_ID, ASC_ISSUER_ID.
# --no-notarize signs only.
set -euo pipefail
cd "$(dirname "$0")/.."
PROFILE="${AMIGENT_NOTARY_PROFILE:-fxchain-notary}"
NOTARIZE=1
[ "${1:-}" = "--no-notarize" ] && NOTARIZE=0

IDENTITY="${AMIGENT_SIGN_IDENTITY:-$(security find-identity -v -p codesigning \
  | sed -n 's/.*"\(Developer ID Application:[^"]*\)".*/\1/p' | grep -F "${AMIGENT_SIGN_TEAM:-}" | head -1 || true)}"
[ -n "$IDENTITY" ] || { echo "No 'Developer ID Application' certificate in the keychain."; exit 1; }
echo "Signing as: $IDENTITY"

PY="${PYTHON:-python3}"
[ -x .venv/bin/python3 ] && PY=.venv/bin/python3
OUT=build/mac
rm -rf "$OUT"; mkdir -p "$OUT"
PYTHONPATH=src "$PY" -m amigent.desktop --build-mac-app "$OUT" --sign "$IDENTITY" --universal
APP="$OUT/Amigent.app"
codesign --verify --strict --verbose=2 "$APP"
lipo -archs "$APP/Contents/MacOS/Amigent"

if [ "$NOTARIZE" = 1 ]; then
  ditto -c -k --keepParent "$APP" "$OUT/notarize.zip"
  AUTH=(--keychain-profile "$PROFILE")
  [ -n "${ASC_KEY_PATH:-}" ] && AUTH=(--key "$ASC_KEY_PATH" --key-id "$ASC_KEY_ID" --issuer "$ASC_ISSUER_ID")
  xcrun notarytool submit "$OUT/notarize.zip" "${AUTH[@]}" --wait
  xcrun stapler staple "$APP"
  xcrun stapler validate "$APP"
  spctl --assess --type execute --verbose=2 "$APP"
fi

ditto -c -k --keepParent "$APP" src/amigent/macos/Amigent.zip
ls -l src/amigent/macos/Amigent.zip
echo "Done. amigent-viewer --install now uses this app."
