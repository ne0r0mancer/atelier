#!/bin/bash
# Build Atelier.app, sign it with the Developer ID, notarize the DMG and write the Sparkle appcast.
#
#   desktop/build.sh <x.y.z>                       release build: dist/Atelier-x.y.z-arm64.dmg + dist/appcast.xml
#   NO_NOTARIZE=1 desktop/build.sh <x.y.z>          signed, not notarized (quick local try)
#   DOWNLOAD_PREFIX=http://127.0.0.1:8941/ desktop/build.sh <x.y.z>   where the appcast says the DMGs are
#
# Needs, once (same set-up as Smalt, docs/ci.md there):
#   - a "Developer ID Application" identity in the login keychain (ATELIER_SIGN_IDENTITY to pick one)
#   - a notarytool profile (ATELIER_NOTARY_PROFILE, default smalt-notary-key: same Apple team)
#   - Sparkle's EdDSA private key in ~/.config/atelier/sparkle-private.key (SPARKLE_KEY_FILE), its public
#     half in ~/.config/atelier/sparkle-public.key (goes into Info.plist as SUPublicEDKey)
#   - desktop/setup.sh: the build venv (desktop/.venv, requirements.txt) and Sparkle 2.10.0 (desktop/vendor)
# CI: ATELIER_NOTARY_KEYCHAIN = the keychain holding the notary profile.
# The DMG is for the architecture of the Python in .venv (arm64 here); build an x86_64 one on an Intel Python.
# Nothing is published: dist/ holds the DMG and the appcast; publishing is a separate, manual step.
set -euo pipefail

VERSION="${1:?usage: desktop/build.sh <x.y.z>}"
[[ "$VERSION" =~ ^([0-9]+)\.([0-9]+)\.([0-9]+)$ ]] || { echo "version must be x.y.z" >&2; exit 1; }
BUILD_NUMBER=$(( BASH_REMATCH[1] * 10000 + BASH_REMATCH[2] * 100 + BASH_REMATCH[3] ))
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(dirname "$HERE")"
PY="$HERE/.venv/bin/python"
SPARKLE="$HERE/vendor/sparkle"
ARCH="$("$PY" -c 'import platform; print(platform.machine())')"
OUT="$HERE/dist"
WORK="$HERE/build"
APP="$WORK/dist/Atelier.app"
DMG="$OUT/Atelier-$VERSION-$ARCH.dmg"
FEED_URL="${FEED_URL:-https://github.com/ne0r0mancer/atelier/releases/latest/download/appcast.xml}"
DOWNLOAD_PREFIX="${DOWNLOAD_PREFIX:-https://github.com/ne0r0mancer/atelier/releases/download/v$VERSION/}"
KEY_FILE="${SPARKLE_KEY_FILE:-$HOME/.config/atelier/sparkle-private.key}"
PUBLIC_KEY="$(cat "${SPARKLE_PUBLIC_KEY_FILE:-$HOME/.config/atelier/sparkle-public.key}")"
NOTARY_PROFILE="${ATELIER_NOTARY_PROFILE:-smalt-notary-key}"
SIGN_ID="${ATELIER_SIGN_IDENTITY:-$(security find-identity -v -p codesigning | awk -F'"' '/Developer ID Application/{print $2; exit}')}"
[ -n "$SIGN_ID" ] || { echo "no Developer ID Application identity in the keychain" >&2; exit 1; }
[ -d "$SPARKLE/Sparkle.framework" ] || { echo "Sparkle missing: unpack Sparkle-2.10.0.tar.xz into $SPARKLE" >&2; exit 1; }

echo "==> Atelier $VERSION ($BUILD_NUMBER, $ARCH)"
rm -rf "$WORK" && mkdir -p "$WORK/res" "$OUT"

# Resources the board and dispatcher need at run time, with this build's version.
cp -R "$ROOT/public" "$WORK/res/public"
mkdir -p "$WORK/res/bin" && cp "$ROOT/bin/run-card" "$ROOT/bin/board" "$WORK/res/bin/"
cp -R "$ROOT/skills" "$WORK/res/skills"
echo "$VERSION" > "$WORK/res/VERSION"
cp "$ROOT/CHANGELOG.md" "$WORK/res/CHANGELOG.md"

# Icon from the board's 512 px icon.
ICONSET="$WORK/Atelier.iconset" && mkdir -p "$ICONSET"
for s in 16 32 128 256 512; do
  sips -z $s $s "$ROOT/public/icon-512.png" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  d=$((s * 2)); [ $d -le 512 ] && sips -z $d $d "$ROOT/public/icon-512.png" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$WORK/Atelier.icns"

