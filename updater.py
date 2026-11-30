"""Update checker for BOLT Commander.

Never touches save data. On Windows it replaces the .exe; on Linux it replaces
a portable AppImage or tarball binary. System packages (.deb / pacman) are not
overwritten — the releases page is opened instead so you can install the new
package with your package manager.
"""
import json, ntpath, os, posixpath, re, shutil, ssl, subprocess, sys, tarfile, tempfile, threading, urllib.request
from compat import is_android

_SSL_CTX = None


def cert_file():
    """CA bundle used for HTTPS. Prefer certifi (bundled in the APK / frozen exe)."""
    candidates = []
    try:
        import certifi
        candidates.append(certifi.where())
    except Exception:
        pass
    here = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.join(here, "cacert.pem"))
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(os.path.join(meipass, "certifi", "cacert.pem"))
        candidates.append(os.path.join(meipass, "cacert.pem"))
    env = os.environ.get("SSL_CERT_FILE") or os.environ.get("REQUESTS_CA_BUNDLE")
    if env:
        candidates.append(env)
    for pth in candidates:
        if pth and os.path.isfile(pth):
            return pth
    return None


def install_ssl():
    """Install a default HTTPS context that can verify certificates on Android."""
    global _SSL_CTX
    if _SSL_CTX is not None:
        return _SSL_CTX
    cafile = cert_file()
    try:
        ctx = ssl.create_default_context(cafile=cafile) if cafile else ssl.create_default_context()
    except Exception:
        ctx = ssl.create_default_context()
        cafile = None
    if cafile:
        os.environ.setdefault("SSL_CERT_FILE", cafile)
        os.environ.setdefault("REQUESTS_CA_BUNDLE", cafile)
    try:
        ssl._create_default_https_context = lambda: ctx
    except Exception:
        pass
    _SSL_CTX = ctx
    return ctx


def urlopen(req, timeout=8):
    return urllib.request.urlopen(req, timeout=timeout, context=install_ssl())


def short_error(err):
    """A short, user-facing reason for an update-check failure."""
    s = (err or "").strip()
    low = s.lower()
    if "certificate" in low or "ssl" in low or "certifi" in low:
        return "SSL/certificate error (the app could not verify GitHub)"
    if "timed out" in low or "timeout" in low:
        return "timed out reaching GitHub"
    if any(k in low for k in ("name or service not known", "temporary failure", "network is unreachable",
                              "no address associated", "nodename nor servname", "errno 7", "errno 8", "errno 101")):
        return "no network"
    if "gaierror" in low or "urlerror" in low or "offlin" in low:
        return "could not reach GitHub"
    s = s.replace("\n", " ").strip()
    return (s[:120] + "…") if len(s) > 120 else s


REPO = "Codelabtechfan/bolt-commander"
API = "https://api.github.com/repos/%s/releases/latest" % REPO
ASSET = "BoltCommander.exe"  # Windows default; pick_asset chooses per platform

PREFERRED_WINDOWS_ASSETS = ("BoltCommander.exe",)
LINUX_APPIMAGE_SUFFIXES = (".appimage",)
LINUX_TARBALL_SUFFIXES = (".tar.gz", ".tgz", ".tar.xz", ".tar.zst")


def parse_version(v):
    nums = re.findall(r"\d+", v or "")[:3]
    return tuple(int(n) for n in nums) + (0,) * (3 - len(nums))


def is_newer(remote, local):
    return parse_version(remote) > parse_version(local)


def normalize_platform(platform=None):
    if platform is None and is_android():
        return "android"
    p = (platform or sys.platform).lower()
    if p in ("win32", "windows", "nt"):
        return "windows"
    if p in ("android",):
        return "android"
    if p.startswith("linux"):
        return "linux"
    return p


def current_install_path():
    """The file the user actually launched (AppImage path if wrapped)."""
    appimage = os.environ.get("APPIMAGE")
    if appimage and os.path.isfile(appimage):
        return os.path.abspath(appimage)
    if getattr(sys, "frozen", False):
        return os.path.abspath(sys.executable)
    return None


