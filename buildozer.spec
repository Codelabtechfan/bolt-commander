[app]
title = BOLT Commander
package.name = boltcommander
package.domain = org.codelabtechfan
source.dir = .
source.include_exts = py,png,jpg,kv,atlas,ttf,txt,json,md,pem
source.exclude_dirs = tests,.buildozer,bin,dist,.git,__pycache__,packaging/linux,.github
source.exclude_patterns = *.apk,*.aab,*.exe,*.pyc
version.regex = VERSION = "([0-9.]+)"
version.filename = %(source.dir)s/droid_commander.py
# Same Python stack as the desktop app. bleak 1.1.1+ has p4android BLE fixes.
requirements = python3,pygame,numpy==1.22.3,cython,pyjnius,android,bleak==1.1.1,spherov2==0.12.1,transforms3d,certifi,typing_extensions
presplash.filename = %(source.dir)s/packaging/bolt-commander.png
icon.filename = %(source.dir)s/packaging/bolt-commander.png
# p4a v2024.01.21 accepts a single --orientation. android.manifest.orientation
# is written into the APK (fullSensor keeps ChromeOS freeform / flips working).
# uses-feature / resizeableActivity are applied by the hook AFTER p4a writes
# the manifest (do not use android.features or extra_manifest_* — this p4a
# either rejects --feature or breaks XML quoting on those flags).
orientation = landscape
android.manifest.orientation = fullSensor
fullscreen = 0
# SIDEload APK (not a Play Store AAB)
android.release_artifact = apk
android.api = 34
android.minapi = 24
android.sdk = 34
android.ndk = 25b
android.accept_sdk_license = True
# Phones (arm64) + Chromebooks / emulators (x86_64)
android.archs = arm64-v8a, x86_64
android.permissions = INTERNET,ACCESS_NETWORK_STATE,BLUETOOTH,BLUETOOTH_ADMIN,ACCESS_FINE_LOCATION,ACCESS_COARSE_LOCATION,BLUETOOTH_SCAN,BLUETOOTH_CONNECT,RECORD_AUDIO,WAKE_LOCK
# Do not use android.features: p4a v2024.01.21 does not accept --feature.
# uses-feature required=false (Chromebook / no telephony) is injected by p4a_hook.py.
android.supports_screens = small,normal,large,xlarge
android.wakelock = True
android.meta_data = WindowManagerPreference:FreeformWindowSize=tablet,WindowManagerPreference:FreeformWindowOrientation=landscape
android.allow_backup = True
p4a.bootstrap = sdl2
p4a.hook = packaging/android/p4a_hook.py
# Compile bleak's p4android Java helpers (PythonScanCallback etc.) into classes.dex.
android.add_src = packaging/android/bleak-java
p4a.local_recipes = packaging/android/p4a-recipes
# Stick to a p4a release that ships CPython 3.11, not 3.14 (Cython/pygame fail on 3.14).
p4a.branch = v2024.01.21

[buildozer]
log_level = 2
warn_on_root = 0
