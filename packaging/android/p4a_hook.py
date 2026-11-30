"""python-for-android hook: ChromeOS-friendly manifest (touchscreen not required, resizable)."""
import os, re

FEATURES = """
    <uses-feature android:name="android.hardware.touchscreen" android:required="false" />
    <uses-feature android:name="android.hardware.touchscreen.multitouch" android:required="false" />
    <uses-feature android:name="android.hardware.telephony" android:required="false" />
    <uses-feature android:name="android.hardware.bluetooth" android:required="false" />
    <uses-feature android:name="android.hardware.bluetooth_le" android:required="false" />
    <uses-feature android:name="android.hardware.gamepad" android:required="false" />
    <uses-feature android:name="android.hardware.wifi" android:required="false" />
    <uses-feature android:name="android.hardware.microphone" android:required="false" />
"""

ACTIVITY_ATTRS = {
    "android:resizeableActivity": "true",
    "android:screenOrientation": "fullSensor",
    "android:configChanges": "orientation|keyboard|keyboardHidden|screenSize|smallestScreenSize|screenLayout|uiMode|navigation|density",
}

APP_ATTRS = {
    "android:resizeableActivity": "true",
    "android:isGame": "true",
}

META = """
        <meta-data android:name="WindowManagerPreference:FreeformWindowSize" android:value="tablet" />
        <meta-data android:name="WindowManagerPreference:FreeformWindowOrientation" android:value="landscape" />
"""


def _patch_file(path):
    if not path or not os.path.isfile(path):
        return False
    txt = open(path, encoding="utf-8").read()
    orig = txt
    if "android.hardware.touchscreen" not in txt:
        txt = txt.replace("<application", FEATURES + "    <application", 1)
        if FEATURES.strip() not in txt and "<manifest" in txt:
            txt = txt.replace("</manifest>", FEATURES + "</manifest>", 1)
    for k, v in APP_ATTRS.items():
        if re.search(k + r'\s*=', txt) is None:
            txt = re.sub(r"<application\b", "<application " + k + '="' + v + '"', txt, count=1)
        else:
            txt = re.sub(k + r'="[^"]*"', k + '="' + v + '"', txt)
    for k, v in ACTIVITY_ATTRS.items():
        if k == "android:configChanges" and "android:configChanges" in txt:
            # merge our tokens into existing configChanges on the launch activity
            def _merge(m):
                have = set(m.group(1).split("|"))
                want = set(v.split("|"))
                return 'android:configChanges="' + "|".join(sorted(have | want)) + '"'
            txt = re.sub(r'android:configChanges="([^"]*)"', _merge, txt, count=1)
        elif k == "android:screenOrientation" and "android:screenOrientation" in txt:
            # p4a writes a single orientation first; replace it with fullSensor
            txt = re.sub(r'android:screenOrientation="[^"]*"', k + '="' + v + '"', txt, count=1)
        elif k not in txt.split("<activity", 1)[-1] if "<activity" in txt else True:
            txt = re.sub(r"<activity\b", "<activity " + k + '="' + v + '"', txt, count=1)
    if "WindowManagerPreference:FreeformWindowSize" not in txt:
        txt = txt.replace("</application>", META + "    </application>", 1)
    # buildozer's extra_manifest_application_arguments can leave \ " in the file
    txt = txt.replace('\\"', '"').replace('\"', '"')
    if txt != orig:
        try:
            import xml.etree.ElementTree as ET
            ET.fromstring(txt)
        except Exception as e:
            print("p4a_hook: refusing to write invalid XML to", path, ":", e)
            return False
        open(path, "w", encoding="utf-8").write(txt)
        return True
    return False


def _find_manifests(root):
    found = []
    if not root or not os.path.isdir(root):
        return found
    for dirpath, _, files in os.walk(root):
        for n in files:
            if n == "AndroidManifest.xml":
                path = os.path.join(dirpath, n)
                low = path.replace("\\", "/").lower()
                # skip third-party / test manifests inside SDL and image libs
                if any(s in low for s in (
                    "/androidtest/", "/external/", "/libavif/", "/src/androidtest",
                    "/build/intermediates/", "/packaged_manifests/", "/merged_manifest",
                    "/merged_manifests/",
                )):
                    continue
                found.append(path)
    return found