def install_kind(path=None):
    """source, appimage, user, or system."""
    path = path or current_install_path()
    if not path:
        return "source"
    low = path.replace("\\", "/").lower()
    if low.endswith(".appimage") or os.environ.get("APPIMAGE"):
        return "appimage"
    for prefix in ("/usr/", "/opt/bolt-commander", "/opt/BoltCommander", "/bin/"):
        if path.startswith(prefix):
            return "system"
    return "user"


def preferred_linux_kind(path=None):
    return "appimage" if install_kind(path) == "appimage" else "tarball"


def _name(asset):
    return (asset or {}).get("name") or ""


def _is_linux_tarball(name):
    n = name.lower()
    if ".pkg.tar." in n or n.endswith(".deb"):
        return False
    if not any(n.endswith(s) for s in LINUX_TARBALL_SUFFIXES):
        return False
    return "linux" in n or "boltcommander" in n.replace("-", "").replace("_", "")


def pick_asset(assets, platform=None, kind=None):
    """Choose the download for this platform from a release's asset list.

    Windows prefers BoltCommander.exe.
    Linux prefers an AppImage when the user is already running one, otherwise
    the portable tarball. .deb / .pkg.tar.zst are never chosen for in-app
    self-update (those need a package manager).
    Android picks a .apk. Desktop platforms never return an APK.
    """
    assets = list(assets or [])
    plat = normalize_platform(platform)
    if plat == "windows":
        exes = [a for a in assets if _name(a).lower().endswith(".exe")]
        lower = {_name(a).lower(): a for a in exes}
        for name in PREFERRED_WINDOWS_ASSETS:
            if name.lower() in lower:
                return lower[name.lower()]
        return exes[0] if exes else None

    if plat == "linux":
        kind = kind or preferred_linux_kind()
        appimages = [a for a in assets if _name(a).lower().endswith(".appimage")]
        tarballs = [a for a in assets if _is_linux_tarball(_name(a))]

        def _prefer(cands, hints):
            if not cands:
                return None
            for h in hints:
                for a in cands:
                    if h in _name(a).lower():
                        return a
            return cands[0]

        if kind == "appimage":
            picked = _prefer(appimages, ("x86_64", "amd64"))
            return picked or _prefer(tarballs, ("linux", "x86_64"))
        picked = _prefer(tarballs, ("linux-x86_64.tar.gz", "linux", "x86_64"))
        return picked or _prefer(appimages, ("x86_64", "amd64"))

    if plat == "android":
        apks = [a for a in assets if _name(a).lower().endswith(".apk")]
        if not apks:
            return None
        # Prefer a release APK named BoltCommander*.apk over a -debug build.
        for a in apks:
            n = _name(a).lower()
            if n.startswith("boltcommander") and "debug" not in n:
                return a
        for a in apks:
            if "debug" not in _name(a).lower():
                return a
        return apks[0]

    return None


