#!/bin/sh
# Build the macOS (arm64) package of the "Bambu LAN connection" plugin, on a Mac. Windows package: build-package.ps1.
#
#   sh plugins-src/bambu-lan/build-package.sh [--skip-bridge]
#
# 1. builds and ad-hoc signs bridge/bambu-bridge (bridge/build-bambu-bridge.sh; --skip-bridge reuses the last build),
# 2. stages plugin.json, main.py, bambu_core.py, i18n/, bridge/bambu-bridge, bridge/cert/*.cer, cert/SOURCE.md and LICENSE.txt
#    into artifacts/plugin-build/bambu-lan-macos/package/,
# 3. zips it (plugin.json at the root, Unix modes kept so the bridge stays executable) to
#    artifacts/plugins/bambu-lan-<version>-macos-arm64.zip and writes its SHA-256 beside it ("<hex> *<file>").
#
# Nothing of Bambu Lab is in the package (see build-package.ps1). artifacts/ is gitignored; never commit the zip or the binary.
set -eu

SRC=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$SRC/../.." && pwd)
BUILD="$ROOT/artifacts/plugin-build/bambu-lan-macos"
BRIDGE="$BUILD/bridge"
STAGE="$BUILD/package"
OUT="$ROOT/artifacts/plugins"

VERSION=$(/usr/bin/python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["version"])' "$SRC/plugin.json")
[ -n "$VERSION" ] || { echo "build-package: plugin.json has no version" >&2; exit 1; }

if [ "${1:-}" != "--skip-bridge" ] || [ ! -x "$BRIDGE/bambu-bridge" ]; then
    sh "$SRC/bridge/build-bambu-bridge.sh"
fi
[ -x "$BRIDGE/bambu-bridge" ] || { echo "build-package: bambu-bridge was not built" >&2; exit 3; }

rm -rf "$STAGE"
mkdir -p "$STAGE/i18n" "$STAGE/bridge/cert"
cp "$SRC/plugin.json" "$SRC/main.py" "$SRC/bambu_core.py" "$STAGE/"
cp "$SRC"/i18n/*.json "$STAGE/i18n/"
cp "$BRIDGE/bambu-bridge" "$STAGE/bridge/"
cp "$BRIDGE"/cert/*.cer "$SRC/bridge/cert/SOURCE.md" "$STAGE/bridge/cert/"
cp "$ROOT/LICENSE.txt" "$STAGE/"
chmod 644 "$STAGE"/*.json "$STAGE"/*.py "$STAGE"/i18n/* "$STAGE"/bridge/cert/* "$STAGE/LICENSE.txt"
chmod 755 "$STAGE/bridge/bambu-bridge"
xattr -cr "$STAGE" 2>/dev/null || true

mkdir -p "$OUT"
NAME="bambu-lan-$VERSION-macos-arm64.zip"
rm -f "$OUT/$NAME"
(cd "$STAGE" && zip -q -X -r "$OUT/$NAME" plugin.json main.py bambu_core.py LICENSE.txt i18n bridge)
HASH=$(shasum -a 256 "$OUT/$NAME" | cut -d ' ' -f 1)
printf '%s *%s\n' "$HASH" "$NAME" > "$OUT/$NAME.sha256"
echo "built $OUT/$NAME"
echo "sha256 $HASH"