echo "==> pyinstaller"
cat > "$WORK/Atelier.spec" <<SPEC
import os
a = Analysis([r"$HERE/atelier_app.py"], pathex=[r"$ROOT"], hiddenimports=["server", "dispatcher"],
             excludes=["cryptography", "tkinter"],
             datas=[(r"$WORK/res/public", "public"), (r"$WORK/res/bin", "bin"), (r"$WORK/res/skills", "skills"),
                    (r"$WORK/res/VERSION", "."), (r"$WORK/res/CHANGELOG.md", ".")])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Atelier", console=False, target_arch="$ARCH")
coll = COLLECT(exe, a.binaries, a.datas, name="Atelier")
app = BUNDLE(coll, name="Atelier.app", icon=r"$WORK/Atelier.icns", bundle_identifier="app.atelier.mac",
  info_plist={
    "CFBundleName": "Atelier", "CFBundleDisplayName": "Atelier",
    "CFBundleShortVersionString": "$VERSION", "CFBundleVersion": "$BUILD_NUMBER",
    "LSMinimumSystemVersion": "12.0", "NSHighResolutionCapable": True,
    "SUFeedURL": "$FEED_URL", "SUPublicEDKey": "$PUBLIC_KEY",
    "SUEnableAutomaticChecks": True, "SUAutomaticallyUpdate": True, "SUScheduledCheckInterval": 3600,
    "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
  })
SPEC
(cd "$WORK" && "$PY" -m PyInstaller --noconfirm --log-level WARN --distpath "$WORK/dist" --workpath "$WORK/pyi" Atelier.spec)
chmod +x "$APP/Contents/Resources/bin/run-card" "$APP/Contents/Resources/bin/board"

echo "==> Sparkle.framework"
ditto "$SPARKLE/Sparkle.framework" "$APP/Contents/Frameworks/Sparkle.framework"

echo "==> sign: $SIGN_ID"
sign() { codesign --force --options runtime --timestamp --sign "$SIGN_ID" "$@"; }
# inside-out: Sparkle's helpers, then every Mach-O PyInstaller collected, then frameworks, then the app
FW="$APP/Contents/Frameworks/Sparkle.framework/Versions/B"
for x in "$FW/XPCServices/"*.xpc "$FW/Autoupdate" "$FW/Updater.app"; do sign "$x"; done
sign "$APP/Contents/Frameworks/Sparkle.framework"
find "$APP/Contents" -type f \( -name "*.so" -o -name "*.dylib" \) -not -path "*/Sparkle.framework/*" -print0 \
  | xargs -0 -n 20 codesign --force --options runtime --timestamp --sign "$SIGN_ID"
find "$APP/Contents/Frameworks" -maxdepth 1 -name "*.framework" -not -name "Sparkle.framework" -print0 \
  | xargs -0 -I{} codesign --force --options runtime --timestamp --sign "$SIGN_ID" {}
# Any other Mach-O file left (Python.framework's binary, the Python shared lib PyInstaller renames)
find "$APP/Contents/Frameworks" -type f -not -path "*/Sparkle.framework/*" -perm +111 -print0 \
  | while IFS= read -r -d '' f; do file -b "$f" | grep -q Mach-O && sign "$f"; done
sign --entitlements "$HERE/Atelier.entitlements" "$APP"
codesign --verify --deep --strict --verbose=2 "$APP" 2>&1 | tail -2

echo "==> dmg"
STAGE="$WORK/dmg" && mkdir -p "$STAGE"
ditto "$APP" "$STAGE/Atelier.app"
ln -s /Applications "$STAGE/Applications"
rm -f "$DMG"
hdiutil create -volname "Atelier" -srcfolder "$STAGE" -ov -format UDZO "$DMG" >/dev/null
codesign --force --timestamp --sign "$SIGN_ID" "$DMG"

if [ -z "${NO_NOTARIZE:-}" ]; then
  echo "==> notarize (a few minutes)"
  nk=(); [ -n "${ATELIER_NOTARY_KEYCHAIN:-}" ] && nk=(--keychain "$ATELIER_NOTARY_KEYCHAIN")
  xcrun notarytool submit "$DMG" --keychain-profile "$NOTARY_PROFILE" ${nk[@]+"${nk[@]}"} --wait | tee "$WORK/notary.log"
  grep -q "status: Accepted" "$WORK/notary.log" || { echo "notarization failed: xcrun notarytool log <id> --keychain-profile $NOTARY_PROFILE" >&2; exit 1; }
  xcrun stapler staple "$DMG"
  spctl --assess --type open --context context:primary-signature --verbose "$DMG"
fi

echo "==> appcast"
# generate_appcast reads every DMG in dist/ and keeps the items of an existing dist/appcast.xml.
"$SPARKLE/bin/generate_appcast" "$OUT" --ed-key-file "$KEY_FILE" --download-url-prefix "$DOWNLOAD_PREFIX" \
  --maximum-deltas 0
echo "==> done: $DMG  and  $OUT/appcast.xml"