class Updater:
    def __init__(self, current):
        self.current = current
        self.status = "idle"  # idle, checking, uptodate, available, offline, downloading, ready, error
        self.latest = None
        self.asset = None
        self.url = None
        self.progress = 0.0
        self.error = ""
        self.dismissed = False
        self.bat = None

    def check(self):
        if self.status in ("checking", "downloading"):
            return
        self.status = "checking"; self.dismissed = False
        threading.Thread(target=self._check, daemon=True).start()

    def _check(self):
        try:
            req = urllib.request.Request(API, headers={"Accept": "application/vnd.github+json", "User-Agent": "BoltCommander"})
            with urlopen(req, timeout=8) as r:
                data = json.load(r)
            self.latest = data.get("tag_name", "")
            self.url = data.get("html_url")
            self.asset = pick_asset(data.get("assets"))
            self.status = "available" if is_newer(self.latest, self.current) and self.asset else "uptodate"
        except Exception as e:
            self.status, self.error = "offline", str(e)

    def can_self_update(self):
        if normalize_platform() == "android":
            return False  # can't swap the running APK; update_now opens the download
        return install_kind() in ("appimage", "user")

    def update_now(self):
        if not self.asset or self.status == "downloading":
            return
        if not self.can_self_update():
            import webbrowser
            target = None
            if self.asset:
                target = self.asset.get("browser_download_url")
            webbrowser.open(target or self.url or "https://github.com/%s/releases" % REPO); return
        self.status, self.progress = "downloading", 0.0
        threading.Thread(target=self._download, daemon=True).start()

    def _download(self):
        try:
            target = current_install_path()
            if not target:
                raise IOError("cannot locate the running app to replace")
            name = _name(self.asset)
            ver = re.sub(r"[^0-9.]", "", self.latest or "new") or "new"
            low = name.lower()
            if low.endswith(".appimage"):
                tmp = os.path.join(tempfile.gettempdir(), "BoltCommander_update_%s.AppImage" % ver)
            elif any(low.endswith(s) for s in LINUX_TARBALL_SUFFIXES):
                tmp = os.path.join(tempfile.gettempdir(), "BoltCommander_update_%s%s" % (ver, ".tar.gz" if low.endswith((".tar.gz", ".tgz")) else low[low.rfind(".tar"):]))
            else:
                ext = os.path.splitext(name)[1] or ".exe"
                tmp = os.path.join(tempfile.gettempdir(), "BoltCommander_update_%s%s" % (ver, ext))
            req = urllib.request.Request(self.asset["browser_download_url"], headers={"User-Agent": "BoltCommander"})
            with urlopen(req, timeout=30) as r, open(tmp, "wb") as f:
                total = int(r.headers.get("Content-Length") or self.asset.get("size") or 0)
                done = 0
                while True:
                    chunk = r.read(65536)
                    if not chunk:
                        break
                    f.write(chunk); done += len(chunk)
                    if total:
                        self.progress = done / total
            if total and os.path.getsize(tmp) != total:
                raise IOError("download incomplete")
            if any(low.endswith(s) for s in LINUX_TARBALL_SUFFIXES):
                tmp = extract_linux_binary(tmp)
            try:
                os.chmod(tmp, 0o755)
            except Exception:
                pass
            self.bat = write_swap_script(tmp, target, sorted({os.getpid(), os.getppid()}), self.latest)
            self.status = "ready"
        except Exception as e:
            self.status, self.error = "error", str(e)

    def restart_into_update(self):
        """Launch the helper (it waits for us to exit, swaps the file, relaunches). Caller must then quit."""
        if normalize_platform() == "windows":
            subprocess.Popen(["cmd", "/c", self.bat], creationflags=0x08000000 | 0x00000200, close_fds=True,
                             cwd=tempfile.gettempdir(), env=clean_env())
        else:
            subprocess.Popen(["bash", self.bat], start_new_session=True, close_fds=True,
                             cwd=tempfile.gettempdir(), env=clean_env())


def extract_linux_binary(archive_path):
    """Pull the BoltCommander / bolt-commander binary out of a portable tarball."""
    dest = os.path.join(tempfile.gettempdir(), "BoltCommander_update_bin")
    with tarfile.open(archive_path, "r:*") as tf:
        members = [m for m in tf.getmembers() if m.isfile() and posixpath.basename(m.name) in ("BoltCommander", "bolt-commander")]
        if not members:
            raise IOError("archive has no BoltCommander binary")
        # Prefer the real binary over a tiny symlink-resolved name
        members.sort(key=lambda m: m.size, reverse=True)
        member = members[0]
        if ".." in posixpath.normpath(member.name).split("/"):
            raise IOError("unsafe path in archive")
        src = tf.extractfile(member)
        if src is None:
            raise IOError("could not read binary from archive")
        with open(dest, "wb") as out:
            shutil.copyfileobj(src, out)
    os.chmod(dest, 0o755)
    return dest


def clean_env(env=None):
    """Environment without PyInstaller's onefile vars / old _MEI paths, so the relaunched app extracts afresh."""
    env = dict(os.environ if env is None else env)
    for k in list(env):
        ku = k.upper()
        if ku.startswith("_PYI") or ku.startswith("_MEI") or ku in ("_MEIPASS2", "TCL_LIBRARY", "TK_LIBRARY"):
            del env[k]
    sep = ";" if normalize_platform() == "windows" else ":"
    for k in list(env):
        if k.upper() == "PATH" and env[k]:
            env[k] = sep.join(p for p in env[k].split(sep) if "_MEI" not in p)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


