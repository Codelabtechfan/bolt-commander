#!/usr/bin/env python3
"""Fail the Android build if the packaged Python bundle is missing modules
needed to SCAN (import bleak / spherov2.scanner).

Unzips the APK, extracts libpybundle.so (a tarball) and assets/private.tar,
then checks that required pure-Python packages are present and that
importing them would not raise ModuleNotFoundError. Native Android
extensions (numpy, pygame, jnius) are only checked for presence — they
cannot be loaded on the CI host. Also dumps classes.dex and fails if
bleak's p4android Java helpers (PythonScanCallback,
PythonBluetoothGattCallback) are not in the APK.
"""
from __future__ import annotations

import glob, os, shutil, subprocess, sys, tarfile, tempfile, traceback, zipfile

# Pure-Python packages the SCAN path needs. typing_extensions is required
# by bleak 1.1.1 on CPython 3.11 (the p4a runtime). Buildozer does not
# install bleak's extras automatically, so it must be listed in requirements.
REQUIRED = (
    "typing_extensions",
    "bleak",
    "spherov2",
    "certifi",
    "transforms3d",
)

# Present in the bundle but ABI-specific; existence only.
NATIVE_OR_PROVIDED = (
    "numpy",
    "pygame",
    "jnius",
    "android",
    "pyjnius",
)



def _make_readable(path):
    """p4a tarballs often unpack dirs as 0o000, which blocks listdir on CI."""
    for root, dirs, files in os.walk(path, topdown=True):
        try:
            os.chmod(root, 0o755)
        except Exception:
            pass
        for name in files:
            try:
                os.chmod(os.path.join(root, name), 0o644)
            except Exception:
                pass


def _extract(apk, dest):
    z = zipfile.ZipFile(apk)
    pybundle = None
    for name in ("lib/x86_64/libpybundle.so", "lib/arm64-v8a/libpybundle.so"):
        if name in z.namelist():
            pybundle = name
            break
    if not pybundle:
        raise SystemExit("APK has no lib/*/libpybundle.so")
    bundle_path = os.path.join(dest, "libpybundle.so")
    with z.open(pybundle) as src, open(bundle_path, "wb") as out:
        out.write(src.read())
    with tarfile.open(bundle_path) as t:
        t.extractall(dest)
    _make_readable(dest)
    site = os.path.join(dest, "_python_bundle", "site-packages")
    stdlib = os.path.join(dest, "_python_bundle", "stdlib.zip")
    modules = os.path.join(dest, "_python_bundle", "modules")
    app = os.path.join(dest, "app")
    os.makedirs(app, exist_ok=True)
    if "assets/private.tar" in z.namelist():
        priv = os.path.join(dest, "private.tar")
        with z.open("assets/private.tar") as src, open(priv, "wb") as out:
            out.write(src.read())
        with tarfile.open(priv) as t:
            t.extractall(app)
        _make_readable(app)
    return site, stdlib, modules, app, pybundle


def _exists(roots, name):
    for root in roots:
        if not root or not os.path.exists(root):
            continue
        if root.endswith(".zip") and os.path.isfile(root):
            with zipfile.ZipFile(root) as z:
                prefix = name.replace(".", "/")
                if any(n == prefix + ".py" or n.startswith(prefix + "/") for n in z.namelist()):
                    return True
            continue
        cand = os.path.join(root, *name.split("."))
        if os.path.exists(cand) or os.path.exists(cand + ".py") or os.path.exists(cand + ".pyc"):
            return True
    return False


REQUIRED_DEX = (
    "com/github/hbldh/bleak/PythonScanCallback",
    "com/github/hbldh/bleak/PythonScanCallback$Interface",
    "com/github/hbldh/bleak/PythonBluetoothGattCallback",
    "com/github/hbldh/bleak/PythonBluetoothGattCallback$Interface",
)


def check_dex(apk):
    """Fail if bleak's Java callback classes are missing from classes.dex."""
    z = zipfile.ZipFile(apk)
    dex_names = sorted(n for n in z.namelist() if n.endswith(".dex"))
    if not dex_names:
        print("FAIL APK has no classes.dex")
        return False
    blob = b"".join(z.read(n) for n in dex_names)
    print("dex files:", ", ".join("%s (%d bytes)" % (n, z.getinfo(n).file_size) for n in dex_names))
    # Prefer dexdump / baksmali when the Android SDK is on the machine.
    dumped = _dexdump_classes(apk)
    if dumped:
        print("dexdump classes matching hbldh/bleak:")
        for line in dumped:
            print(" ", line)
    ok = True
    for cls in REQUIRED_DEX:
        found = cls.encode("ascii") in blob or cls.replace("/", ".").encode("ascii") in blob
        if dumped:
            dotted = cls.replace("/", ".")
            found = found or any(dotted in line or cls in line for line in dumped)
        print("dex %s: %s" % (cls.replace("/", "."), "OK" if found else "MISSING"))
        if not found:
            ok = False
    if not ok:
        print("FAIL bleak p4android Java helpers are not in classes.dex")
    else:
        print("OK classes.dex contains PythonScanCallback, PythonBluetoothGattCallback, and $Interface")
    return ok


