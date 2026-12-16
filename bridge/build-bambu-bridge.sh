#!/bin/sh
# Build the macOS bambu-bridge (arm64, Apple clang, libc++ like the Bambu plug-in's dylib) and ad-hoc sign it.
# Output: artifacts/plugin-build/bambu-lan-macos/bridge/bambu-bridge (gitignored, never committed) plus cert/.
# Part of the Bambu LAN plugin (plugins-src/bambu-lan, D-DEV-001 13); build-package.sh runs it. Windows: build-bambu-bridge.ps1.
# Usage (on a Mac with the Xcode command line tools): sh plugins-src/bambu-lan/bridge/build-bambu-bridge.sh
#
# Signing: ad-hoc (codesign -s -), no hardened runtime, no entitlements. Checked on macOS 26.7.1 arm64 with the 02.08.04.60
# plug-in (2026-12-15): probe, init and 40 s of LAN discovery run fine. With the hardened runtime (--options runtime) dlopen
# refuses the plug-in ("different Team IDs") unless com.apple.security.cs.disable-library-validation is granted; OrcaSlicer's
# hardened app also grants com.apple.security.cs.allow-unsigned-executable-memory (scripts/disable_validation.entitlements)
# because the plug-in rewrites one of its own code pages. Neither applies to this non-hardened bridge. If the bridge is ever
# signed with the hardened runtime (notarization), give the bridge (not the app) both keys, as OrcaSlicer does.
set -eu

SRC=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$SRC/../../.." && pwd)
OUT="$ROOT/artifacts/plugin-build/bambu-lan-macos/bridge"
MIN_MACOS=${MIN_MACOS:-12.0}

mkdir -p "$OUT/cert"
clang++ -std=c++17 -O2 -DNDEBUG -Wall -Wextra -arch arm64 -mmacosx-version-min="$MIN_MACOS" \
    -o "$OUT/bambu-bridge" "$SRC/bambu_bridge.cpp"
strip -x "$OUT/bambu-bridge"
codesign --force -s - "$OUT/bambu-bridge"
chmod 755 "$OUT/bambu-bridge"

# Public CA certificates the plug-in reads for TLS (see cert/SOURCE.md).
cp -f "$SRC/cert/printer.cer" "$SRC/cert/slicer_base64.cer" "$OUT/cert/"

{
    echo "clang: $(clang++ --version | head -n 1)"
    echo "min macOS: $MIN_MACOS"
    echo "bambu-bridge sha256: $(shasum -a 256 "$OUT/bambu-bridge" | cut -d ' ' -f 1)"
} > "$OUT/build-bambu-bridge.txt"
echo "built $OUT/bambu-bridge"