LOG_NAME = "BoltCommanderUpdate.log"
OLD_LOG_NAME = "BoltCommanderUpdate.log"


def log_path(name=None):
    return os.path.join(tempfile.gettempdir(), name or LOG_NAME)


def write_swap_script(new_exe, target_exe, pids, version="?", platform=None):
    """Write a helper that waits for our processes, swaps the file, and relaunches."""
    if normalize_platform(platform) == "windows":
        return _write_swap_script_windows(new_exe, target_exe, pids, version)
    return _write_swap_script_linux(new_exe, target_exe, pids, version)


def _write_swap_script_windows(new_exe, target_exe, pids, version="?"):
    """Batch helper. Waits for ALL our processes (PyInstaller onefile runs a bootloader parent + python child),
    then swaps the exe with retries for up to ~60 s. Uses ping for delays because 'timeout' fails without a console.
    On failure it copies the new exe next to the old one as BoltCommander-new.exe. Logs to %TEMP%."""
    if isinstance(pids, int):
        pids = [pids]
    d = ntpath.dirname(target_exe)
    fallback = ntpath.join(d, "BoltCommander-new.exe")
    old = target_exe + ".old"
    lines = ['@echo off', 'setlocal EnableDelayedExpansion', 'set "LOG=%s"' % log_path(),
             'echo START %s>"%%LOG%%"' % version, 'set n=0', ':wait']
    for p in pids:
        lines.append('tasklist /FI "PID eq %d" /NH /FO CSV 2>nul | findstr /c:"\\"%d\\"" >nul && goto sleep' % (p, p))
    lines += ['echo all processes gone>>"%LOG%"', 'ping -n 3 127.0.0.1 >nul', 'goto swap', ':sleep', 'set /a n+=1', 'if !n! geq 90 goto swap', 'ping -n 2 127.0.0.1 >nul', 'goto wait',
              ':swap', 'echo processes gone after !n!s>>"%LOG%"', 'set m=0', 'if exist "%s" del /f /q "%s" >nul 2>&1' % (old, old),
              ':tryold', 'move /y "%s" "%s" >nul 2>&1' % (target_exe, old), 'if not errorlevel 1 goto trynew',
              'set /a m+=1', 'if !m! geq 60 goto fail', 'ping -n 2 127.0.0.1 >nul', 'goto tryold',
              ':trynew', 'move /y "%s" "%s" >nul 2>&1' % (new_exe, target_exe), 'if not errorlevel 1 goto ok',
              'move /y "%s" "%s" >nul 2>&1' % (old, target_exe), 'goto fail',
              ':ok', 'del /f /q "%s" >nul 2>&1' % old, 'echo OK %s>>"%%LOG%%"' % version, 'goto launch',
              ':fail', 'copy /y "%s" "%s" >nul 2>&1' % (new_exe, fallback), 'echo FAILED %s "%s">>"%%LOG%%"' % (version, fallback),
              ':launch', 'ping -n 3 127.0.0.1 >nul',
              'for /f "delims==" %%V in (\'set _PYI 2^>nul\') do set "%%V="',
              'for /f "delims==" %%V in (\'set _MEI 2^>nul\') do set "%%V="',
              'set "PYINSTALLER_RESET_ENVIRONMENT=1"', 'cd /d "%s"' % d, 'start "" "%s"' % target_exe, '(goto) 2>nul & del "%~f0"']
    bat = os.path.join(tempfile.gettempdir(), "boltcommander_update.bat")
    with open(bat, "w") as f:
        f.write("\r\n".join(lines) + "\r\n")
    return bat


