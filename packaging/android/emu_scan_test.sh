#!/bin/bash
# 1) Install the official v1.6.3 APK, tap the real SCAN button, and require
#    the ClassNotFoundException (proves the test reproduces the bug).
# 2) Install the APK under test, run --scan-test through the same scan()
#    function + worker thread the GUI uses, and require no class/import error.
set -euo pipefail

PKG="org.codelabtechfan.boltcommander"
ACTIVITY="$PKG/org.kivy.android.PythonActivity"
TIMEOUT="${SCAN_TEST_TIMEOUT:-120}"
HERE=$(cd "$(dirname "$0")" && pwd)
V163_URL="${V163_APK_URL:-https://github.com/Codelabtechfan/bolt-commander/releases/download/v1.6.3/BoltCommander-1.6.3.apk}"

APK="${1:-}"
if [[ -z "$APK" ]]; then
    APK=$(ls dist/android/BoltCommander-*.apk 2>/dev/null | grep -v debug | head -n1 || true)
    if [[ -z "$APK" ]]; then
        APK=$(ls dist/android/*.apk 2>/dev/null | head -n1 || true)
    fi
fi
if [[ -z "$APK" || ! -f "$APK" ]]; then
    echo "FAIL: no APK found to install (looked in dist/android)" >&2
    ls -la dist/android 2>/dev/null || true
    exit 1
fi
echo "Using candidate APK: $APK ($(wc -c < "$APK") bytes)"

echo "Waiting for adb device..."
adb wait-for-device
for i in $(seq 1 90); do
    boot=$(adb shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')
    if [[ "$boot" == "1" ]]; then
        echo "Emulator booted (waited ${i}s after adb connect)"
        break
    fi
    sleep 2
    if [[ $i -eq 90 ]]; then
        echo "FAIL: emulator did not reach boot_completed" >&2
        adb devices -l || true
        exit 1
    fi
done
sleep 3
adb shell echo ok >/dev/null
adb shell input keyevent KEYCODE_WAKEUP >/dev/null 2>&1 || true
adb shell input keyevent KEYCODE_MENU >/dev/null 2>&1 || true

# Root is available on the AVD and lets us read the app's log.txt
# (release APKs are not debuggable, so run-as often fails).
adb root >/dev/null 2>&1 || true
sleep 2
adb wait-for-device

grant_perms() {
    echo "Granting Bluetooth / location permissions (ignore unsupported ones)"
    for perm in \
        android.permission.ACCESS_FINE_LOCATION \
        android.permission.ACCESS_COARSE_LOCATION \
        android.permission.ACCESS_BACKGROUND_LOCATION \
        android.permission.BLUETOOTH \
        android.permission.BLUETOOTH_ADMIN \
        android.permission.BLUETOOTH_SCAN \
        android.permission.BLUETOOTH_CONNECT \
        android.permission.INTERNET \
        android.permission.ACCESS_NETWORK_STATE
    do
        adb shell pm grant "$PKG" "$perm" 2>/dev/null || true
    done
    adb shell appops set "$PKG" ACCESS_FINE_LOCATION allow 2>/dev/null || true
    adb shell appops set "$PKG" ACCESS_COARSE_LOCATION allow 2>/dev/null || true
    adb shell appops set "$PKG" ACCESS_BACKGROUND_LOCATION allow 2>/dev/null || true
    adb shell svc bluetooth enable 2>/dev/null || true
    adb shell settings put global bluetooth_on 1 2>/dev/null || true
    adb shell cmd bluetooth_manager enable 2>/dev/null || true
}

install_apk() {
    local apk="$1"
    echo "Installing $apk"
    if ! adb install -r -t -g "$apk"; then
        sleep 5
        adb install -r -t -g "$apk"
    fi
    grant_perms
}

start_logcat() {
    local log="$1"
    : > "$log"
    adb logcat -c || true
    adb logcat -v time > "$log" 2>/dev/null &
    echo $!
}

stop_logcat() {
    local pid="${1:-}"
    sleep 1
    if [[ -n "$pid" ]]; then
        kill "$pid" >/dev/null 2>&1 || true
        wait "$pid" 2>/dev/null || true
    fi
}

pull_app_log() {
    local dest="$1"
    : > "$dest"
    echo "adb identity: $(adb shell id 2>/dev/null | tr -d '\r')"
    adb shell ls -la /data/user/0/$PKG/files/ /data/data/$PKG/files/ 2>&1 | sed 's/\r$//' | tail -n 40 || true
    adb shell find /data/user/0/$PKG /data/data/$PKG -name log.txt 2>/dev/null | sed 's/\r$//' || true
    for p in \
        /data/user/0/$PKG/files/bolt-commander/log.txt \
        /data/data/$PKG/files/bolt-commander/log.txt \
        /data/user/0/$PKG/files/log.txt \
        /data/data/$PKG/files/log.txt
    do
        if adb exec-out cat "$p" > "$dest" 2>/tmp/pull_log_err; then
            if [[ -s "$dest" ]] && ! grep -q "No such file or directory" "$dest"; then
                echo "Pulled app log $p ($(wc -c < "$dest") bytes)"
                return 0
            fi
        fi
        : > "$dest"
    done
    echo "No app log.txt readable"
    cat /tmp/pull_log_err 2>/dev/null || true
    return 1
}

has_cnfe() {
    local f="$1"
    grep -E 'ClassNotFoundException|NoClassDefFoundError' "$f" >/dev/null 2>&1 \
        && grep -E 'PythonScanCallback|PythonBluetoothGattCallback|hbldh.bleak' "$f" >/dev/null 2>&1
}

has_scan_failed_cnfe() {
    local f="$1"
    grep -E 'Scan failed:.*ClassNotFoundException|Scan failed:.*PythonScanCallback' "$f" >/dev/null 2>&1
}

pip install --user -q pillow >/dev/null 2>&1 || pip3 install -q pillow >/dev/null 2>&1 || true

tap_scan_button() {
    # The SCAN button is drawn by pygame, so uiautomator cannot see it.
    # Screencap coordinates can disagree with SDL event space (windowed
    # 1080x720 on a 1080x1920 display, letterbox, status bar). Tap the
    # detected blob and a grid of likely canvas mappings.
    local cap=screen.png
    adb exec-out screencap -p > "$cap" 2>/dev/null || true
    cp -f "$cap" "screen-scan.png" 2>/dev/null || true
    echo "wm size: $(adb shell wm size 2>/dev/null | tr -d '\r')"
    local points=()
    if [[ -s "$cap" ]]; then
        python3 "$HERE/tap_scan_button.py" "$cap" | tee scan_button.txt || true
        while read -r _tag x y; do
            points+=("$x $y")
        done < <(awk '/^TAP_GRID|^SCAN_BUTTON/{print $1, $2, $3}' scan_button.txt)
    fi
    # Extra guesses if the screenshot locator is slightly off SDL event space
    points+=("69 722" "69 738" "69 754" "69 768" "90 722" "69 153")
    local g
    for g in "${points[@]}"; do
        echo "Tapping $g"
        # shellcheck disable=SC2086
        adb shell input tap $g || true
        sleep 0.15
    done
}

# ---------------------------------------------------------------------------
# Phase A: official v1.6.3 must still fail on the real GUI SCAN button.
# ---------------------------------------------------------------------------
echo "======= PHASE A: reproduce v1.6.3 GUI SCAN ClassNotFoundException ======="
V163_APK="BoltCommander-1.6.3-official.apk"
if [[ ! -f "$V163_APK" ]]; then
    echo "Downloading official v1.6.3 APK"
    curl -fsSL -o "$V163_APK" "$V163_URL"
fi
echo "Official v1.6.3 APK: $(wc -c < "$V163_APK") bytes"
install_apk "$V163_APK"

LOG_A=emu_scan_v163_logcat.txt
LPID=$(start_logcat "$LOG_A")
echo "Starting v1.6.3 GUI (no --scan-test extras)"
adb shell am start -n "$ACTIVITY" -a android.intent.action.MAIN
grant_perms
# First launch unpacks the Python bundle and draws the pygame UI.
echo "Waiting for v1.6.3 UI (first launch unpacks the Python bundle)..."
ready=0
for i in $(seq 1 90); do
    if grep -E 'pythonutil: Initialized|Loading library: python3|Android SDL|onCreate|Choreographer' "$LOG_A" >/dev/null 2>&1; then
        sleep 15
        ready=1
        break
    fi
    sleep 2
done
if [[ $ready -eq 0 ]]; then
    echo "v1.6.3 did not appear to start in time; still trying to tap SCAN"
    sleep 15
fi

# A couple of attempts: dismiss an OS permission dialog if any, then tap SCAN.
for attempt in 1 2 3; do
    echo "v1.6.3 SCAN tap attempt $attempt"
    adb shell input keyevent KEYCODE_WAKEUP >/dev/null 2>&1 || true
    tap_scan_button
    sleep 12
    pull_app_log emu_scan_v163_app_log.txt || true
    if has_cnfe "$LOG_A" || has_cnfe emu_scan_v163_app_log.txt || has_scan_failed_cnfe "$LOG_A" || has_scan_failed_cnfe emu_scan_v163_app_log.txt; then
        break
    fi
done
stop_logcat "$LPID"
pull_app_log emu_scan_v163_app_log.txt || true
cat "$LOG_A" emu_scan_v163_app_log.txt > emu_scan_v163_combined.txt 2>/dev/null || cp "$LOG_A" emu_scan_v163_combined.txt

echo "======= v1.6.3 relevant log ======="
grep -E 'SCAN_TEST|Scan failed|ClassNotFound|PythonScanCallback|hbldh|BoltCommander|scan start' emu_scan_v163_combined.txt | tail -n 80 || true
echo "======= end v1.6.3 relevant log ======="

if has_cnfe emu_scan_v163_combined.txt || has_scan_failed_cnfe emu_scan_v163_combined.txt; then
    line=$(grep -E 'ClassNotFoundException|Scan failed:.*PythonScanCallback' emu_scan_v163_combined.txt | head -n 1)
    echo "REPRO_V1.6.3_FAIL $line" | tee emu_scan_repro_v163.txt
    echo "PHASE A PASSED: v1.6.3 GUI SCAN reproduced ClassNotFoundException"
else
    echo "FAIL: could not reproduce v1.6.3 GUI SCAN ClassNotFoundException" >&2
    echo "----- v1.6.3 app log -----"
    cat emu_scan_v163_app_log.txt 2>/dev/null || true
    echo "----- last 80 v1.6.3 logcat lines -----"
    tail -n 80 "$LOG_A" || true
    exit 1
fi

adb shell am force-stop "$PKG" >/dev/null 2>&1 || true
adb uninstall "$PKG" >/dev/null 2>&1 || true
sleep 2

# ---------------------------------------------------------------------------
# Phase B: candidate APK, same scan() + worker-thread path as the SCAN button.
# ---------------------------------------------------------------------------
echo "======= PHASE B: v1.6.4+ --scan-test on the GUI SCAN thread model ======="
install_apk "$APK"
LOG=emu_scan_logcat.txt
LPID=$(start_logcat "$LOG")
trap 'kill $LPID >/dev/null 2>&1 || true' EXIT

echo "Starting scan-test activity"
adb shell am start -n "$ACTIVITY" --es scan_test 1 --es args "--scan-test"
grant_perms

found=0
for i in $(seq 1 "$TIMEOUT"); do
    if grep -E 'SCAN_TEST( RESULT)?:' "$LOG" >/dev/null 2>&1; then
        found=1
        break
    fi
    if grep -E 'ClassNotFoundException|FATAL EXCEPTION' "$LOG" >/dev/null 2>&1; then
        sleep 3
        if grep -E 'SCAN_TEST( RESULT)?:' "$LOG" >/dev/null 2>&1; then
            found=1
        fi
        break
    fi
    sleep 1
done

stop_logcat "$LPID"
trap - EXIT
adb logcat -d -v time >> "$LOG" 2>/dev/null || true

echo "======= logcat (relevant) ======="
grep -E 'SCAN_TEST|BoltCommander|ClassNotFound|ImportError|ModuleNotFound|JVM exception|PythonScanCallback|FATAL EXCEPTION|AndroidRuntime|calling scan' "$LOG" | tail -n 160 || true
echo "======= end relevant logcat ======="

if ! grep -E 'SCAN_TEST( RESULT)?:' "$LOG" >/dev/null 2>&1; then
    echo "FAIL: app did not report a SCAN_TEST result within ${TIMEOUT}s" >&2
    if grep -E 'ClassNotFoundException|NoClassDefFoundError|ModuleNotFoundError|No module named' "$LOG" >/dev/null 2>&1; then
        echo "FAIL: ClassNotFoundException / ImportError in logcat" >&2
    fi
    echo "----- last 200 logcat lines -----"
    tail -n 200 "$LOG" || true
    exit 1
fi

echo "======= SCAN_TEST lines ======="
grep -E 'SCAN_TEST' "$LOG" | tee emu_scan_result.txt
echo "======= end SCAN_TEST lines ======="

if grep -E 'SCAN_TEST FAIL|ClassNotFoundException|NoClassDefFoundError|ModuleNotFoundError' "$LOG" >/dev/null 2>&1; then
    echo "FAIL: scan test reported a missing class or import error" >&2
    exit 1
fi
if grep -E 'SCAN_TEST RESULT: FAIL' "$LOG" >/dev/null 2>&1; then
    echo "FAIL: SCAN_TEST RESULT: FAIL" >&2
    exit 1
fi
if ! grep -E 'SCAN_TEST OK|SCAN_TEST RESULT: OK' "$LOG" >/dev/null 2>&1; then
    echo "FAIL: SCAN_TEST did not report OK" >&2
    exit 1
fi
if ! grep -E 'background thread|GUI SCAN path' "$LOG" >/dev/null 2>&1; then
    echo "FAIL: scan-test did not go through the GUI worker-thread path" >&2
    exit 1
fi
echo "PHASE B PASSED: candidate APK scan() on a background thread is OK"
echo "EMU SCAN TEST PASSED"
exit 0
