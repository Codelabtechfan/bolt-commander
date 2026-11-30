#!/bin/bash
# Build a sideloadable APK with Buildozer. Signs with a release keystore when
# ANDROID_KEYSTORE (base64) + password/alias secrets are set; otherwise debug.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
VERSION="$(grep -oP '^VERSION = "\K[^"]+' droid_commander.py)"
OUT="$ROOT/dist/android"
mkdir -p "$OUT" "$ROOT/bin"

MODE=debug
if [[ -n "${ANDROID_KEYSTORE:-}" || -n "${ANDROID_KEYSTORE_BASE64:-}" ]]; then
    MODE=release
    KS="$ROOT/.keystore-ci"
    if [[ -n "${ANDROID_KEYSTORE_BASE64:-}" ]]; then
        echo "$ANDROID_KEYSTORE_BASE64" | base64 -d > "$KS"
    elif [[ -f "${ANDROID_KEYSTORE}" ]]; then
        cp "$ANDROID_KEYSTORE" "$KS"
    else
        echo "$ANDROID_KEYSTORE" | base64 -d > "$KS"
    fi
    export P4A_RELEASE_KEYSTORE="$KS"
    export P4A_RELEASE_KEYSTORE_PASSWD="${ANDROID_KEYSTORE_PASSWORD:?release keystore password missing}"
    export P4A_RELEASE_KEYALIAS="${ANDROID_KEY_ALIAS:-boltcommander}"
    export P4A_RELEASE_KEYALIAS_PASSWD="${ANDROID_KEY_PASSWORD:-$P4A_RELEASE_KEYSTORE_PASSWD}"
    # also the names buildozer reads from the spec / env
    export ANDROID_KEYSTORE="$KS"
fi

echo "Building Android APK ($MODE) for v$VERSION"
# Accept SDK licences when the SDK already exists from a cache hit.
if [[ -x "$HOME/.buildozer/android/platform/android-sdk/cmdline-tools/latest/bin/sdkmanager" ]]; then
    set +o pipefail
    yes | "$HOME/.buildozer/android/platform/android-sdk/cmdline-tools/latest/bin/sdkmanager" --licenses >/dev/null 2>&1 || true
    set -o pipefail
fi
# Do not pipe `yes` into buildozer: with pipefail, `yes` exiting 141 looks like a failed build.
buildozer android "$MODE"

# Collect the APK
mapfile -t APKS < <(find bin "$ROOT/.buildozer" -name '*.apk' -type f 2>/dev/null | sort)
if [[ ${#APKS[@]} -eq 0 ]]; then
    echo "No APK produced" >&2
    find bin "$ROOT/.buildozer" -name '*.apk' -o -name '*.aab' 2>/dev/null | head
    exit 1
fi
# Prefer a release / non-debug BoltCommander-like name
PICK="${APKS[-1]}"
for a in "${APKS[@]}"; do
    n="$(basename "$a" | tr 'A-Z' 'a-z')"
    if [[ "$n" == *release* || "$n" != *debug* ]]; then
        PICK="$a"
    fi
done
if [[ "$MODE" == release ]]; then
    DEST="$OUT/BoltCommander-${VERSION}.apk"
else
    DEST="$OUT/BoltCommander-${VERSION}-debug.apk"
    # still also publish a stable name so the updater can find BoltCommander*.apk
    cp -f "$PICK" "$OUT/BoltCommander-${VERSION}.apk"
fi
cp -f "$PICK" "$DEST"
ls -lh "$OUT"
# If we have aapt/apkanalyzer, record whether touchscreen is not required
if command -v aapt >/dev/null 2>&1; then
    aapt dump badging "$DEST" | tee "$OUT/badging.txt" || true
fi
# tidy keystore copy
rm -f "$ROOT/.keystore-ci"
echo "APK_PATH=$DEST"