def _dexdump_classes(apk):
    """Return lines from dexdump/apkanalyzer if a tool is available; else []."""
    lines = []
    dexdump = shutil.which("dexdump")
    if not dexdump:
        sdk = os.environ.get("ANDROID_SDK_ROOT") or os.environ.get("ANDROID_HOME") or ""
        candidates = []
        if sdk:
            candidates.extend(sorted(glob.glob(os.path.join(sdk, "build-tools", "*", "dexdump"))))
        home = os.path.expanduser("~/.buildozer/android/platform/android-sdk")
        candidates.extend(sorted(glob.glob(os.path.join(home, "build-tools", "*", "dexdump"))))
        if candidates:
            dexdump = candidates[-1]
    if dexdump:
        try:
            with tempfile.TemporaryDirectory(prefix="dexdump-") as tmp:
                z = zipfile.ZipFile(apk)
                for n in z.namelist():
                    if not n.endswith(".dex"):
                        continue
                    path = os.path.join(tmp, os.path.basename(n))
                    open(path, "wb").write(z.read(n))
                    out = subprocess.run(
                        [dexdump, "-n", path],
                        capture_output=True, text=True, timeout=60,
                    )
                    text = (out.stdout or "") + (out.stderr or "")
                    if not text.strip():
                        out = subprocess.run(
                            [dexdump, path],
                            capture_output=True, text=True, timeout=60,
                        )
                        text = (out.stdout or "") + (out.stderr or "")
                    for line in text.splitlines():
                        if "hbldh" in line or "PythonScanCallback" in line or "PythonBluetoothGattCallback" in line:
                            lines.append(line.strip())
            if lines:
                print("used dexdump:", dexdump)
        except Exception as e:
            print("dexdump failed:", e)
    return lines


def main(argv):
    if len(argv) < 2:
        print("usage: check_apk_imports.py BoltCommander-x.y.z.apk", file=sys.stderr)
        return 2
    apk = argv[1]
    if not os.path.isfile(apk):
        print("APK not found:", apk, file=sys.stderr)
        return 2
    dex_ok = check_dex(apk)
    with tempfile.TemporaryDirectory(prefix="apk-imports-") as tmp:
        site, stdlib, modules, app, which = _extract(apk, tmp)
        print("bundle:", which)
        print("site-packages:", sorted(os.listdir(site))[:80], "...")
        roots = [site, modules, app, stdlib]
        missing = [n for n in REQUIRED if not _exists(roots, n)]
        missing_native = [n for n in NATIVE_OR_PROVIDED if not _exists(roots, n)]
        if missing:
            print("MISSING required modules:", ", ".join(missing))
        if missing_native:
            print("MISSING native/provided modules (warning):", ", ".join(missing_native))
        # Import the pure-Python ones from the bundle on the host interpreter.
        sys.path[:0] = [p for p in (app, site, modules, stdlib) if p and os.path.exists(p)]
        failed = list(missing)
        for name in REQUIRED:
            if name in missing:
                continue
            try:
                __import__(name)
                print("import ok:", name)
            except ModuleNotFoundError as e:
                print("import FAILED:", name, e)
                failed.append(name)
            except Exception as e:
                # Native/ABI issues are acceptable; a missing module is not.
                print("import %s raised %s: %s (ignored if the package is present)" % (
                    name, type(e).__name__, e))
        # SCAN imports spherov2.scanner, which pulls bleak.
        try:
            import bleak  # noqa: F401
            print("import ok: bleak (full)")
        except ModuleNotFoundError as e:
            print("import bleak FAILED:", e)
            traceback.print_exc()
            failed.append("bleak")
        except Exception as e:
            print("import bleak raised %s: %s" % (type(e).__name__, e))
            # If the cause is a missing pure-Python dep, fail.
            msg = str(e)
            if "No module named" in msg or isinstance(e, ModuleNotFoundError):
                failed.append("bleak")

        if failed:
            print("FAIL APK Python bundle is missing:", ", ".join(sorted(set(failed))))
        else:
            print("OK APK bundle has typing_extensions, bleak, spherov2, certifi, transforms3d")
    if failed or not dex_ok:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