def _patch_all(ctx, when):
    """Patch every app manifest we can see. p4a writes src/main/AndroidManifest.xml
    during parse_args_and_make_package, which is AFTER before_apk_build, so
    after_apk_build / before_apk_assemble are the hooks that actually catch it.
    """
    roots = []
    for attr in ("dist_dir", "build_dir", "apk_dir"):
        v = getattr(ctx, attr, None)
        if v:
            roots.append(v)
    # cwd is the dist dir during apk packaging
    for extra in (os.getcwd(), os.path.join(os.getcwd(), "src", "main"),
                  os.path.join(os.getcwd(), ".buildozer")):
        roots.append(extra)
    # Prefer the gradle app manifest if it already exists
    preferred = [
        os.path.join(os.getcwd(), "src", "main", "AndroidManifest.xml"),
    ]
    dist = getattr(ctx, "dist_dir", None)
    if dist:
        preferred.append(os.path.join(dist, "src", "main", "AndroidManifest.xml"))
    seen = set()
    paths = list(preferred)
    for root in roots:
        paths.extend(_find_manifests(root))
    for path in paths:
        if not path or path in seen or not os.path.isfile(path):
            continue
        seen.add(path)
        try:
            if _patch_file(path):
                print("p4a_hook: patched (%s)" % when, path)
        except Exception as e:
            print("p4a_hook: failed (%s)" % when, path, e)



def _bleak_java_src():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "bleak-java")


def _prepare_bleak_java(ctx, when):
    """android.add_src already compiles packaging/android/bleak-java. Remove any
    extra copies a previous hook left under the dist tree so Gradle does not
    see duplicate classes (the v1.6.3 first CI run failed on that).
    """
    import shutil
    vendor = os.path.abspath(_bleak_java_src())
    roots = []
    for attr in ("dist_dir", "build_dir"):
        v = getattr(ctx, attr, None) if ctx is not None else None
        if v:
            roots.append(v)
    cwd = os.getcwd()
    # Never walk the git checkout — only the p4a dist / build trees.
    if ".buildozer" in cwd.replace("\\", "/") or "/dists/" in cwd.replace("\\", "/"):
        roots.append(cwd)
    removed = []
    seen = set()
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        root = os.path.abspath(root)
        if root in seen or root.startswith(vendor):
            continue
        seen.add(root)
        for dirpath, dirnames, files in os.walk(root):
            ap = os.path.abspath(dirpath)
            if ap.startswith(vendor):
                dirnames[:] = []
                continue
            norm = ap.replace("\\", "/")
            # Junk trees the old hook created under src/main/java
            if norm.endswith("/src/main/java/src") or norm.endswith("/src/main/java/java"):
                try:
                    shutil.rmtree(ap)
                    removed.append(ap)
                    dirnames[:] = []
                except Exception as e:
                    print("p4a_hook: cleanup failed", ap, e)
                continue
            if not norm.endswith("/com/github/hbldh/bleak"):
                continue
            if not any(f.endswith(".java") for f in files):
                continue
            try:
                shutil.rmtree(ap)
                removed.append(ap)
                dirnames[:] = []
            except Exception as e:
                print("p4a_hook: cleanup failed", ap, e)
    print("p4a_hook: cleaned stray bleak java (%s):" % when, removed or "none")


def before_apk_build(ctx):
    _prepare_bleak_java(ctx, "before_apk_build")
    _patch_all(ctx, "before_apk_build")


def after_apk_build(ctx):
    _prepare_bleak_java(ctx, "after_apk_build")
    _patch_all(ctx, "after_apk_build")


def before_apk_assemble(ctx):
    _prepare_bleak_java(ctx, "before_apk_assemble")
    _patch_all(ctx, "before_apk_assemble")