def _write_swap_script_linux(new_exe, target_exe, pids, version="?"):
    """Shell helper. Waits for our PIDs, swaps the binary or AppImage, chmod +x, relaunches.
    On failure it copies the new file next to the old one as BoltCommander-new (or .AppImage)."""
    if isinstance(pids, int):
        pids = [pids]
    d = os.path.dirname(os.path.abspath(target_exe)) or "."
    if target_exe.lower().endswith(".appimage"):
        fallback = os.path.join(d, "BoltCommander-new.AppImage")
    else:
        fallback = os.path.join(d, "BoltCommander-new")
    old = target_exe + ".old"
    logp = log_path()
    pid_tests = " || ".join("kill -0 %d 2>/dev/null" % p for p in pids) or "false"
    def q(s):
        return "'" + str(s).replace("'", "'\"'\"'") + "'"
    lines = [
        "#!/bin/bash",
        "LOG=%s" % q(logp),
        "echo START %s > \"$LOG\"" % version,
        "n=0",
        "while %s; do" % pid_tests,
        "  n=$((n+1))",
        "  if [ \"$n\" -ge 90 ]; then break; fi",
        "  sleep 1",
        "done",
        "echo processes gone after ${n}s >> \"$LOG\"",
        "sleep 1",
        "rm -f %s" % q(old),
        "m=0",
        "swapped=",
        "while [ \"$m\" -lt 60 ]; do",
        "  if mv -f %s %s 2>/dev/null; then" % (q(target_exe), q(old)),
        "    if mv -f %s %s 2>/dev/null; then" % (q(new_exe), q(target_exe)),
        "      swapped=ok; break",
        "    fi",
        "    mv -f %s %s 2>/dev/null || true" % (q(old), q(target_exe)),
        "    break",
        "  fi",
        "  m=$((m+1))",
        "  sleep 1",
        "done",
        "if [ \"$swapped\" = ok ]; then",
        "  chmod +x %s 2>/dev/null || true" % q(target_exe),
        "  rm -f %s" % q(old),
        "  echo OK %s >> \"$LOG\"" % version,
        "else",
        "  cp -f %s %s 2>/dev/null || true" % (q(new_exe), q(fallback)),
        "  chmod +x %s 2>/dev/null || true" % q(fallback),
        "  echo FAILED %s \"%s\" >> \"$LOG\"" % (version, fallback),
        "fi",
        "sleep 1",
        "unset ${!_PYI@} ${!_MEI@} 2>/dev/null || true",
        "export PYINSTALLER_RESET_ENVIRONMENT=1",
        "cd %s" % q(d),
        "nohup %s >/dev/null 2>&1 &" % q(target_exe),
        "rm -f -- \"$0\"",
    ]
    sh = os.path.join(tempfile.gettempdir(), "boltcommander_update.sh")
    with open(sh, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(sh, 0o755)
    return sh


def read_last_result(current_version, path=None):
    """Called on startup. Returns a message for the user (or None) and removes the log.

    Also looks for an alternate update log so an update from
    v1.4.7 (which writes that name) is still reported after the rename.
    """
    candidates = [path] if path else [log_path(), log_path(OLD_LOG_NAME)]
    txt = None
    used = None
    for p in candidates:
        if not p:
            continue
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                txt = f.read()
            used = p
            break
        except Exception:
            continue
    if txt is None:
        return None
    try:
        os.remove(used)
    except Exception:
        pass
    path = used
    m = re.search(r"^(OK|FAILED) (\S+)(?: \"(.*)\")?", txt, re.M)
    if not m:
        return "The last update didn't finish. Please try Update now again."
    kind, ver, fb = m.groups()
    if kind == "FAILED":
        return "Update couldn't replace the app. The new version was saved as %s - run that file instead." % (fb or "BoltCommander-new")
    if parse_version(ver) != parse_version(current_version):
        return "Update to %s was installed but you're still on v%s. Close all copies of the app and reopen it." % (ver, current_version)
    return "Updated to v%s!" % current_version


def cleanup_old():
    if getattr(sys, "frozen", False):
        try:
            os.remove(sys.executable + ".old")
        except Exception:
            pass
        appimage = os.environ.get("APPIMAGE")
        if appimage:
            try:
                os.remove(appimage + ".old")
            except Exception:
                pass
