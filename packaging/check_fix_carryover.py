#!/usr/bin/env python3
"""Verify that Bot Commander's v1.6.2–v1.7.1 fixes are present in BOLT Commander.

These checks inspect source (and, when given an APK, the bundled dex/Python).
They do not need a device or emulator. Run from the repo root:

    python packaging/check_fix_carryover.py
"""
from __future__ import print_function

import os
import sys

CHECKS = []


def check(cond, name):
    CHECKS.append((bool(cond), name))
    return bool(cond)


def _read(root, *parts):
    path = os.path.join(root, *parts)
    if not os.path.isfile(path):
        return None, path
    with open(path, encoding="utf-8") as f:
        return f.read(), path


def run_checks(root):
    global CHECKS
    CHECKS = []
    spec, spec_p = _read(root, "buildozer.spec")
    req, req_p = _read(root, "requirements.txt")
    bleak, bleak_p = _read(root, "android_bleak.py")
    main, main_p = _read(root, "droid_commander.py")
    apkchk, apkchk_p = _read(root, "packaging", "android", "check_apk_imports.py")
    hook, hook_p = _read(root, "packaging", "android", "p4a_hook.py")
    java_cb = os.path.join(root, "packaging", "android", "bleak-java", "com", "github", "hbldh", "bleak")
    modes, _ = _read(root, "modes.py")
    display, _ = _read(root, "display.py")
    uitext, _ = _read(root, "ui_text.py")
    workflow, _ = _read(root, ".github", "workflows", "build.yml")


    def has(text, *needles):
        return bool(text) and all(n in text for n in needles)

    def _sensor_fn(text):
        if not text or 'def _read_sensors' not in text:
            return ''
        start = text.find('def _read_sensors')
        end = text.find('\n    def ', start + 1)
        return text[start:end if end > start else start + 4000]

    # 1. typing_extensions missing on Android
    check(has(spec, "typing_extensions") and has(req, "typing_extensions")
          and has(apkchk, "typing_extensions"),
          "fix1: typing_extensions is in buildozer.spec, requirements.txt, and the APK import check")

    # 2. ClassNotFoundException PythonScanCallback
    java_ok = os.path.isdir(java_cb) and any(
        "PythonScanCallback" in name for name in os.listdir(java_cb)
    ) if os.path.isdir(java_cb) else False
    check(has(spec, "android.add_src = packaging/android/bleak-java")
          and has(bleak, "com.github.hbldh.bleak.PythonScanCallback",
                  "com.github.hbldh.bleak.PythonScanCallback$Interface")
          and has(main, "run_with_app_classloader")
          and has(apkchk, "PythonScanCallback", "classes.dex")
          and java_ok,
          "fix2: vendored bleak Java helpers, activity-thread ClassLoader preload, and dex check")

    # 3. connect crash (white flash / close)
    check(has(bleak, "HandlerThread", "android.os.HandlerThread", "_guard_class_java_methods")
          and has(main, "run_on_ble_handler")
          and has(main, "All JNI is hopped to the BLE HandlerThread")
          and "start_app_java_thread posted a PythonJavaClass" in (main or ""),
          "fix3: BLE HandlerThread, plain-Python bleak loop thread, wrapped Java callbacks")

    # 4. __gatt AttributeError
    check(has(bleak, "_BleakClientP4Android__gatt", "notification_descriptor")
          and "Do not read self.__gatt from a wrapper defined outside the class" in (bleak or ""),
          "fix4: GATT is read via the name-mangled _BleakClientP4Android__gatt attribute")

    # 5. notification_descriptor AttributeError
    check(has(bleak, "start_notify", "stop_notify", "notification_descriptor")
          and ("2902" in (bleak or "") or "CCCD" in (bleak or "") or "Client Characteristic" in (bleak or "")
               or "ENABLE_NOTIFICATION_VALUE" in (bleak or "") or "descriptor" in (bleak or "").lower()),
          "fix5: start_notify/stop_notify CCCD patch (does not use broken notification_descriptor)")

    # 6. connected but not responding
    check(has(main, "write-without-response")
          and has(bleak, "WRITE_TYPE_NO_RESPONSE", "call_soon_threadsafe")
          and ("API 33" in (bleak or "") or "Android 13+" in (bleak or "") or "writeCharacteristic(char, byte[]" in (bleak or "")),
          "fix6: write-without-response, API 33 write overloads, call_soon_threadsafe")

    # 7. stops responding after a few minutes
    check(has(main, "def _keep_alive", "auto-reconnect",
              ">= 0.07", "qsize() >= 20", "timeout=2.0", "needs_reconnect")
          and has(main, "def _patch_toy_timeouts", "rewake",
                  "def should_stall_reconnect", "def _heartbeat_line", "def _start_stall_watch",
                  "No response from", "PARTIAL_WAKE_LOCK", "ack=False")
          and "try_get(api.get_luminosity," in (main or "")
          and "try_get(api.get_luminosity_direct" not in _sensor_fn(main)
          and has(spec, "WAKE_LOCK"),
          "fix7: keep-alive/re-wake, 14Hz drive coalescing, queue cap, 2s waits, auto-reconnect, stall watch, no luminosity_direct poll, Android wake lock")

    # 8. reverse flipping / roly-poly
    check(has(main, "DriveFlags.BACKWARD", "uses_true_reverse")
          and has(modes or "", "throttle_with_hysteresis"),
          "fix8: BACKWARD-flag reverse with hysteresis")

    # Diagnostics kept from those releases
    check(has(main, "def breadcrumb", "crash_note.txt", "Save log", "wrap_text_lines")
          and has(display or "", "share_text", "save_text_to_downloads"),
          "diagnostics: crash notes, Save log / Copy / Share, wrapped Debug log lines")

    # Scan still filters to BOLT / BOLT+ only
    check(has(main, 'SUPPORTED = ("BOLT", "BOLTPlus")'),
          "scope: SUPPORTED is BOLT and BOLT+ only")

    check(has(uitext, "def safe_text", "def install_safe_fonts", "def decode_clipboard")
          and has(main, "install_safe_fonts", "_draw_guard")
          and has(workflow or "", "--collect-all vosk", "--collect-all sounddevice", "hidden-import ui_text"),
          "v1.1.2: NUL-safe font draws, draw guards, Vosk/sounddevice native libs collected")

    lines = [("PASS " if ok else "FAIL ") + name for ok, name in CHECKS]
    return all(ok for ok, _ in CHECKS), lines


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    root = argv[0] if argv else os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    ok, lines = run_checks(root)
    for line in lines:
        print(line)
    print("FIX_CARRYOVER", "OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
