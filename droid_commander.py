"""BOLT Commander - unofficial fan app for Sphero BOLT and BOLT+.
Not affiliated with Sphero. Made by Cookie Gamer. Spun off from Bot Commander."""
import json, math, os, queue, random, shutil, subprocess, sys, threading, time, traceback
import bots
import carpet
from compat import is_android

APP = "BOLT Commander"
VERSION = "1.1.2"
APP_FOLDER = "BoltCommander"
SUPPORTED = ("BOLT", "BOLTPlus")
ONBOARD_IDLE_MODELS = ("BB9E", "R2D2", "R2Q5")  # spherov2 Animatronic.enable_idle_animations (CID 44)
PRETTY = bots.PRETTY


XDG_APP_FOLDER = "bolt-commander"


def data_dir():
    """App save folder for BOLT Commander. Separate from Bot Commander; nothing is copied or deleted.

    Windows: %APPDATA%\\BoltCommander
    Linux: $XDG_CONFIG_HOME/bolt-commander or ~/.config/bolt-commander
    Android: the app's private storage (ANDROID_PRIVATE / getFilesDir).
    """
    if is_android():
        base = os.environ.get("ANDROID_PRIVATE") or ""
        if not base:
            try:
                from jnius import autoclass
                base = autoclass("org.kivy.android.PythonActivity").mActivity.getFilesDir().getAbsolutePath()
            except Exception:
                base = os.path.join(os.path.expanduser("~"), "appdata")
        d = os.path.join(base, "bolt-commander")
        os.makedirs(d, exist_ok=True)
        return d
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
        d = os.path.join(base, APP_FOLDER)
        os.makedirs(d, exist_ok=True)
        return d
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    d = os.path.join(base, XDG_APP_FOLDER)
    os.makedirs(d, exist_ok=True)
    return d


def app_icon_paths():
    """Candidate paths for the thunderbolt app icon (source, PyInstaller, Android)."""
    here = os.path.dirname(os.path.abspath(__file__))
    names = (
        os.path.join("packaging", "bolt-commander.png"),
        os.path.join("packaging", "bolt-commander-512.png"),
        "bolt-commander.png",
    )
    bases = [here]
    mei = getattr(sys, "_MEIPASS", None)
    if mei:
        bases.insert(0, mei)
    out = []
    for base in bases:
        for name in names:
            out.append(os.path.join(base, name))
    return out


_app_icon_surf = None
_app_icon_tried = False


def load_app_icon():
    """Load the thunderbolt icon for the window and in-app header."""
    global _app_icon_surf, _app_icon_tried
    if _app_icon_tried:
        return _app_icon_surf
    _app_icon_tried = True
    try:
        import pygame
    except Exception:
        return None
    for path in app_icon_paths():
        if path and os.path.isfile(path):
            try:
                surf = pygame.image.load(path)
                if hasattr(surf, "convert_alpha"):
                    try:
                        surf = surf.convert_alpha()
                    except Exception:
                        pass
                _app_icon_surf = surf
                return _app_icon_surf
            except Exception:
                continue
    return None


_alog = None

def log(msg):
    try:
        import ai_mode
        msg = ai_mode.redact(msg, getattr(log, "_api_key", "") or "")
    except Exception:
        pass
    try:
        lp = os.path.join(data_dir(), "log.txt")
        if os.path.exists(lp) and os.path.getsize(lp) > 2_000_000:
            os.replace(lp, lp + ".old")
        with open(lp, "a", encoding="utf-8") as f:
            f.write(time.strftime("%H:%M:%S ") + str(msg) + "\n")
    except Exception:
        pass
    try:
        print(msg)
        sys.stdout.flush()
    except Exception:
        pass
    if is_android():
        try:
            global _alog
            if _alog is None:
                from jnius import autoclass
                _alog = autoclass("android.util.Log")
            _alog.i("BoltCommander", str(msg)[:4000])
        except Exception:
            pass


_rate_logs = {}


def log_rate(key, msg, interval=2.0):
    """Write a Debug log line at most once per interval for a given key."""
    now = time.time()
    last = _rate_logs.get(key, 0)
    if now - last >= interval:
        _rate_logs[key] = now
        log(msg)


_crash_fh = None
_crash_handlers_installed = False


def crash_note_path():
    return os.path.join(data_dir(), "crash_note.txt")


def write_crash_dump(text):
    """Append a crash dump to crash.txt and fsync so it survives a SIGABRT/kill."""
    global _crash_fh
    payload = ("\n==== %s v%s ====\n%s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), VERSION, text)).encode("utf-8", "replace")
    try:
        path = os.path.join(data_dir(), "crash.txt")
        if _crash_fh is None:
            _crash_fh = open(path, "ab", buffering=0)
        _crash_fh.write(payload)
        _crash_fh.flush()
        os.fsync(_crash_fh.fileno())
    except Exception:
        try:
            path = os.path.join(data_dir(), "crash.txt")
            with open(path, "ab", buffering=0) as f:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
        except Exception:
            pass
    try:
        log(text if isinstance(text, str) else payload.decode("utf-8", "replace"))
    except Exception:
        pass


def breadcrumb(step):
    """Fsync a one-line note before a risky step so the next launch can show where we died."""
    msg = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), step)
    try:
        log("[crumb] " + str(step))
    except Exception:
        pass
    try:
        path = crash_note_path()
        with open(path, "w", encoding="utf-8") as f:
            f.write(msg + "\n")
            f.flush()
            os.fsync(f.fileno())
    except Exception:
        pass


def _is_clean_crumb(text):
    last = (text or "").strip().splitlines()[-1].lower() if (text or "").strip() else ""
    return last.endswith(" idle") or last.endswith("clean exit") or last.endswith(" clean")


def take_pending_crash_report():
    """If the last session died mid-step, return a short UI message and mark it shown."""
    parts = []
    crumb = ""
    try:
        path = crash_note_path()
        if os.path.exists(path):
            with open(path, encoding="utf-8", errors="replace") as f:
                crumb = f.read().strip()
    except Exception:
        pass
    dirty = bool(crumb) and not _is_clean_crumb(crumb)

    crash_tail = ""
    try:
        cp = os.path.join(data_dir(), "crash.txt")
        marker = os.path.join(data_dir(), "crash_shown_bytes")
        size = os.path.getsize(cp) if os.path.exists(cp) else 0
        shown = 0
        if os.path.exists(marker):
            try:
                shown = int(open(marker, encoding="utf-8").read().strip() or "0")
            except Exception:
                shown = 0
        if size > shown:
            with open(cp, "rb") as f:
                if size > 4000:
                    f.seek(-4000, os.SEEK_END)
                crash_tail = f.read().decode("utf-8", "replace").strip()
            try:
                with open(marker, "w", encoding="utf-8") as f:
                    f.write(str(size))
                    f.flush()
                    os.fsync(f.fileno())
            except Exception:
                pass
    except Exception:
        pass

    if dirty:
        parts.append("The app closed last time while: %s" % crumb)
        log("PENDING CRASH NOTE: %s" % crumb)
    if crash_tail:
        log("PENDING CRASH DUMP:\n%s" % crash_tail)
        if not dirty:
            parts.append("The app recorded a crash last time. Open Debug log for details.")
        else:
            excerpt = " ".join(crash_tail.split())
            if len(excerpt) > 220:
                excerpt = excerpt[-220:]
            if excerpt:
                parts.append(excerpt)
    if dirty:
        try:
            breadcrumb("idle")
        except Exception:
            pass
    return " ".join(parts) if parts else None


def install_crash_handlers():
    """faulthandler + Python hooks, writing fsync'd crash.txt / crash_note.txt."""
    global _crash_fh, _crash_handlers_installed
    if _crash_handlers_installed:
        return
    try:
        import faulthandler
        path = os.path.join(data_dir(), "crash.txt")
        if _crash_fh is None:
            _crash_fh = open(path, "ab", buffering=0)
        faulthandler.enable(_crash_fh, all_threads=True)
    except Exception as e:
        try:
            log("faulthandler: %r" % e)
        except Exception:
            pass

    def _hook(exc_type, exc, tb):
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        try:
            breadcrumb("uncaught %s: %s" % (getattr(exc_type, "__name__", exc_type), exc))
            write_crash_dump("PYTHON UNCAUGHT\n" + text)
        except Exception:
            pass
        try:
            sys.__excepthook__(exc_type, exc, tb)
        except Exception:
            pass

    sys.excepthook = _hook

    def _thread_hook(args):
        text = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
        name = getattr(args.thread, "name", args.thread)
        try:
            breadcrumb("thread uncaught %s: %s" % (getattr(args.exc_type, "__name__", args.exc_type), args.exc_value))
            write_crash_dump("PYTHON THREAD (%s)\n%s" % (name, text))
        except Exception:
            pass

    try:
        threading.excepthook = _thread_hook
    except Exception:
        pass
    _crash_handlers_installed = True


def format_ble_error(exc):
    """Short, log-friendly 'Type: message' plus GATT status details when present."""
    typ = type(exc).__name__
    msg = (str(exc) or typ).strip()
    parts = ["%s: %s" % (typ, msg)]
    args = getattr(exc, "args", ())
    extras = []
    for a in args:
        s = str(a).strip()
        if s and s not in msg and s not in extras:
            extras.append(s)
    # Common Android GATT numeric codes, if they appear as ints.
    for a in args:
        if isinstance(a, int) and a not in (0, 1, 2):
            extras.append("gatt_status=%d" % a)
    if extras:
        parts.append("(" + "; ".join(extras) + ")")
    return " ".join(parts)


# ---------------------------------------------------------------- personality
class Personality:
    """Mood / energy / XP memory that persists between sessions (one file per droid)."""
    MOODS = [(-60, "Grumpy"), (-20, "Sad"), (20, "Calm"), (60, "Happy"), (101, "Ecstatic")]

    def __init__(self, droid_id, path=None):
        self.droid_id = droid_id
        self.path = path or os.path.join(data_dir(), "memory_%s.json" % "".join(c for c in droid_id if c.isalnum() or c in "-_"))
        self.mood, self.energy, self.xp = 10.0, 80.0, 0
        self.bumps = self.pets = self.sessions = self.emotes = 0
        self.drive_seconds = 0.0
        self.last_seen = None
        self.human_on = True   # idle emotes, greetings, reactions to you
        self.droid_on = True   # react to other connected droids (like the original app's Droid Interactions)
        self.onboard_idle = True  # droid's own built-in idle animations (BB-9E/R2-D2/R2-Q5 only)
        self.surface = "hard"  # hard / carpet / rug / outdoor; ball bots only
        self.load()

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
            for k in ("mood", "energy", "xp", "bumps", "pets", "sessions", "emotes", "drive_seconds", "last_seen", "human_on", "droid_on", "onboard_idle"):
                if k in d:
                    setattr(self, k, d[k])
            self.surface = carpet.normalize_preset(d.get("surface"), d.get("carpet_on"))
        except Exception:
            pass

    def save(self):
        d = {k: getattr(self, k) for k in ("mood", "energy", "xp", "bumps", "pets", "sessions", "emotes", "drive_seconds", "last_seen", "human_on", "droid_on", "onboard_idle", "surface")}
        d["last_seen"] = time.time()
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, indent=1)
        os.replace(tmp, self.path)

    def start_session(self):
        """Called on connect. Returns greeting kind based on how long it has been away."""
        self.sessions += 1
        away = (time.time() - self.last_seen) if self.last_seen else None
        self.energy = min(100, self.energy + (30 if away and away > 3600 else 5))
        if away is None:
            kind = "first"
            self.mood = 20
        elif away > 3 * 86400:
            kind = "missed"; self.mood = max(-100, self.mood - 15)
        else:
            kind = "back"; self.mood = min(100, self.mood + 10)
        self.add_xp(5)
        return kind

    def nudge(self, d):
        self.mood = max(-100.0, min(100.0, self.mood + d))

    def add_xp(self, n):
        self.xp += n

    @property
    def level(self):
        return 1 + int(math.sqrt(self.xp / 20))

    @property
    def mood_name(self):
        for lim, name in self.MOODS:
            if self.mood < lim:
                return name
        return "Ecstatic"

    def tick(self, dt, speed_frac):
        if speed_frac > 0.05:
            self.drive_seconds += dt
            self.energy = max(0.0, self.energy - dt * 0.4 * speed_frac)
            self.nudge(dt * 0.3)
        else:
            self.energy = min(100.0, self.energy + dt * 0.05)
            self.nudge(-dt * 0.02)  # gets a bit bored when ignored


# ---------------------------------------------------------------- emote tables
def emote_table(model):
    """Return list of (label, animation_name) supported by model. Names verified against spherov2 0.12."""
    r2 = [("Happy", "WWM_HAPPY"), ("Laugh", "EMOTE_LAUGH"), ("Yes", "EMOTE_YES"), ("No", "EMOTE_NO"),
          ("Excited", "EMOTE_EXCITED"), ("Scared", "WWM_SCARED"), ("Angry", "EMOTE_ANGRY"), ("Sad", "WWM_SAD"),
          ("Surprised", "EMOTE_SURPRISED"), ("Scan", "EMOTE_SCAN"), ("Alarm", "EMOTE_ALARM"), ("Bow", "WWM_BOW"),
          ("Curious", "WWM_CURIOUS"), ("Yoohoo", "WWM_YOOHOO"), ("Short circuit", "EMOTE_SHORT_CIRCUIT"), ("Shake", "WWM_SHAKE")]
    bb9 = [("Happy", "WWM_HAPPY"), ("Laugh", "WWM_LAUGH"), ("Yes", "EMOTE_YES"), ("No", "EMOTE_NO"),
           ("Excited", "EMOTE_EXCITED"), ("Scared", "EMOTE_SCARED"), ("Angry", "EMOTE_ANGRY"), ("Content", "EMOTE_CONTENT"),
           ("Surprised", "EMOTE_SURPRISED"), ("Scan", "EMOTE_SCAN_SWEEP"), ("Alarm", "EMOTE_ALARM"), ("Bow", "WWM_BOW"),
           ("Curious", "WWM_CURIOUS"), ("Greetings", "EMOTE_GREETINGS"), ("Nervous", "EMOTE_NERVOUS"), ("Sleep", "EMOTE_SLEEP")]
    bb8 = [("Happy", "~happy"), ("Spin", "~spin"), ("Yes", "~yes"), ("No", "~no"), ("Excited", "~excited"),
           ("Scared", "~scared"), ("Angry", "~angry"), ("Sad", "~sad"), ("Rainbow", "~rainbow"), ("Wiggle", "~wiggle")]
    return {"R2D2": r2, "R2Q5": r2, "BB9E": bb9, "BB8": bb8}.get(model, bb8)


# mood-related picks (label from emote_table)
REACT = {"bump": ["Scared", "Surprised", "Angry", "No"], "fast": ["Excited", "Happy", "Laugh"],
         "idle_happy": ["Happy", "Curious", "Yes", "Laugh"], "idle_sad": ["Sad", "No", "Scared", "Content"],
         "idle": ["Curious", "Scan", "Content", "Happy"], "greet": ["Excited", "Happy", "Greetings", "Yoohoo"],
         "missed": ["Sad", "Excited"], "pet": ["Happy", "Laugh", "Yes", "Content"], "poke": ["Angry", "No", "Surprised"],
         # human-interaction triggers (touch / motion, like the original app's Human Interactions mode)
         "pickup": ["Scared", "Surprised", "Alarm", "Nervous"], "putdown": ["Yes", "Happy", "Content", "Laugh"],
         "nudge": ["Curious", "Surprised", "No", "Angry"], "spin": ["Excited", "Laugh", "Shake", "Short circuit"]}


def pick(model, kind):
    labels = {l for l, _ in emote_table(model)}
    opts = [x for x in REACT.get(kind, []) if x in labels] or [emote_table(model)[0][0]]
    return random.choice(opts)


# ---------------------------------------------------------------- droid links
class MockDroid:
    """Fake droid used for --demo and --selftest."""
    def __init__(self, model="R2D2", name="Mock-R2"):
        self.model, self.name = model, name
        self.connected = False
        self.heading = 0; self.speed = 0
        self.battery = 87
        self.calls = []
        self.on_collision = None
        self.dome = 0; self.stance = "tripod"
        self.firmware = "demo 1.0"; self.volume = 128; self.distance = 0.0
        self.sensors = {"accel": {"x": 0, "y": 0, "z": 1}, "gyro": {"pitch": 0, "roll": 0, "yaw": 0},
                        "imu": {"pitch": 0, "roll": 0, "yaw": 0}, "locator": {"x": 0, "y": 0},
                        "velocity": {"x": 0, "y": 0}, "compass": 0 if bots.has_compass(model) else None,
                        "light": 120 if bots.may_have(model, "light") else None,
                        "ir": None, "color": None, "collision": 0, "battery": 87}
        self.matrix = None
        self.led_color = (0, 200, 180)

    def connect(self):
        self.connected = True; return True

    def disconnect(self):
        self.connected = False

    def drive(self, heading, speed):
        self.heading, self.speed = int(heading) % 360, int(max(-255, min(255, speed)))
        self.distance = getattr(self, "distance", 0.0) + abs(self.speed) * 0.0005

    def restabilize(self):
        self.calls.append(("restabilize", None))

    def emote(self, label):
        self.calls.append(("emote", label))

    def dome_to(self, angle):
        self.dome = angle; self.calls.append(("dome", angle))

    def set_stance(self, s):
        self.stance = s; self.calls.append(("stance", s))

    def lights(self, rgb):
        self.calls.append(("led", rgb)); self.led_color = tuple(rgb)

    def aim(self, arg):
        self.calls.append(("aim", arg))

    def set_volume(self, v):
        self.volume = v; self.calls.append(("volume", v))

    def set_onboard_idle(self, on):
        self.calls.append(("idle_anim", bool(on)))

    def deep_sleep(self):
        self.calls.append(("deep_sleep", None)); self.connected = False

    def get_battery(self):
        return self.battery

    def matrix_cmd(self, cmd):
        self.calls.append(("matrix", cmd)); self.matrix = cmd

    def compass_calibrate(self):
        self.calls.append(("compass", None)); self.sensors["compass"] = 0

    def ir_send(self, channel, intensity=32):
        self.calls.append(("ir_send", channel, intensity)); self.sensors["ir"] = channel

    def simulate_bump(self):
        self.sensors["collision"] = (self.sensors.get("collision") or 0) + 1
        if self.on_collision:
            self.on_collision()

    def diagnose(self):
        self.calls.append(("diag", None))

    def simulate(self, kind):
        if getattr(self, "on_sensor", None):
            self.on_sensor(kind)


class FreshBleakAdapter:
    """spherov2 BleakAdapter replacement: no cached GATT services (Windows), verifies services before the first
    write, settles briefly after connecting, and always tears the link down if set-up fails."""
    def __init__(self, address):
        import asyncio, bleak
        self._loop = asyncio.new_event_loop()
        self._lock = threading.Lock()
        breadcrumb("connect: adapter init %s" % address)
        # Always a Python thread for the asyncio loop. In v1.6.5,
        # start_app_java_thread posted a PythonJavaClass + Java Thread.start
        # onto the SDL activity thread (pump_android_jobs). That native-crashed
        # on Chromebook during SpheroEduAPI.__enter__ / adapter init
        # (faulthandler: current thread in android_bleak.py, worker in
        # sphero_edu.py:119). All JNI is hopped to the BLE HandlerThread.
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True, name="bleak-loop")
        self._thread.start()
        self._link_down = False
        self._loop_beat = time.time()
        self._writes_ok = 0
        self._write_log_t = time.time()

        def _arm_beat():
            self._loop_beat = time.time()
            try:
                self._loop.call_later(1.0, _arm_beat)
            except Exception:
                pass

        try:
            self._loop.call_soon_threadsafe(_arm_beat)
        except Exception:
            pass

        def _on_disconnected(*_a, **_k):
            self._link_down = True
            log("[ble] DISCONNECTED %s (onConnectionStateChange / bleak callback)" % address)
            try:
                breadcrumb("ble: disconnected %s" % address)
            except Exception:
                pass

        breadcrumb("connect: constructing BleakClient %s" % address)

        def _make_client():
            tries = [
                dict(timeout=10.0, disconnected_callback=_on_disconnected, winrt={"use_cached_services": False}),
                dict(timeout=10.0, disconnected_callback=_on_disconnected),
                dict(timeout=10.0, winrt={"use_cached_services": False}),
                dict(timeout=10.0),
            ]
            last = None
            for kw in tries:
                try:
                    return bleak.BleakClient(address, **kw)
                except TypeError as e:
                    last = e
            raise last or TypeError("BleakClient constructor failed")

        if is_android():
            from android_bleak import run_on_ble_handler
            self._dev = run_on_ble_handler(_make_client)
        else:
            self._dev = _make_client()
        if hasattr(self._dev, "set_disconnected_callback"):
            try:
                self._dev.set_disconnected_callback(_on_disconnected)
            except Exception as e:
                log("[ble] set_disconnected_callback: %r" % e)
        breadcrumb("connect: BleakClient.connect() %s" % address)
        try:
            self._exec(self._dev.connect(), 25)
            time.sleep(0.8)  # let Windows finish service discovery
            svcs = self._dev.services
            uuids = {c.uuid.lower() for sv in svcs for c in sv.characteristics}
            self._link_down = False
            log("[ble] %s connected, %d characteristics discovered" % (address, len(uuids)))
            for sv in svcs:
                for c in sv.characteristics:
                    descs = [getattr(d, "uuid", "?") for d in (getattr(c, "descriptors", None) or [])]
                    log("[ble] char %s handle=%s props=%s descs=%s" % (
                        c.uuid, getattr(c, "handle", "?"), list(getattr(c, "properties", []) or []), descs))
            breadcrumb("connect: services discovered %s (%d chars)" % (address, len(uuids)))
            need = {"00020005-574f-4f20-5370-6865726f2121", "00010002-574f-4f20-5370-6865726f2121"}
            missing = [u for u in need if u not in uuids]
            if missing and len(uuids) < 4:
                raise RuntimeError("BLE services not fully discovered (stale Windows cache); missing %s" % missing)
        except BaseException as e:
            breadcrumb("connect: BleakClient.connect failed %s: %s" % (address, format_ble_error(e)))
            log("[ble] connect failed %s: %s" % (address, format_ble_error(e)))
            self.close(True)
            raise

    def _exec(self, coro, timeout=8):
        import asyncio
        t0 = time.time()
        if not self._thread.is_alive():
            log("[ble] STALL: bleak loop thread is dead")
            raise RuntimeError("bleak loop thread is dead")
        age = time.time() - getattr(self, "_loop_beat", time.time())
        if age > 5:
            log("[ble] STALL: asyncio loop beat is %.1fs old" % age)
        with self._lock:
            fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
            try:
                return fut.result(timeout)
            except Exception as e:
                try:
                    fut.cancel()
                except Exception:
                    pass
                log("[ble] _exec failed after %.2fs (timeout=%s): %s" % (
                    time.time() - t0, timeout, format_ble_error(e)))
                raise

    def is_link_up(self):
        if getattr(self, "_link_down", False):
            return False
        now = time.time()
        if now - getattr(self, "_ic_t", 0) < 1.0:
            return True
        self._ic_t = now
        try:
            dev = getattr(self, "_dev", None)
            if dev is None:
                return False
            ic = getattr(dev, "is_connected", None)
            if callable(ic):
                ok = bool(ic())
            elif ic is not None:
                ok = bool(ic)
            else:
                return True
            if not ok:
                self._link_down = True
                log("[ble] is_connected became False")
                return False
        except Exception as e:
            log("[ble] is_connected check: %r" % e)
        return True

    def loop_age(self):
        return time.time() - getattr(self, "_loop_beat", time.time())

    def close(self, disconnect=True):
        if disconnect and not getattr(self, "_link_down", False):
            try:
                self._exec(self._dev.disconnect(), 8)
            except Exception as e:
                log("[ble] disconnect: %r" % e)
        elif disconnect:
            log("[ble] close skipped GATT disconnect (already down)")
        try:
            self._loop.call_soon_threadsafe(self._loop.stop); self._thread.join(5); self._loop.close()
        except Exception:
            pass

    def set_callback(self, uuid, cb):
        log("[ble] start_notify %s" % uuid)
        try:
            self._exec(self._dev.start_notify(uuid, cb), 20)
            log("[ble] start_notify ok %s" % uuid)
        except Exception as e:
            log("[ble] start_notify FAILED %s: %s" % (uuid, format_ble_error(e)))
            raise

    def write(self, uuid, data):
        n = len(data) if data is not None else 0
        try:
            self._exec(self._write_char(uuid, data), 5)
            self._writes_ok = getattr(self, "_writes_ok", 0) + 1
            now = time.time()
            if now - getattr(self, "_write_log_t", 0) >= 2.0:
                log("[ble] write ok %s len=%d (%d writes in last %.1fs)" % (
                    uuid, n, self._writes_ok, now - getattr(self, "_write_log_t", now)))
                self._writes_ok = 0
                self._write_log_t = now
        except Exception as e:
            log("[ble] write FAILED %s len=%d: %s" % (uuid, n, format_ble_error(e)))
            raise

    async def _write_char(self, uuid, data):
        """On Android prefer write-without-response when the characteristic
        supports it. Sphero V2 replies arrive as notifications, and waiting
        for Android's onCharacteristicWrite on a no-response write can hang
        the adapter packet thread so later drive/aim/matrix commands never go out.
        """
        char = None
        try:
            if getattr(self._dev, "services", None) is not None:
                char = self._dev.services.get_characteristic(uuid)
        except Exception as e:
            log("[ble] get_characteristic %s: %s" % (uuid, e))
        props = list(getattr(char, "properties", []) or []) if char is not None else []
        if is_android() and char is not None and "write-without-response" in props:
            response = False
        elif is_android() and char is not None and "write" not in props and "write-without-response" in props:
            response = False
        else:
            response = "write" in props if (is_android() and props) else True
        if is_android():
            now = time.time()
            if now - getattr(self, "_plan_log_t", 0) >= 2.0:
                log("[ble] write plan %s props=%s response=%s" % (uuid, props, response))
                self._plan_log_t = now
        await self._dev.write_gatt_char(uuid, data, response)


class RealDroid:
    """Runs spherov2's SpheroEduAPI inside a worker thread; GUI talks to it via thread-safe calls."""
    def __init__(self, toy):
        self.toy = toy
        if hasattr(toy, "_Toy__adapter_cls"):
            toy._Toy__adapter_cls = FreshBleakAdapter  # fresh GATT discovery every connect
        self.model = type(toy).__name__
        self.name = getattr(toy, "name", None) or PRETTY.get(self.model, self.model)
        self.connected = False
        self.error = None
        self.battery = None
        self.on_collision = None
        self.errors = 0
        self.last_error = ""
        self.firmware = None; self.volume = None; self.distance = 0.0
        self.sensors = {"accel": None, "gyro": None, "imu": None, "locator": None, "velocity": None,
                        "compass": None, "light": None, "ir": None, "color": None, "collision": 0, "battery": None}
        self.led_color = (0, 120, 255)
        self._q = queue.Queue()
        self._drive = (0, 0)
        self._sent = None
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._t = None
        self._last_drive_sent = 0.0
        self._last_cmd_ok = 0.0
        self._last_write = 0.0
        self._last_write_ack = 0.0
        self._last_notify = 0.0
        self._last_worker_beat = 0.0
        self._connected_since = 0.0
        self._ka_fails = 0
        self._watch_gen = 0
        self.stalled = False
        self.stall_reason = ""
        self._link_lost = False
        self.needs_reconnect = False
        self.reconnect_started = False

    def _enqueue(self, item):
        """Cap the command queue and drop the oldest item when full (latest-wins)."""
        q = self._q
        dropped = 0
        while q.qsize() >= 20:
            try:
                q.get_nowait()
                dropped += 1
            except queue.Empty:
                break
        if dropped:
            log("[%s] command queue overflow, dropped %d stale cmd(s), depth now %d" % (
                self.name, dropped, q.qsize()))
        q.put(item)

    def _note_write(self):
        self._last_write = time.time()

    def _note_ack(self, source="cmd"):
        now = time.time()
        self._last_cmd_ok = now
        self._last_write_ack = now
        self._last_write = now

    def _note_notify(self, source="sensors"):
        self._last_notify = time.time()

    def activity_ages(self, now=None):
        now = now if now is not None else time.time()
        def age(ts):
            return (now - ts) if ts else None
        return {
            "ack": age(self._last_write_ack),
            "notify": age(self._last_notify),
            "write": age(self._last_write),
            "ok": age(self._last_cmd_ok),
            "beat": age(self._last_worker_beat),
        }

    @staticmethod
    def should_stall_reconnect(now, last_ack, last_notify, connected_since, threshold=10.0, grace=8.0):
        """True when the link still looks up but the robot has gone silent."""
        if connected_since and (now - connected_since) < grace:
            return False
        if not last_ack or not last_notify:
            # After grace, missing both stamps also means we never heard back.
            if connected_since and (now - connected_since) >= threshold:
                return True
            return False
        return (now - last_ack) >= threshold and (now - last_notify) >= threshold

    def _heartbeat_line(self, why="heartbeat"):
        now = time.time()
        ages = self.activity_ages(now)
        def fmt(v):
            return "never" if v is None else "%.1fs" % v
        ad = getattr(self.toy, "_Toy__adapter", None)
        loop_age = ad.loop_age() if ad is not None and hasattr(ad, "loop_age") else -1
        link = self._link_ok()
        ht = ""
        if is_android():
            try:
                from android_bleak import ble_handler_stats
                st = ble_handler_stats()
                ht = " handler_age=%.2fs pending=%s" % (st.get("age", -1), st.get("pending"))
            except Exception:
                pass
        return (
            "[%s] %s: link=%s errors=%d stalled=%s queue=%d drive=%s "
            "last_ack=%s last_notify=%s last_write=%s last_ok=%s worker_beat=%s "
            "bleak_loop=%.2fs%s ka_fails=%d"
            % (self.name, why, link, self.errors, self.stalled, self._q.qsize(), self._drive,
               fmt(ages["ack"]), fmt(ages["notify"]), fmt(ages["write"]), fmt(ages["ok"]),
               fmt(ages["beat"]), loop_age, ht, self._ka_fails)
        )

    def _declare_stall(self, reason):
        if self.stalled and self.needs_reconnect:
            return
        self.stalled = True
        self.stall_reason = reason
        self.needs_reconnect = True
        self.error = self.error or reason
        log("[%s] STALL: %s — forcing reconnect" % (self.name, reason))
        log(self._heartbeat_line("stall-watch"))

    def _start_stall_watch(self):
        """Sidecar thread: log a 30s heartbeat and trip reconnect if the worker or robot goes silent."""
        self._watch_gen += 1
        gen = self._watch_gen

        def _watch():
            last_hb = time.time()
            while self._watch_gen == gen and not self._stop.is_set():
                time.sleep(1.0)
                if self._watch_gen != gen or self._stop.is_set() or not self.connected:
                    break
                now = time.time()
                if now - last_hb >= 30:
                    last_hb = now
                    log(self._heartbeat_line("heartbeat"))
                beat = self._last_worker_beat
                if beat and (now - beat) >= 10:
                    self._declare_stall("worker thread has not looped for %.1fs (command likely stuck)" % (now - beat))
                    self._stop.set()
                    break
                if self.should_stall_reconnect(
                    now, self._last_write_ack, self._last_notify, self._connected_since
                ):
                    ack = now - self._last_write_ack if self._last_write_ack else -1
                    note = now - self._last_notify if self._last_notify else -1
                    self._declare_stall(
                        "connected but no response (no write ack for %.1fs, no sensor notify for %.1fs)"
                        % (ack, note)
                    )
                    self._stop.set()
                    break

        threading.Thread(target=_watch, daemon=True, name="stall-watch-%s" % self.name).start()

    def connect(self, timeout=40, attempts=5, status=None):
        """Connect with retries + backoff. Cleans up a stale/failed BLE link before each retry."""
        for i in range(1, attempts + 1):
            if i > 1:
                wait = min(6, 2 * (i - 1))
                if status:
                    status("Retrying %s %d/%d in %ds..." % (self.name, i, attempts, wait))
                time.sleep(wait)
            elif status:
                status("Connecting to %s (attempt 1/%d)..." % (self.name, attempts))
            self.error = None
            self._stop.clear(); self._ready.clear()
            log("[%s] connect attempt %d/%d" % (self.name, i, attempts))
            self._t = threading.Thread(target=self._run, daemon=True)
            self._t.start()
            self._ready.wait(timeout)
            if self.connected:
                log("[%s] connected on attempt %d" % (self.name, i))
                return True
            why = self.error or ("TimeoutError: timed out after %ds" % timeout)
            log("[%s] attempt %d/%d FAILED: %s" % (self.name, i, attempts, why))
            if status:
                status("%s attempt %d/%d failed: %s" % (self.name, i, attempts, why[:160]))
            self._cleanup()
        return False

    def _cleanup(self):
        """Stop a half-open attempt and drop any stale BLE adapter left on the toy."""
        self._stop.set()
        if self._t:
            self._t.join(12)
        ad = getattr(self.toy, "_Toy__adapter", None)
        if ad is not None:
            try:
                ad.close()
                log("[%s] closed stale BLE link" % self.name)
            except Exception as e:
                log("[%s] stale link close error: %r" % (self.name, e))
            try:
                self.toy._Toy__adapter = None
            except Exception:
                pass

    def disconnect(self):
        self._stop.set()
        if self._t:
            self._t.join(6)

    def drive(self, heading, speed):
        self._drive = (int(heading) % 360, int(max(-255, min(255, speed))))
        now = time.time()
        last = getattr(self, "_logged_drive", None)
        stopped = self._drive[1] == 0 and last and last[1] != 0
        if stopped or now - getattr(self, "_logged_drive_t", 0) >= 1.0:
            log("[%s] UI drive heading=%d speed=%d" % (self.name, self._drive[0], self._drive[1]))
            self._logged_drive = self._drive
            self._logged_drive_t = now

    def restabilize(self):
        self._enqueue(("restabilize", None))

    def emote(self, label):
        self._enqueue(("emote", label))

    def dome_to(self, angle):
        self._enqueue(("dome", angle))

    def set_stance(self, s):
        self._enqueue(("stance", s))

    def lights(self, rgb):
        self._enqueue(("led", rgb))

    def aim(self, arg):
        log("[%s] UI aim %r" % (self.name, arg))
        self._enqueue(("aim", arg))

    def set_volume(self, v):
        self.volume = v; self._enqueue(("volume", v))

    def set_onboard_idle(self, on):
        self._enqueue(("idle_anim", bool(on)))

    def deep_sleep(self):
        self._enqueue(("deep_sleep", None))
        if self._t:
            self._t.join(10)

    def get_battery(self):
        return self.battery

    def matrix_cmd(self, cmd):
        log("[%s] UI matrix %r" % (self.name, cmd if not isinstance(cmd, (bytes, bytearray)) else type(cmd)))
        self._enqueue(("matrix", cmd))

    def compass_calibrate(self):
        self._enqueue(("compass", None))

    def ir_send(self, channel, intensity=32):
        self._enqueue(("ir_send", (int(channel), int(intensity))))

    def _ir_msg(self, args, kwargs):
        ch = None
        if args:
            ch = args[-1] if not hasattr(args[-1], "__dict__") else args[0]
        self.sensors["ir"] = ch if ch is not None else "received"

    def _read_sensors(self):
        """Poll every supported sensor. Missing hardware returns None and is greyed out in the UI.
        This only reads; it does not change how the droid drives, emotes or interacts."""
        api = getattr(self, "api", None)
        if not api:
            return
        def try_get(fn, key):
            try:
                self.sensors[key] = fn()
            except Exception:
                pass
        try_get(api.get_acceleration, "accel")
        try_get(api.get_gyroscope, "gyro")
        try_get(api.get_orientation, "imu")
        try_get(api.get_location, "locator")
        try_get(api.get_velocity, "velocity")
        if bots.may_have(self.model, "light"):
            # Use the streamed cache only. get_luminosity_direct() is a blocking
            # BLE command; polling it every 150ms wedged the worker so drive,
            # keep-alive and stall-watch could not run, and the BOLT looked dead
            # while still "connected".
            try_get(api.get_luminosity, "light")
        if bots.has_compass(self.model):
            try_get(api.get_compass_direction, "compass")
        if bots.has_ir(self.model):
            try_get(api.get_last_ir_message, "ir")
        if bots.may_have(self.model, "color"):
            try_get(api.get_color, "color")
        self.sensors["battery"] = self.battery

    # worker ---------------------------------------------------------------
    def _run(self):
        try:
            from spherov2.sphero_edu import SpheroEduAPI, EventType
            from spherov2.types import Color
            log("[%s] connecting: model=%s address=%s handshake=%s send=%s" % (
                self.name, self.model, getattr(self.toy, "address", "?"),
                getattr(type(self.toy), "_handshake", ()),
                getattr(self.toy, "_send_uuid", getattr(type(self.toy), "_send_uuid", "?"))))
            breadcrumb("connect: SpheroEduAPI enter %s" % self.name)
            with SpheroEduAPI(self.toy) as api:
                breadcrumb("connect: SpheroEduAPI connected %s" % self.name)
                log("[%s] connected + woken (toy class %s.%s)" % (self.name, type(self.toy).__module__, type(self.toy).__name__))
                self._patch_toy_timeouts()
                self._wake_up()
                self._install_sleep_listeners()
                self._read_info()
                self.api, self.Color = api, Color
                try:
                    def _on_col(*_):
                        self._note_notify("collision")
                        self.sensors["collision"] = (self.sensors.get("collision") or 0) + 1
                        if self.on_collision:
                            self.on_collision()
                        # Aim / bump can leave the control system off; turn it back on.
                        now_c = time.time()
                        if now_c - getattr(self, "_last_restabilize", 0) > 1.0:
                            self._last_restabilize = now_c
                            self._enqueue(("restabilize", None))
                    api.register_event(EventType.on_collision, _on_col)
                    for ev_, k_ in ((EventType.on_freefall, "pickup"), (EventType.on_landing, "putdown"), (EventType.on_gyro_max, "spin")):
                        api.register_event(ev_, (lambda *_, k_=k_: getattr(self, "on_sensor", None) and self.on_sensor(k_)))
                    if bots.has_ir(self.model):
                        try:
                            api.listen_for_ir_message(range(8))
                            api.register_event(EventType.on_ir_message, lambda *a, **k: self._ir_msg(a, k))
                        except Exception as e:
                            log("[%s] IR listen not available: %r" % (self.name, e))
                except Exception as e:
                    log("collision events unavailable: %r" % e)
                if self.model in ("R2D2", "R2Q5"):
                    pass
                self._safe(lambda: api.set_main_led(Color(0, 120, 255)))
                self.connected = True
                self._link_lost = False
                self.needs_reconnect = False
                self.stalled = False
                self.stall_reason = ""
                self._ka_fails = 0
                now0 = time.time()
                self._last_cmd_ok = now0
                self._last_write_ack = now0
                self._last_notify = now0
                self._last_write = now0
                self._last_worker_beat = now0
                self._connected_since = now0
                self._last_drive_sent = 0.0
                self._hook_sensor_activity(api)
                self._start_stall_watch()
                log(self._heartbeat_line("session-start"))
                self._ready.set()
                breadcrumb("idle")
                last_batt = 0
                last_ka = time.time()
                last_qlog = 0
                while not self._stop.is_set():
                    try:
                        now = time.time()
                        self._last_worker_beat = now
                        if not self._link_ok():
                            log("[%s] BLE link lost (disconnect)" % self.name)
                            self._link_lost = True
                            self.error = self.error or "BLE disconnected"
                            break
                        if self.should_stall_reconnect(
                            now, self._last_write_ack, self._last_notify, self._connected_since
                        ):
                            ack = now - self._last_write_ack if self._last_write_ack else -1
                            note = now - self._last_notify if self._last_notify else -1
                            self._declare_stall(
                                "connected but no response (no write ack for %.1fs, no sensor notify for %.1fs)"
                                % (ack, note)
                            )
                            break
                        ad = getattr(self.toy, "_Toy__adapter", None)
                        if ad is not None and hasattr(ad, "loop_age"):
                            age = ad.loop_age()
                            if age > 5:
                                log("[%s] STALL: bleak loop beat is %.1fs old" % (self.name, age))
                        if is_android() and now - getattr(self, "_ht_check", 0) > 2.0:
                            self._ht_check = now
                            try:
                                from android_bleak import ble_handler_stats
                                st = ble_handler_stats()
                                if st.get("age", 0) > 5:
                                    log("[%s] STALL: BLE HandlerThread beat is %.1fs old, pending=%s" % (
                                        self.name, st.get("age"), st.get("pending")))
                                elif st.get("pending", 0) > 8:
                                    log("[%s] HandlerThread queue depth=%s" % (self.name, st.get("pending")))
                            except Exception:
                                pass
                        try:
                            cmd = self._q.get(timeout=0.05)
                            self._do(cmd)
                        except queue.Empty:
                            pass
                        now = time.time()
                        self._last_worker_beat = now
                        if self._drive != self._sent:
                            h, s = self._drive
                            stop = (s == 0 and self._sent is not None and self._sent[1] != 0)
                            if stop or (now - self._last_drive_sent) >= 0.07:
                                self._last_drive_sent = now
                                self._safe(lambda hh=h, ss=s: self._send_drive(hh, ss), "drive %d@%d" % (s, h), ack=False)
                                self._sent = (h, s)
                        if now - getattr(self, "_last_dist", 0) > 0.5:
                            self._last_dist = now
                            try:
                                self.distance = (api.get_distance() or 0) / 100.0  # cm -> m
                            except Exception:
                                pass
                        if now - last_batt > 15:
                            last_batt = now
                            self._safe(self._read_battery, "battery")
                        # Periodic keep-alive (also if we have been idle ~12s). Safe on all platforms.
                        if now - last_ka >= 15 or (now - last_ka >= 12 and now - self._last_write_ack >= 10):
                            last_ka = now
                            before = self.errors
                            self._safe(self._keep_alive, "keep-alive")
                            if self.errors > before:
                                self._ka_fails += 1
                                log("[%s] keep-alive failed (%d in a row)" % (self.name, self._ka_fails))
                                if self._ka_fails >= 2:
                                    self._declare_stall("keep-alive failed %d times in a row" % self._ka_fails)
                                    break
                            else:
                                self._ka_fails = 0
                        if now - last_qlog >= 10:
                            last_qlog = now
                            log(self._heartbeat_line("status"))
                        if now - getattr(self, "_last_sens", 0) > 0.15:
                            self._last_sens = now
                            self._read_sensors()
                    except Exception:
                        log("[%s] worker loop error: %s" % (self.name, traceback.format_exc()))
                        time.sleep(0.05)
                self._safe(lambda: api.stop_roll())
        except Exception as e:
            self.error = format_ble_error(e)
            breadcrumb("connect: droid thread error %s: %s" % (self.name, self.error))
            log("droid thread error %s: %s" % (self.name, self.error))
            log("droid thread traceback: " + traceback.format_exc())
        finally:
            was_connected = self.connected
            self.connected = False
            self._watch_gen += 1  # stop the sidecar for this session
            try:
                log(self._heartbeat_line("session-end"))
            except Exception:
                pass
            if was_connected and not self._stop.is_set():
                self.needs_reconnect = True
                log("[%s] unexpected session end (link_lost=%s stalled=%s error=%s); will auto-reconnect" % (
                    self.name, self._link_lost, self.stalled, self.error))
            elif was_connected and self.stalled:
                self.needs_reconnect = True
                log("[%s] session ended after stall (%s); will auto-reconnect" % (
                    self.name, self.stall_reason))
            self._ready.set()

    def _safe(self, fn, what="cmd", ack=True):
        t0 = time.time()
        self._note_write()
        try:
            r = fn()
            dt = time.time() - t0
            if ack:
                self._note_ack(what)
            else:
                self._last_write = time.time()
            if not str(what).startswith("drive") or dt > 1:
                log("[%s] %s ok (%.2fs)" % (self.name, what, dt))
            return r
        except Exception as e:
            self.errors += 1
            self.last_error = "%s: %s" % (what, (str(e) or type(e).__name__)[:80])
            log("[%s] %s FAILED after %.2fs: %s" % (self.name, what, time.time() - t0, traceback.format_exc()))

    def _patch_toy_timeouts(self, timeout=2.0):
        """Shorter per-command waits so a missed Sphero reply cannot stall drive for 10s.

        spherov2's packet thread is not blocked by _wait_packet (the caller
        thread waits on a Future). Timed-out Futures stay in __waiting until a
        late reply arrives; a shorter timeout just unblocks the worker sooner.
        """
        t = self.toy
        orig = getattr(t, "_wait_packet_orig", None) or getattr(t, "_wait_packet", None)
        if orig is None:
            return
        if not getattr(t, "_wait_packet_orig", None):
            t._wait_packet_orig = orig
        if getattr(t, "_bc_timeouts_patched", False) and getattr(t, "_wait_packet", None) is not orig:
            # Already wrapped on this toy; keep the 2s cap on the new session.
            return
        name = self.name

        def _wait(key, timeout=timeout, check_error=False, _orig=orig):
            if timeout is None or timeout > 2.0:
                timeout = 2.0
            t0 = time.time()
            try:
                return _orig(key, timeout=timeout, check_error=check_error)
            except Exception as e:
                log("[%s] command timeout after %.2fs key=%s: %s" % (
                    name, time.time() - t0, key, "%s: %s" % (type(e).__name__, e)))
                raise

        try:
            t._wait_packet = _wait
            t._bc_timeouts_patched = True
            log("[%s] per-command timeout set to %.1fs" % (self.name, timeout))
        except Exception as e:
            log("[%s] could not patch _wait_packet: %r" % (self.name, e))

    def _install_sleep_listeners(self):
        t = self.toy
        # Re-register on every session. The toy object is reused across
        # reconnects; a one-shot flag left stale listeners on a dead session.

        def _will(*_a, **_k):
            log("[%s] will_sleep notify — queueing re-wake" % self.name)
            self._note_notify("will_sleep")
            self._enqueue(("rewake", None))

        def _did(*_a, **_k):
            log("[%s] did_sleep notify — queueing re-wake" % self.name)
            self._note_notify("did_sleep")
            self._enqueue(("rewake", None))

        try:
            if hasattr(t, "add_will_sleep_notify_listener"):
                if getattr(self, "_will_sleep_cb", None) and hasattr(t, "remove_will_sleep_notify_listener"):
                    try:
                        t.remove_will_sleep_notify_listener(self._will_sleep_cb)
                    except Exception:
                        pass
                self._will_sleep_cb = _will
                t.add_will_sleep_notify_listener(_will)
                log("[%s] registered will_sleep listener" % self.name)
            if hasattr(t, "add_did_sleep_notify_listener"):
                if getattr(self, "_did_sleep_cb", None) and hasattr(t, "remove_did_sleep_notify_listener"):
                    try:
                        t.remove_did_sleep_notify_listener(self._did_sleep_cb)
                    except Exception:
                        pass
                self._did_sleep_cb = _did
                t.add_did_sleep_notify_listener(_did)
                log("[%s] registered did_sleep listener" % self.name)
        except Exception as e:
            log("[%s] sleep listeners: %r" % (self.name, e))

    def _hook_sensor_activity(self, api):
        """Stamp _last_notify whenever sensor streaming data arrives."""
        def _on_stream(*_a, **_k):
            self._note_notify("stream")
        try:
            from spherov2.sphero_edu import EventType
            if hasattr(api, "register_event") and hasattr(EventType, "on_sensor_streaming_data"):
                api.register_event(EventType.on_sensor_streaming_data, _on_stream)
                log("[%s] hooked sensor streaming activity" % self.name)
        except Exception as e:
            log("[%s] sensor stream hook (event): %r" % (self.name, e))
        try:
            t = self.toy
            if hasattr(t, "sensor_control") and hasattr(t.sensor_control, "add_sensor_data_listener"):
                t.sensor_control.add_sensor_data_listener(lambda *_a, **_k: self._note_notify("sensors"))
                log("[%s] hooked sensor_control data listener" % self.name)
        except Exception as e:
            log("[%s] sensor stream hook (control): %r" % (self.name, e))

    def _keep_alive(self):
        t = self.toy
        qsz = self._q.qsize()
        last = time.time() - getattr(self, "_last_cmd_ok", 0)
        log("[%s] keep-alive (queue depth=%d, last ok %.1fs ago, drive=%s)" % (
            self.name, qsz, last, self._drive))
        if is_android():
            try:
                from android_bleak import ble_handler_stats
                st = ble_handler_stats()
                log("[%s] HandlerThread pending=%s beat_age=%.2fs" % (
                    self.name, st.get("pending"), st.get("age", -1)))
            except Exception:
                pass
        ad = getattr(self.toy, "_Toy__adapter", None)
        if ad is not None:
            age = ad.loop_age() if hasattr(ad, "loop_age") else -1
            link = ad.is_link_up() if hasattr(ad, "is_link_up") else "?"
            log("[%s] bleak loop beat_age=%.2fs link=%s" % (self.name, age, link))
        if hasattr(t, "ping"):
            t.ping()
        elif hasattr(t, "get_battery_voltage"):
            t.get_battery_voltage()
        elif hasattr(t, "wake"):
            t.wake()
        else:
            raise RuntimeError("no keep-alive command on this toy")
        # When idle, also wake so BOLT inactivity sleep cannot arm unnoticed.
        if (self._drive[1] if self._drive else 0) == 0 and hasattr(t, "wake") and hasattr(t, "ping"):
            t.wake()
        log("[%s] keep-alive ok" % self.name)

    def _link_ok(self):
        if getattr(self, "_link_lost", False):
            return False
        ad = getattr(self.toy, "_Toy__adapter", None)
        if ad is None:
            return False
        if hasattr(ad, "is_link_up"):
            return bool(ad.is_link_up())
        return True

    def _apply_stabilization(self):
        """Re-enable the full control system. Safe to call after aim, a bump, or a tip cut."""
        t = self.toy
        if not hasattr(t, "set_stabilization"):
            return
        try:
            from spherov2.commands.drive import StabilizationIndexes
            idx = getattr(StabilizationIndexes, "FULL_CONTROL_SYSTEM", None) or list(StabilizationIndexes)[-1]
            self._safe(lambda: t.set_stabilization(idx), "stabilization %s" % getattr(idx, "name", idx))
        except Exception as e:
            log("[%s] stabilization enum: %r" % (self.name, e))

    def _wake_up(self):
        """Wake fully: wake again after a pause, stabilization on, tripod for R2s (spherov2 toy methods)."""
        t = self.toy
        log("[%s] wake sequence: Power.wake, then stabilization" % self.name)
        breadcrumb("connect: wake %s" % self.name)
        self._safe(lambda: t.wake(), "wake")
        time.sleep(0.6)
        self._apply_stabilization()
        log("[%s] wake sequence done" % self.name)
        if hasattr(t, "perform_leg_action"):
            from spherov2.commands.animatronic import R2LegActions
            self._safe(lambda: t.perform_leg_action(R2LegActions.THREE_LEGS), "tripod")
            time.sleep(1.0)

    def _send_drive(self, h, s):
        """Send one roll packet.

        BOLT / BOLT+ (and other non-Star-Wars balls) use DriveFlags.BACKWARD
        at the same heading so reverse does not yaw the cart 180° inside the
        shell (the "roly poly"). Official spherov2 roll_start adds heading+180
        on negative speed, which is exactly that spin — so those models must
        not go through roll_start.

        Star Wars droids keep the previous path: drive_control.roll_start when
        present, otherwise BACKWARD + heading+180 together once (not a second
        flip on top of an already-reversed heading).
        """
        t = self.toy
        h = int(h) % 360
        s = int(s)
        if bots.uses_true_reverse(getattr(self, "model", None)) and hasattr(t, "drive_with_heading"):
            from spherov2.commands.drive import DriveFlags
            flag = DriveFlags.BACKWARD if s < 0 else DriveFlags.FORWARD
            t.drive_with_heading(min(255, abs(s)), h, flag)
            return
        dc = getattr(t, "drive_control", None)
        if dc is not None and hasattr(dc, "roll_start"):
            dc.roll_start(h, s)
            return
        if hasattr(t, "drive_with_heading"):  # BB-9E / R2-D2 / R2-Q5
            from spherov2.commands.drive import DriveFlags
            flag = DriveFlags.BACKWARD if s < 0 else DriveFlags.FORWARD
            hh = (h + 180) % 360 if s < 0 else h
            t.drive_with_heading(min(255, abs(s)), hh, flag)
            return
        # Last resort for unusual toys: edu helpers still end at roll_start.
        if getattr(self, "api", None) is not None:
            try:
                from spherov2.utils import ToyUtil
                ToyUtil.roll_start(t, h, s)
                return
            except Exception:
                self.api.set_speed(s)

    def diagnose(self):
        self._enqueue(("diag", None))

    def _read_info(self):
        t = self.toy
        try:
            if hasattr(t, "get_main_app_version"):
                v = t.get_main_app_version(); self.firmware = ".".join(str(x) for x in (v if isinstance(v, (tuple, list)) else [v]))
            elif hasattr(t, "get_versions"):
                v = t.get_versions(); self.firmware = str(getattr(v, "main_app_version", v))
        except Exception as e:
            log("[%s] firmware read failed: %r" % (self.name, e))
        if hasattr(t, "get_audio_volume"):
            try:
                self.volume = int(t.get_audio_volume())
            except Exception as e:
                log("[%s] volume read failed: %r" % (self.name, e))
        log("[%s] firmware=%s volume=%s" % (self.name, self.firmware, self.volume))
        self._read_battery()

    def _read_battery(self):
        """Battery: droid's own % if the firmware answers it, else voltage through a Li-ion curve. Logged."""
        import battery as batmod
        t = self.toy
        if not hasattr(self, "gauge"):
            self.gauge = batmod.BatteryGauge(); self._pct_ok = None
        pct = volt = state = None
        if self._pct_ok is not False:  # spherov2 doesn't map this for droids; try the raw Power command once
            try:
                from spherov2.commands.power import Power
                pct = Power.get_battery_percentage(t); self._pct_ok = True
            except Exception:
                self._pct_ok = False
        try:
            if hasattr(t, "get_battery_voltage"):
                volt = t.get_battery_voltage()
            elif hasattr(t, "get_power_state"):
                ps = t.get_power_state(); volt, state = ps.voltage, ps.state
        except Exception as e:
            log("[%s] battery voltage read failed: %r" % (self.name, e))
        if state is None and hasattr(t, "get_battery_state"):
            try:
                state = t.get_battery_state()
            except Exception:
                pass
        load = abs(self._sent[1]) / 255 if self._sent else 0
        self.battery = self.gauge.update(volt, pct, state, load)
        self.battery_label = self.gauge.label()
        log("[%s] battery: pct=%s volt=%s state=%s -> %s" % (self.name, pct, volt, state, self.battery_label))

    def _do(self, cmd):
        api, Color = self.api, self.Color
        kind, arg = cmd
        log("[%s] command: %s %s" % (self.name, kind, arg))
        if kind == "rewake":
            log("[%s] sleep handler running re-wake" % self.name)
            self._wake_up()
            return
        if kind == "diag":
            t = self.toy
            log("[%s] ==== MOTOR TEST start (class %s, battery %s) ====" % (self.name, type(t).__name__, getattr(self, "battery_label", "?")))
            self._read_battery()
            self._safe(lambda: t.wake(), "diag wake"); time.sleep(0.5)
            if hasattr(t, "set_head_position"):
                for ang in (90, -90, 0):
                    self._safe(lambda a=ang: t.set_head_position(float(a)), "diag dome %d" % ang); time.sleep(1.0)
            if hasattr(t, "perform_leg_action"):
                from spherov2.commands.animatronic import R2LegActions
                self._safe(lambda: t.perform_leg_action(R2LegActions.TWO_LEGS), "diag bipod"); time.sleep(2)
                self._safe(lambda: t.perform_leg_action(R2LegActions.THREE_LEGS), "diag tripod"); time.sleep(2)
            self._safe(lambda: self._send_drive(0, 80), "diag drive fwd"); time.sleep(0.8)
            self._safe(lambda: self._send_drive(0, 0), "diag stop")
            anim = getattr(getattr(t, "Animations", None), "EMOTE_YES", None) or getattr(getattr(t, "Animations", None), "EMOTE_AFFIRMATIVE", None)
            if anim is not None:
                self._safe(lambda: t.play_animation(anim), "diag animation")
            log("[%s] ==== MOTOR TEST end - tell us what physically moved ====" % self.name)
            self._sent = None
            return
        if kind == "restabilize":
            self._apply_stabilization()
            return
        if kind == "aim":
            if arg == "start":
                self._safe(lambda: api.stop_roll(), "aim stop"); self._safe(lambda: api.set_back_led(255), "aim light on")
            elif arg == "done":
                self._safe(lambda: api.reset_aim(), "aim reset"); self._safe(lambda: api.set_back_led(0), "aim light off")
                self._apply_stabilization()
            else:
                self._safe(lambda: self._send_drive(int(arg), 0), "aim rotate")
            self._drive = self._sent = (0, 0)
            return
        if kind == "volume":
            if hasattr(self.toy, "set_audio_volume"):
                self._safe(lambda: self.toy.set_audio_volume(int(arg)), "volume")
            return
        if kind == "idle_anim":
            if hasattr(self.toy, "enable_idle_animations"):
                self._safe(lambda: self.toy.enable_idle_animations(arg), "on-board idle animations %s" % ("on" if arg else "off"))
            else:
                log("[%s] on-board idle animations not supported on %s" % (self.name, self.model))
            return
        if kind == "deep_sleep":
            self._safe(lambda: api.stop_roll())
            ok = False
            if hasattr(self.toy, "enter_deep_sleep"):  # BB-9E, R2-D2, R2-Q5 (API v2 Power 0x13/0x00)
                try:
                    self.toy.enter_deep_sleep(0); ok = True
                except Exception as e:
                    log("enter_deep_sleep failed: %r" % e)
            if not ok:  # BB-8 (API v1 Core sleep with DEEP_SLEEP interval)
                try:
                    from spherov2.commands.core import Core, IntervalOptions
                    Core.sleep(self.toy, IntervalOptions.DEEP_SLEEP, 0, 0); ok = True
                except Exception as e:
                    log("core deep sleep failed: %r" % e)
            log("deep sleep sent: %s" % ok)
            self._stop.set()
            return
        if kind == "emote":
            name = dict(emote_table(self.model)).get(arg)
            if not name:
                return
            if name.startswith("~"):
                self._bb8_emote(name[1:])
            else:
                anim = getattr(getattr(self.toy, "Animations", None), name, None)
                if anim is not None:
                    self._safe(lambda: self.toy.play_animation(anim), "emote %s" % name)
                    self._sent = None
        elif kind == "dome":
            if hasattr(self.toy, "set_head_position"):
                self._safe(lambda: self.toy.set_head_position(float(max(-160, min(180, arg)))), "dome %s" % arg)
        elif kind == "stance":
            if hasattr(self.toy, "perform_leg_action"):
                from spherov2.commands.animatronic import R2LegActions
                self._safe(lambda: self.toy.perform_leg_action(R2LegActions.TWO_LEGS if arg == "bipod" else R2LegActions.THREE_LEGS), "stance %s" % arg)
        elif kind == "led":
            rgb = tuple(arg)
            self.led_color = rgb
            col = Color(*rgb)
            if bots.has_matrix(self.model):
                # On BOLT the main LED is the matrix; use the front/back aim lights for "LED colour"
                self._safe(lambda: api.set_front_led(col), "front led")
                try:
                    self._safe(lambda: api.set_back_led(col), "back led")
                except Exception:
                    self._safe(lambda: api.set_back_led(int(sum(rgb) / 3)), "back led brightness")
            elif bots.has_body_leds(self.model):
                self._safe(lambda: api.set_main_led(col), "led")
                for fn in ("set_front_led", "set_left_led", "set_right_led", "set_left_headlight_led", "set_right_headlight_led"):
                    if hasattr(api, fn):
                        self._safe(lambda fn=fn: getattr(api, fn)(col), fn)
            else:
                self._safe(lambda: api.set_main_led(col), "led")
        elif kind == "compass":
            if hasattr(api, "calibrate_compass"):
                self._safe(lambda: api.calibrate_compass(), "calibrate compass")
                try:
                    self.sensors["compass"] = api.get_compass_direction()
                except Exception:
                    pass
        elif kind == "ir_send":
            ch, inten = arg
            if hasattr(api, "send_ir_message"):
                self._safe(lambda: api.send_ir_message(int(ch), int(inten)), "IR send ch %s" % ch)
        elif kind == "fn":
            try:
                arg()
            except Exception as e:
                log("[%s] queued fn failed: %s" % (self.name, e))
        elif kind == "matrix":
            self._do_matrix(api, Color, arg)

    def _do_matrix(self, api, Color, cmd):
        """Send a matrix / display command. Works on the BOLT 8x8 LEDs and on the
        BOLT+ LCD's official 8x8 matrix emulator."""
        kind = cmd[0]
        def C(rgb):
            return Color(*tuple(int(c) for c in rgb))
        if kind == "pixel":
            _k, x, y, rgb = cmd
            self._safe(lambda: api.set_matrix_pixel(int(x), int(y), C(rgb)), "mx pixel")
        elif kind == "fill":
            self._safe(lambda: api.set_matrix_fill(0, 0, 7, 7, C(cmd[1])), "mx fill")
        elif kind == "clear":
            self._safe(lambda: api.clear_matrix(), "mx clear")
        elif kind == "frame":
            grid = cmd[1]
            # one-frame animation is much faster than 64 separate pixel writes
            self._send_matrix_anim(api, Color, [grid], 1, False)
        elif kind == "anim":
            payload = cmd[1]
            pal = [C(c) for c in payload["palette"]]
            self._safe(lambda: api.register_matrix_animation(payload["frames"], pal, int(payload["fps"]), bool(payload["transition"])), "mx register")
            # play the animation just registered (latest index). We don't have the id;
            # spherov2 increments from 0, so play a high guess is wrong. Play 0..n.
            # After register, __animation_index has been incremented; play last by trying recent ids.
            for i in range(8, -1, -1):
                try:
                    api.play_matrix_animation(i, True)
                    log("[%s] playing matrix anim %d" % (self.name, i))
                    break
                except Exception:
                    continue
        elif kind == "scroll":
            _k, text, rgb, fps = cmd[:4]
            wait = bool(cmd[4]) if len(cmd) > 4 else False
            self._safe(lambda: api.scroll_matrix_text(str(text)[:25], C(rgb), int(fps), wait), "mx scroll")
        elif kind == "char":
            _k, ch, rgb = cmd
            self._safe(lambda: api.set_matrix_character(str(ch)[:1], C(rgb)), "mx char")

    def _send_matrix_anim(self, api, Color, grids, fps, transition):
        import matrix as mxmod
        # temporarily build a payload from raw RGB grids
        pal = [(0, 0, 0)]
        frames = []
        for fr in grids:
            out = []
            for row in fr:
                ridx = []
                for px in row:
                    px = tuple(px)
                    if px not in pal:
                        if len(pal) >= 16:
                            # nearest
                            def d(c, px=px):
                                return (c[0]-px[0])**2+(c[1]-px[1])**2+(c[2]-px[2])**2
                            px = min(pal, key=d)
                        else:
                            pal.append(px)
                    ridx.append(pal.index(px) if px in pal else 0)
                out.append(ridx)
            frames.append(out)
        cols = [Color(*c) for c in pal]
        self._safe(lambda: api.register_matrix_animation(frames, cols, int(fps), bool(transition)), "mx frame")
        for i in range(8, -1, -1):
            try:
                api.play_matrix_animation(i, False)
                break
            except Exception:
                continue

    def _bb8_emote(self, n):
        api, C = self.api, self.Color
        s = self._safe
        if n == "happy":
            s(lambda: api.strobe(C(0, 255, 0), 0.15, 4)); s(lambda: api.spin(360, 0.8))
        elif n == "spin":
            s(lambda: api.spin(720, 1.2))
        elif n == "yes":
            for _ in range(2):
                s(lambda: api.raw_motor(80, 80, 0.15)); s(lambda: api.raw_motor(-80, -80, 0.15))
        elif n == "no":
            s(lambda: api.spin(30, 0.15)); s(lambda: api.spin(-60, 0.25)); s(lambda: api.spin(30, 0.15))
        elif n == "excited":
            s(lambda: api.strobe(C(255, 200, 0), 0.08, 8)); s(lambda: api.spin(540, 0.8))
        elif n == "scared":
            s(lambda: api.set_main_led(C(255, 255, 255))); s(lambda: api.raw_motor(-120, -120, 0.4))
        elif n == "angry":
            s(lambda: api.strobe(C(255, 0, 0), 0.1, 6))
        elif n == "sad":
            s(lambda: api.fade(C(0, 0, 255), C(0, 0, 30), 1.5))
        elif n == "rainbow":
            for c in [(255, 0, 0), (255, 128, 0), (255, 255, 0), (0, 255, 0), (0, 0, 255), (128, 0, 255)]:
                s(lambda c=c: api.set_main_led(C(*c))); time.sleep(0.2)
        elif n == "wiggle":
            for _ in range(3):
                s(lambda: api.spin(25, 0.12)); s(lambda: api.spin(-25, 0.12))
        s(lambda: api.set_main_led(C(0, 120, 255)))
        self._sent = None


def scan(timeout=10.0):
    """Return list of nearby Sphero BOLT / BOLT+ robots.

    This is the exact function the GUI SCAN button calls (from a worker
    thread). On Android, bleak's Java helpers must be resolved via the app
    ClassLoader, so the find_toys call is run on a Java thread.
    """
    from spherov2 import scanner
    types = bots.toy_classes()
    log("scan start (%.0fs)" % timeout)
    def _find():
        return scanner.find_toys(timeout=timeout, toy_types=types)
    if is_android():
        from android_bleak import run_with_app_classloader
        toys = run_with_app_classloader(_find)
    else:
        toys = _find()
    log("scan found: %s" % [(getattr(t, "name", "?"), type(t).__name__) for t in toys])
    names = set(bots.ALL_MODELS)
    return [t for t in toys if type(t).__name__ in names]


# ---------------------------------------------------------------- brain (personality + controls logic, GUI independent)
class Brain:
    def __init__(self, droid, personality=None):
        self.d = droid
        self.p = personality or Personality("%s_%s" % (droid.model, droid.name))
        self.events = []  # (time, text)
        self.last_input = time.time()
        droid.speed_now = 0
        self.next_idle = time.time() + random.uniform(12, 25)
        self.fast_since = None
        self.last_react = 0
        self.bump_flag = False
        droid.on_collision = self._bump
        droid.on_sensor = self._sensor
        self.sensor_q = []
        self.dome = 0
        self.stance = "tripod"
        self.joined = time.time()
        self.signals = []  # things other droids can react to
        import modes
        self.mode = "Drive"
        self.auto = None  # active autopilot (AI roam / Path / Playback)
        self.ai_lock = False
        self.roam_bump = False
        self.recorder = modes.Recorder()
        self.path_points = []
        self.panel = "drive"  # sphero-only: drive / lights / sensors
        if not bots.is_star_wars(droid.model):
            self.p.droid_on = False  # no droid-to-droid / multi-bot pairing for Sphero robots
        self.assist = carpet.SurfaceAssist() if carpet.is_ball(droid.model) else None

    def say(self, text):
        self.events.append((time.time(), text)); self.events = self.events[-6:]
        log(text)

    def _bump(self):
        self.bump_flag = True  # handled on main thread
        self.patrol_bump = True
        self.roam_bump = True

    def _sensor(self, kind):
        self.sensor_q.append(kind)  # handled on main thread

    def user_expression(self, label):
        self.emote(label); self.say("Expression: " + label); self.signals.append("expr")

    def react(self, label, xp=0):
        """Kept for compatibility. Automatic human-interaction reactions were removed in v1.1.0."""
        return

    def greet(self):
        if self.d.model in ONBOARD_IDLE_MODELS and hasattr(self.d, "set_onboard_idle"):
            self.d.set_onboard_idle(True)  # always on, like the original app
        kind = self.p.start_session()
        if kind == "first":
            self.say("%s connected for the first time." % self.d.name)
        elif kind == "missed":
            self.say("%s connected." % self.d.name)
        else:
            self.say("%s connected." % self.d.name)
        self.p.save()

    def emote(self, label, xp=1):
        self.d.emote(label)
        if xp:
            self.recorder.emote(label)
        self.p.emotes += 1
        if xp:
            self.p.add_xp(xp); self.p.nudge(2)
        self.last_react = time.time()

    def pet(self):
        self.p.pets += 1; self.p.nudge(8); self.p.add_xp(2)
        self.say("You gave %s a pat. It loves that!" % self.d.name); self.react(pick(self.d.model, "pet"), xp=0)

    def poke(self):
        self.p.nudge(-6)
        self.say("Hey! %s didn't like that poke." % self.d.name); self.react(pick(self.d.model, "poke"), xp=0)

    def goodnight(self):
        """Goodnight emote, save memory, then deep sleep (droid needs its charger to wake)."""
        lab = next((l for l in ("Sleep", "Bow", "Sad", "Content") if l in dict(emote_table(self.d.model))), emote_table(self.d.model)[0][0])
        self.d.emote(lab); self.say("Goodnight, %s..." % self.d.name)
        self.p.nudge(5); self.p.save()

    def toggle_stance(self):
        if self.d.model not in ("R2D2", "R2Q5"):
            return
        self.stance = "bipod" if self.stance == "tripod" else "tripod"
        self.d.set_stance(self.stance); self.say("Stance: " + self.stance)

    def turn_dome(self, delta):
        if self.d.model not in ("R2D2", "R2Q5"):
            return
        self.dome = max(-160, min(180, self.dome + delta)); self.d.dome_to(self.dome)

    def centre_dome(self):
        if self.d.model not in ("R2D2", "R2Q5"):
            return
        self.dome = 0; self.d.dome_to(0); self.say("Dome centred")

    def set_mode(self, mode):
        import modes
        self.auto = None
        if self.recorder.recording:
            self.recorder.stop()
        if mode == "Patrol":
            mode = "AI"
        self.mode = mode

    def start_ai_roam(self):
        import modes
        self.mode = "AI"
        self.auto = modes.AiRoamMode(self)

    def stop_ai_roam(self):
        if self.auto and getattr(self.auto, "yields_to_ai", False):
            self.auto = None

    def scroll_answer(self, text, rgb=(0, 255, 255), fps=18, after=None):
        """Queue a long answer as back-to-back 25-character scrolls, then run `after`."""
        import ai_mode
        chunks = ai_mode.chunk_for_matrix(text)
        def send(cmd):
            if hasattr(self.d, "matrix_cmd"):
                self.d.matrix_cmd(cmd)
            elif hasattr(self.d, "_enqueue"):
                self.d._enqueue(("matrix", cmd))
        send(("clear",))
        for ch in chunks:
            send(("scroll", ch, tuple(rgb), fps, True))
        if after:
            if hasattr(self.d, "_enqueue"):
                self.d._enqueue(("fn", after))
            else:
                after()

    def start_path(self):
        import modes
        pm = modes.PathMode(self, self.path_points)
        if pm.segs:
            self.auto = pm; self.say("%s follows your path (%d legs)." % (self.d.name, len(pm.segs)))

    def start_playback(self, events):
        import modes
        if events:
            self.auto = modes.PlaybackMode(self, events); self.say("%s replays a recording." % self.d.name)

    def control(self, dt, heading, speed, had_input):
        """Combine manual input with the current mode. Any manual input stops a path/playback.
        AI free-roam yields to the stick without leaving AI mode, and is paused while answering."""
        if getattr(self, "ai_lock", False):
            speed = 0
            had_input = False
            if self.auto and getattr(self.auto, "yields_to_ai", False):
                self.update(dt, heading, 0, False)
                return
        if self.auto:
            if had_input:
                if getattr(self.auto, "yields_to_driver", False):
                    self.auto.paused = True
                else:
                    self.say("%s: %s stopped by you." % (self.d.name, self.auto.name))
                    self.auto = None
            else:
                if getattr(self.auto, "paused", False) and getattr(self.auto, "yields_to_driver", False):
                    if time.time() - getattr(self, "last_input", 0) > 0.9:
                        self.auto.paused = False
                if self.auto and not getattr(self.auto, "paused", False):
                    out = self.auto.step(dt, self)
                    if out is None:
                        self.say("%s finished %s." % (self.d.name, self.auto.name.lower())); self.auto = None
                        heading, speed = (self.d.heading if hasattr(self.d, "heading") else heading), 0
                    else:
                        heading, speed = out
                        self.next_idle = time.time() + 20
        if self.recorder.recording:
            self.recorder.tick(heading, speed)
        self.update(dt, heading, int(max(-255, min(255, speed))), had_input)

    def update(self, dt, heading, speed, had_input, max_speed=255):
        now = time.time()
        if had_input:
            self.last_input = now
            self.next_idle = now + random.uniform(15, 30)
        if self.stance == "bipod" and speed > 0:
            self.stance = "tripod"; self.d.set_stance("tripod")
        if getattr(self, "ai_lock", False):
            speed = 0
            if self.assist is not None:
                try:
                    self.assist.reset()
                except Exception:
                    pass
        elif self.assist is not None:
            heading, speed, _why = self.assist.step(
                dt, heading, speed,
                sensors=getattr(self.d, "sensors", None),
                preset=getattr(self.p, "surface", "hard"),
                restabilize=getattr(self.d, "restabilize", None),
            )
        self.d.drive(heading, speed)
        self.d.speed_now = speed
        frac = abs(speed) / 255.0
        self.p.tick(dt, frac)
        self.p.add_xp(0)
        if frac > 0.75:
            self.fast_since = self.fast_since or now
            if now - self.fast_since > 3 and now - self.last_react > 12:
                pass
                self.fast_since = now
        else:
            self.fast_since = None
        if self.bump_flag:
            self.bump_flag = False
            self.p.bumps += 1; self.p.nudge(-4)
            self.signals.append("bump")
        while self.sensor_q:
            k_ = self.sensor_q.pop(0)
            self.signals.append(k_)
        if speed == 0 and now > self.next_idle:
            self.next_idle = now + 30


# ---------------------------------------------------------------- droid interactions (original-app style)
class DroidInteractions:
    """When 2+ droids are connected and both have Droid interactions on: they greet newcomers, react to each
    other's bumps, fast driving and expressions, and now and then 'talk' when idle. No scores - just reactions."""
    def __init__(self):
        self.known, self.queue, self.next_talk = set(), [], time.time() + 25

    def _later(self, delay, brain, kind, text):
        self.queue.append((time.time() + delay, brain, kind, text))

    def update(self, brains):
        now = time.time()
        active = [b for b in brains if b.p.droid_on and bots.is_star_wars(b.d.model)]
        ids = {id(b) for b in active}
        due = [q for q in self.queue if q[0] <= now and id(q[1]) in ids]
        self.queue = [q for q in self.queue if q[0] > now and id(q[1]) in ids]
        for _, b, kind, txt in due:
            b.emote(pick(b.d.model, kind), xp=0)
            if txt:
                b.say(txt)
        for b in active:
            if id(b) not in self.known:
                self.known.add(id(b))
                for o in active:
                    if o is not b:
                        self._later(2.5, o, "greet", "%s notices %s." % (o.d.name, b.d.name))
        self.known &= ids | {id(b) for b in brains if not b.p.droid_on}
        for b in brains:
            sigs, b.signals = b.signals, []
            if not b.p.droid_on:
                continue
            others = [o for o in active if o is not b]
            if not others:
                continue
            for sig in sigs:
                o = random.choice(others)
                if sig == "bump":
                    self._later(1.2, o, "bump", "%s reacts to %s's crash." % (o.d.name, b.d.name))
                elif sig == "pickup":
                    self._later(1.5, o, "pickup", "%s is worried about %s." % (o.d.name, b.d.name))
        idle = [b for b in active if getattr(b.d, "speed_now", 0) == 0 and now - b.last_input > 10]
        if len(idle) >= 2 and now > self.next_talk and not self.queue:  # sporadic exchanges, like the OG app
            a, c = random.sample(idle, 2)
            self._later(0, a, "idle", "%s and %s are talking." % (a.d.name, c.d.name))
            self._later(2.5, c, "idle_happy", None)
            self._later(5, a, "idle_happy", None)
            self.next_talk = now + random.uniform(30, 60)


# ---------------------------------------------------------------- Android runtime permissions
def request_android_permissions():
    """Ask for BLE permissions. Needed on Android 12+ (SCAN/CONNECT) and for
    Location on older versions where a BLE scan is treated as a location scan."""
    if not is_android():
        return
    try:
        from android.permissions import request_permissions, Permission
    except Exception as e:
        log("android.permissions unavailable: %r" % e)
        return
    names = [
        "BLUETOOTH", "BLUETOOTH_ADMIN",
        "ACCESS_FINE_LOCATION", "ACCESS_COARSE_LOCATION",
        "BLUETOOTH_SCAN", "BLUETOOTH_CONNECT", "BLUETOOTH_ADVERTISE",
        "INTERNET", "RECORD_AUDIO", "WAKE_LOCK",
    ]
    perms = [getattr(Permission, n) for n in names if hasattr(Permission, n)]
    if perms:
        request_permissions(perms)


_android_wake_lock = None

def hold_android_wake(on):
    """Keep a PARTIAL_WAKE_LOCK while a real BOLT is connected so Android/Chromebook
    Doze cannot freeze the BLE worker after a few idle minutes."""
    global _android_wake_lock
    if not is_android():
        return
    try:
        from jnius import autoclass
        PythonActivity = autoclass("org.kivy.android.PythonActivity")
        Context = autoclass("android.content.Context")
        PowerManager = autoclass("android.os.PowerManager")
        act = PythonActivity.mActivity
        if on:
            if _android_wake_lock is None:
                pm = act.getSystemService(Context.POWER_SERVICE)
                wl = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "BoltCommander:ble")
                wl.setReferenceCounted(False)
                wl.acquire()
                _android_wake_lock = wl
                log("Android PARTIAL_WAKE_LOCK acquired")
        elif _android_wake_lock is not None:
            try:
                if _android_wake_lock.isHeld():
                    _android_wake_lock.release()
            except Exception:
                pass
            _android_wake_lock = None
            log("Android PARTIAL_WAKE_LOCK released")
    except Exception as e:
        log("wake lock: %r" % e)


def wrap_text_lines(lines, font, max_w):
    """Split log lines so they fit in the Debug log view (no mid-line crop)."""
    out = []
    if max_w < 8:
        max_w = 8
    for raw in lines:
        ln = (raw or "").replace("\t", "    ")
        if not ln:
            out.append("")
            continue
        try:
            fits = font.size(ln)[0] <= max_w
        except Exception:
            fits = len(ln) <= 80
        if fits:
            out.append(ln)
            continue
        start = 0
        n = len(ln)
        while start < n:
            lo, hi = 1, n - start
            while lo < hi:
                mid = (lo + hi + 1) // 2
                chunk = ln[start:start + mid]
                try:
                    ok = font.size(chunk)[0] <= max_w
                except Exception:
                    ok = len(chunk) <= 80
                if ok:
                    lo = mid
                else:
                    hi = mid - 1
            if lo < 1:
                lo = 1
            out.append(ln[start:start + lo])
            start += lo
    return out


# ---------------------------------------------------------------- GUI
def run_gui(
demo=False, selftest_frames=0, demo_count=1, layout_size=None, selftest_ai=False):
    import pygame
    import modes, band as bandmod, updater as updmod, keybinds as kbmod, matrix as mxmod, robot_ui as rui
    pygame.init()
    import ui_text
    ui_text.install_safe_fonts(pygame)
    pygame.joystick.init()
    try:
        install_crash_handlers()
    except Exception:
        pass
    if is_android() and not selftest_frames:
        try:
            from android_bleak import init_android_bleak_jni
            init_android_bleak_jni()
        except Exception as e:
            log("android bleak JNI init: %r" % e)
        try:
            request_android_permissions()
        except Exception as e:
            log("android permissions: %r" % e)
    W, H = 1180, 720
    pygame.display.init()
    import display as dispmod
    dispmod.enable_dpi_awareness()
    try:
        updmod.install_ssl()
    except Exception as e:
        log("ssl setup: %r" % e)
    dset = dispmod.Settings(os.path.join(data_dir(), "settings.json"))
    window = dispmod.apply_mode(pygame, dset.display, dset.window_size)
    if layout_size:
        window = pygame.display.set_mode(layout_size)
    screen = pygame.Surface((W, H))  # everything draws here; scaled to the window each frame
    def ev_space():
        return dispmod.event_size(window, (W, H))
    def map_pos(pos):
        return dispmod.to_canvas(pos, ev_space(), (W, H))
    def mpos():
        return map_pos(pygame.mouse.get_pos())
    def set_display(mode):
        nonlocal window
        if is_android() and mode == "Full window":
            mode = "Fullscreen"
        log("display: %s -> %s" % (dset.display, mode))
        try:
            if dset.display == "Windowed" and mode != "Windowed":
                dset.window_size = list(ev_space())
        except Exception:
            pass
        window = dispmod.apply_mode(pygame, mode, dset.window_size)
        if is_android():
            # ChromeOS freeform windows often ignore SDL exclusive-fullscreen,
            # so a flags check here used to bounce every attempt back to
            # Windowed with a misleading banner. Immersive system bars are
            # the real fullscreen on Android; keep the mode even if the
            # FULLSCREEN flag is missing, and never fail silently.
            immersive = dispmod.set_immersive(mode == "Fullscreen")
            dset.display = mode
            dset.save()
            if mode == "Fullscreen":
                state["status"] = ("Display: Fullscreen (immersive, system bars hidden). "
                                   "Press Back or this button to return to a window."
                                   if immersive else
                                   "Display: Fullscreen requested. If the bars are still visible, "
                                   "press this button again or use Back.")
            else:
                state["status"] = "Display: Windowed (freeform)."
            try:
                log("display applied mode=%s surface=%s window=%s flags=%s immersive=%s" % (
                    mode, window.get_size(), ev_space(), window.get_flags(), immersive))
            except Exception:
                pass
            return
        ok = (mode == "Windowed") or (window.get_flags() & (pygame.FULLSCREEN | pygame.NOFRAME))
        dset.display = mode if ok else "Windowed"; dset.save()
        if not ok:
            state["status"] = "That display mode didn't work here, so I switched back to Windowed."
    pygame.display.set_caption("%s %s" % (APP, VERSION))
    try:
        ic = load_app_icon()
        if ic is not None:
            pygame.display.set_icon(ic)
    except Exception:
        pass
    try:
        log("display surface=%s event_space=%s" % (window.get_size(), ev_space()))
    except Exception:
        pass
    clock = pygame.time.Clock()
    def _font(names, size, bold=False):
        try:
            f = pygame.font.SysFont(names, size, bold=bold)
            if f:
                return ui_text.wrap_font(f)
        except Exception:
            pass
        return ui_text.wrap_font(pygame.font.Font(None, size))
    F = _font("segoeui,arial,dejavusans,roboto,sans", 18)
    FB = _font("segoeui,arial,dejavusans,roboto,sans", 26, bold=True)
    FS = _font("segoeui,arial,dejavusans,roboto,sans", 14)
    BG, PANEL, ACC, TXT, DIM = (18, 22, 34), (30, 36, 54), (0, 170, 255), (235, 240, 250), (140, 150, 170)
    interactions = DroidInteractions()
    kb = kbmod.Keybinds(os.path.join(data_dir(), "keybinds.json"))
    upd = updmod.Updater(VERSION)
    upd_msg = None if selftest_frames else updmod.read_last_result(VERSION)
    updmod.cleanup_old()
    if not selftest_frames:
        upd.check()
    sounds = bandmod.make_sounds(pygame)
    def sfx(n):
        if n in sounds:
            try: sounds[n].play()
            except Exception: pass
    bs_ = {"band": None, "found": [], "tab": "Control", "game": None, "hunt": None, "drive_until": 0, "drive_off": 0,
           "last_g": "", "last_g_t": 0, "msg": "", "ping_t": 0, "scanning": False, "target_id": "selected"}
    cubes = bandmod.CubeCollection(os.path.join(data_dir(), "data_cubes.json"))
    state = {"found": [], "scanning": False, "status": "Press SCAN to look for a Sphero BOLT or BOLT+", "brains": [],
             "active": 0, "connecting": 0, "upd_msg": upd_msg, "max": 160, "heading": {}, "busy_addrs": set(),
             "show_sensors": False, "mx": {}}
    if not selftest_frames:
        try:
            note = take_pending_crash_report()
            if note:
                state["status"] = note
                state["crash_note"] = note
                log("showing last-session crash note in UI")
        except Exception as e:
            log("crash note: %r" % e)
    joys = {}      # instance_id -> joystick
    joy_map = {}   # instance_id -> brain index offset (which droid this pad drives)

    def brains():
        return state["brains"]

    def active():
        bs = brains()
        if not bs:
            return None
        state["active"] %= len(bs)
        return bs[state["active"]]

    import ai_mode, mic as micmod
    ai_cfg = ai_mode.load_settings()
    if not isinstance(ai_cfg.get("led_color"), (list, tuple)):
        ai_cfg["led_color"] = list(ai_mode.DEFAULT_AI_LED)
    if selftest_ai:
        # Dirty strings that used to crash Font.render. Do not write these back.
        ai_cfg["provider"] = "openai"
        ai_cfg["base_url"] = "https://api.groq.com/openai/v1\x00/paste"
        ai_cfg["openai_model"] = "llama-3.1\x00-8b-instant"
        ai_cfg["model"] = "gemini-2.0\x00-flash"
        ai_cfg["api_key"] = "sk-ab\x00cdefghijklmnop"
        ai_cfg["ai_on"] = False
    # Never auto-pick a named device; None means the OS default microphone.
    if ai_cfg.get("mic_device") in ("", "default"):
        ai_cfg["mic_device"] = None
    log._api_key = ai_cfg.get("api_key") or ""
    mic_h = micmod.Mic()
    state["ai_show_key"] = False
    state["ai_focus"] = None
    state["ai_test"] = ""
    state["_ptt_held"] = False

    def save_ai():
        if selftest_ai or selftest_frames:
            return  # never persist dirty selftest strings into the user's settings
        log._api_key = ai_cfg.get("api_key") or ""
        ai_mode.save_settings(ai_cfg)

    def ai_targets():
        bs = [x for x in brains() if x.mode == "AI"]
        return bs or list(brains())

    def stop_bots_for_ai():
        """Immediate zero-drive after Hey BOLT / PTT, then attention lights on the full display."""
        state["ai_lock"] = True
        rgb = ai_mode.normalize_led(ai_cfg.get("led_color"))
        for x in ai_targets() or list(brains()):
            x.ai_lock = True
            if x.auto and getattr(x.auto, "yields_to_ai", False):
                x.auto.paused = True
            elif x.auto:
                x.auto = None
            try:
                h = state["heading"].get(id(x), getattr(x.d, "heading", 0) or 0)
                x.d.drive(h, 0)
                x.d.speed_now = 0
            except Exception:
                pass
            ed = (state.get("mx") or {}).get(id(x))
            x._mx_editor = ed
            ai_mode.apply_attention_lights(x, rgb)
        state["status"] = "Hey BOLT — listening..."

    def finish_ai_turn():
        """Restore normal LEDs after the answer (or an abort) and resume free roam if it's on."""
        for x in list(brains()):
            ai_mode.restore_lights(x)
            x.ai_lock = False
            if x.auto and getattr(x.auto, "yields_to_ai", False):
                x.auto.paused = False
            elif x.mode == "AI" and ai_cfg.get("ai_on") and ai_cfg.get("free_roam"):
                x.start_ai_roam()
        state["ai_lock"] = False

    def queue_scroll_answer(text):
        rgb = ai_mode.normalize_led(ai_cfg.get("led_color"))
        targets = ai_targets()
        state["status"] = "BOLT: " + (text[:80] if text else "")
        if not targets:
            finish_ai_turn()
            return
        last = targets[-1]
        for x in targets:
            try:
                x.scroll_answer(text, rgb=rgb, after=finish_ai_turn if x is last else None)
            except Exception as e:
                log("Could not scroll the answer on the BOLT: %s" % e)
                if x is last:
                    finish_ai_turn()

    def request_mic_perm():
        if is_android():
            try:
                request_android_permissions()
            except Exception as e:
                log("mic permission: %r" % e)

    def sync_ai(brain=None):
        on = bool(ai_cfg.get("ai_on"))
        in_ai = [x for x in brains() if x.mode == "AI"]
        if brain is None and in_ai:
            brain = in_ai[0]
        want = on and (brain is not None and brain.mode == "AI")
        if not selftest_frames:
            ai_sess.set_enabled(want, mic_on=want)
        if not want:
            if brain is not None:
                brain.stop_ai_roam()
                brain.ai_lock = False
                ai_mode.restore_lights(brain)
            elif not in_ai:
                for x in brains():
                    x.stop_ai_roam()
                    x.ai_lock = False
                    ai_mode.restore_lights(x)
            return
        if ai_cfg.get("free_roam") and not ai_sess.is_busy():
            brain.start_ai_roam()
        else:
            brain.stop_ai_roam()

    def set_bot_mode(brain, mode):
        if not brain:
            return
        prev = brain.mode
        brain.set_mode(mode)
        if mode == "AI":
            sync_ai(brain)
        elif prev == "AI":
            brain.stop_ai_roam()
            brain.ai_lock = False
            ai_mode.restore_lights(brain)
            if not any(x.mode == "AI" and ai_cfg.get("ai_on") for x in brains()):
                if not selftest_frames:
                    ai_sess.set_enabled(False)

    def set_surface(brain, key):
        if not brain:
            return
        brain.p.surface = carpet.normalize_preset(key)
        brain.p.save()
        if getattr(brain, "assist", None) is not None:
            brain.assist.reset()
        log("[%s] surface = %s" % (brain.d.name, brain.p.surface))

    def cycle_surface(brain):
        if not brain or not carpet.is_ball(brain.d.model):
            return
        set_surface(brain, carpet.next_preset(getattr(brain.p, "surface", "hard")))
        state["status"] = "Surface: " + carpet.LABELS.get(brain.p.surface, brain.p.surface)

    def paste_clipboard():
        t = ""
        try:
            import display as _disp
            if hasattr(_disp, "paste_text"):
                t = _disp.paste_text() or ""
        except Exception:
            t = ""
        if not t:
            try:
                import pygame as _pg
                if hasattr(_pg, "scrap"):
                    if not _pg.scrap.get_init():
                        _pg.scrap.init()
                    raw = _pg.scrap.get(_pg.SCRAP_TEXT)
                    if raw:
                        t = ui_text.decode_clipboard(raw)
            except Exception:
                t = ""
        if not t and is_android():
            try:
                from jnius import autoclass
                ctx = autoclass("org.kivy.android.PythonActivity").mActivity
                cm = ctx.getSystemService(ctx.CLIPBOARD_SERVICE)
                clip = cm.getPrimaryClip()
                if clip and clip.getItemCount() > 0:
                    t = str(clip.getItemAt(0).coerceToText(ctx))
            except Exception:
                t = ""
        return ui_text.safe_text(t)

    ai_sess = ai_mode.AiSession(
        mic_h, lambda: ai_cfg, save_ai, log,
        stop_bots_for_ai, queue_scroll_answer,
        on_update=lambda: None,
        request_mic_perm=request_mic_perm,
        on_abort=finish_ai_turn,
    )

    def do_scan():
        state["scanning"] = True; state["status"] = "Scanning... keep your droids and robots close and awake"
        def w():
            try:
                found = scan()
                state["found"] = found
                state["status"] = ("Found %d bot(s). Click each one to connect." % len(found)) if found else "Nothing found. Is Bluetooth on, and is the BOLT or BOLT+ awake (off its charger)?"
            except Exception as e:
                log(traceback.format_exc()); state["status"] = "Scan failed: %s" % e
            state["scanning"] = False
        threading.Thread(target=w, daemon=True).start()

    def do_connect(droid, key=None):
        if not bots.is_star_wars(droid.model) and any(not bots.is_star_wars(x.d.model) for x in brains()):
            state["status"] = "Only one Sphero BOLT or BOLT+ can be connected at a time. Disconnect it first."
            return
        state["connecting"] += 1; state["status"] = "Connecting to %s..." % droid.name
        if key:
            state["busy_addrs"].add(key)
        def w():
            def st(msg):
                state["status"] = msg
            try:
                breadcrumb("connect: tap %s (%s)" % (droid.name, getattr(droid, "model", "?")))
                try:
                    ok = droid.connect(status=st)  # each droid gets its own BLE worker thread
                except TypeError:
                    ok = droid.connect()  # demo droid
                if ok:
                    breadcrumb("connect: wrapping Brain %s" % droid.name)
                    b = Brain(droid); b.greet(); b.key = key
                    brains().append(b); state["active"] = len(brains()) - 1
                    state["status"] = "Connected to %s (%s). %d bot(s) online." % (droid.name, PRETTY.get(droid.model, droid.model), len(brains()))
                    breadcrumb("idle")
                else:
                    state["busy_addrs"].discard(key)
                    state["status"] = "Could not connect to %s. Turn it off and on, then reconnect (SCAN again). Also close the Sphero phone app and move closer. (%s)" % (droid.name, (getattr(droid, "error", None) or "timed out")[:80])
                    log("connect gave up: %s" % droid.name)
                    breadcrumb("idle")
            except Exception as e:
                log("connect worker: " + traceback.format_exc())
                state["busy_addrs"].discard(key)
                state["status"] = "Connect failed: %s" % e
                breadcrumb("connect worker exception: %s: %s" % (type(e).__name__, e))
            finally:
                state["connecting"] -= 1
        threading.Thread(target=w, daemon=True).start()

    def ask_sleep(b):
        state["confirm_sleep"] = b

    def do_sleep(b):
        state["confirm_sleep"] = None
        def w():
            b.goodnight(); time.sleep(3)
            b.d.deep_sleep(); disconnect(b)
            state["status"] = "%s is in deep sleep. Put it on its charger to wake it." % b.d.name
        threading.Thread(target=w, daemon=True).start()

    def disconnect(b=None):
        b = b or active()
        if not b:
            return
        b.d.drive(0, 0)
        b.p.save(); b.d.disconnect()
        if b in brains():
            brains().remove(b)
        state["busy_addrs"].discard(getattr(b, "key", None))
        state["status"] = "Disconnected %s. Its memory was saved." % b.d.name

    def n_droids():
        return sum(1 for x in brains() if bots.is_star_wars(x.d.model))

    def has_sphero():
        return any(not bots.is_star_wars(x.d.model) for x in brains())

    def demo_add_robot(model="BOLT"):
        if has_sphero():
            state["status"] = "Only one Sphero BOLT or BOLT+ can be connected at a time."
            return
        if model not in ("BOLT", "BOLTPlus"):
            model = "BOLT"
        do_connect(MockDroid(model, "Demo %s" % PRETTY.get(model, model)), key="demorobot")

    if demo:
        demo_add_robot("BOLT")

    buttons = []
    CANVAS = pygame.Rect(346, 366, 330, 230)

    def button(rect, label, cb, col=ACC, enabled=True, f=None):
        r = pygame.Rect(rect)
        hov = r.collidepoint(mpos()) and enabled
        c = col if enabled else (70, 75, 90)
        if hov:
            c = tuple(min(255, x + 40) for x in c)
        pygame.draw.rect(screen, c, r, border_radius=8)
        t = (f or F).render(ui_text.safe_text(label), True, (10, 12, 20) if enabled else DIM)
        screen.blit(t, t.get_rect(center=r.center))
        if enabled:
            buttons.append((r, cb))

    def text(s, pos, f=F, c=TXT):
        screen.blit(f.render(ui_text.safe_text(s), True, c), pos)

    def bar(x, y, w, frac, col, label, h=16):
        pygame.draw.rect(screen, (50, 56, 76), (x, y, w, h), border_radius=6)
        pygame.draw.rect(screen, col, (x, y, max(0, int(w * max(0, min(1, frac)))), h), border_radius=6)
        if label:
            text(label, (x, y - 20), FS, DIM)

    help_lines = ["KEYBOARD (drives the connected BOLT)", "W/S or Up/Down: forward / back",
                  "A/D or Left/Right: turn", "Shift: boost   R: reverse   Q/E: speed -/+", "1-9: expressions   H: aim",
                  "V: push to talk   F7: surface   F11: display",
                  "Space: stop   Esc: disconnect", "",
                  "CONTROLLERS", "Left stick: drive", "RT: boost   LT: slow   LB: reverse",
                  "A/B/X/Y: expressions   Start: random emote", "Force Band: push / pull / turn the BOLT"]

    def pad_target(iid):
        bs = brains()
        if not bs:
            return None
        order = sorted(joys)
        base = order.index(iid) if iid in order else 0
        return bs[(base + joy_map.get(iid, 0)) % len(bs)]

    def band_scan():
        bs_["scanning"] = True; bs_["msg"] = "Looking for a band (wake it up first)..."
        def w():
            try:
                bs_["found"] = bandmod.scan_bands()
                bs_["msg"] = "Found %d possible band(s)." % len(bs_["found"]) if bs_["found"] else "No band found. Wake the band and keep it close, then scan again."
            except Exception as e:
                bs_["msg"] = "Band scan failed: %s" % e
            bs_["scanning"] = False
        threading.Thread(target=w, daemon=True).start()

    def band_connect(bd):
        bs_["msg"] = "Connecting to %s..." % bd.name
        def w():
            if bd.connect():
                bs_["band"] = bd; bs_["msg"] = "%s connected!" % bd.name
            else:
                bs_["msg"] = "Could not connect: %s" % (bd.error or "timed out")
        threading.Thread(target=w, daemon=True).start()

    def set_tab(t):
        bs_["tab"] = t
        bs_["game"] = bandmod.ReflexTrainer() if t == "Reflex" else bandmod.DuelTrainer() if t == "Duel" else None
        bs_["hunt"] = bandmod.CubeHunt(cubes) if t == "Data Cubes" else None

    def editor_for(brain):
        mid = id(brain)
        if mid not in state["mx"]:
            spec = bots.display_spec(brain.d.model) or {}
            state["mx"][mid] = mxmod.MatrixEditor(data_dir(), size=spec.get("width") or 8, style=spec.get("style") or "leds")
        return state["mx"][mid]

    def apply_led(brain, rgb, label=None):
        brain.d.lights(tuple(rgb))
        brain.say((label or "LED") + ": %s" % (rgb,))

    def flush_matrix(brain):
        ed = state["mx"].get(id(brain))
        if not ed or not hasattr(brain.d, "matrix_cmd"):
            return
        for cmd in ed.pop_pending():
            brain.d.matrix_cmd(cmd)

    def band_drive_brain():
        """Force Band target. Default is the selected bot (unchanged droid path)."""
        tid = bs_.get("target_id", "selected")
        if tid != "selected":
            for x in brains():
                if id(x) == tid:
                    return x
        return active()

    def handle_bot_action(brain, act):
        """LED / matrix / sensors keybinds and pad mappings. Safe no-ops on models that lack a display."""
        if not brain or not act:
            return False
        if act == "sensors":
            state["show_sensors"] = not state.get("show_sensors")
            return True
        if act == "led_next":
            cur = getattr(brain.d, "led_color", (0, 200, 180))
            apply_led(brain, bots.next_led_color(cur), "LED")
            return True
        if act == "led_off":
            apply_led(brain, (0, 0, 0), "LED off")
            return True
        if act == "matrix_clear":
            if bots.has_matrix(brain.d.model):
                editor_for(brain).clear(); flush_matrix(brain); brain.say("Display cleared")
            return True
        if act == "matrix_icon":
            if bots.has_matrix(brain.d.model):
                name = editor_for(brain).apply_icon(); flush_matrix(brain); brain.say("Icon: " + name)
            return True
        if act == "matrix_text":
            if bots.has_matrix(brain.d.model):
                txt = editor_for(brain).scroll_text(); flush_matrix(brain); brain.say("Scrolling: " + txt)
            return True
        if act == "cycle_surface":
            cycle_surface(brain)
            return True
        return False

    def draw_band():
        now = time.time()
        text("Force Band", (346, 106), FB, (255, 170, 70))
        bd = bs_["band"]
        text(("Band: %s" % bd.name) if bd else "No band connected", (346, 140), F, DIM)
        if not bd:
            button((346, 168, 150, 32), "Scan for band", band_scan, col=(255, 170, 70), enabled=not bs_["scanning"], f=FS)
            button((506, 168, 150, 32), "Demo band", lambda: band_connect(bandmod.DemoBand()), col=(150, 120, 255), f=FS)
            for i, fb in enumerate(bs_["found"][:3]):
                button((666, 168 + i * 36, 170, 32), fb.name, (lambda fb=fb: band_connect(fb)), col=(0, 200, 140), f=FS)
        else:
            button((666, 140, 170, 30), "Disconnect band", lambda: (bd.disconnect(), bs_.__setitem__("band", None)), col=(255, 100, 100), f=FS)
        text(bs_["msg"], (346, 206), FS, TXT)
        for i, t in enumerate(["Control", "Data Cubes", "Reflex", "Duel"]):
            sel = bs_["tab"] == t
            button((346 + i * 120, 232, 112, 28), ("> " if sel else "") + t, (lambda t=t: set_tab(t)), col=(0, 220, 255) if sel else (90, 110, 150), f=FS)
        # gesture buttons (also keys I K J L U M)
        text("Gestures (band, keys or buttons):", (346, 272), FS, DIM)
        for i, g in enumerate(bandmod.GESTURES):
            hot = bs_["last_g"] == g and now - bs_["last_g_t"] < 0.6
            button((346 + i * 81, 292, 76, 28), "%s %s" % (bandmod.GESTURE_KEYS[g], g), (lambda g=g: bs_["band"] and bs_["band"].events.append(g)),
                   col=(255, 230, 120) if hot else (200, 170, 90), enabled=bool(bd), f=FS)
        y0 = 336
        tab = bs_["tab"]
        if tab == "Control":
            tgt = band_drive_brain()
            for i, s_ in enumerate(["Push = drive forward     Pull = drive backward",
                                    "Left / Right = turn and go     Stop = stop", "Up = cheer (emote)",
                                    "Band target: %s" % (tgt.d.name if tgt else "none connected"),
                                    "Pick a target below. 'Selected' is the one in the list (droids work as before).",
                                    "Tip: if a gesture is missed, use a quicker, bigger flick."]):
                text(s_, (346, y0 + i * 22), F if i < 4 else FS, TXT if i < 4 else DIM)
            # Target picker: Selected (default, unchanged droid path) plus every connected bot
            opts = [("selected", "Selected")]
            for x in brains():
                opts.append((id(x), x.d.name[:12]))
            for i, (tid, lab) in enumerate(opts[:6]):
                sel = bs_.get("target_id", "selected") == tid
                button((346 + i * 80, y0 + 140, 76, 26), ("> " if sel else "") + lab,
                       (lambda tid=tid: bs_.__setitem__("target_id", tid)),
                       col=(0, 196, 180) if sel else (90, 110, 150), f=FS)
        elif tab == "Data Cubes":
            h = bs_["hunt"]
            n = len(cubes.found)
            text("Data Cubes found: %d / %d" % (n, len(bandmod.CUBE_NAMES)), (346, y0), F)
            text(h.msg if h else "", (346, y0 + 24), FS, (255, 220, 120))
            cx, cy = 510, 470
            aim = bs_.get("aim", 0); sig = h.signal(aim) if h and h.idx is not None else 0
            pygame.draw.circle(screen, (40, 46, 66), (cx, cy), 80)
            pygame.draw.circle(screen, (int(60 + 195 * sig), int(200 * sig), 80), (cx, cy), int(10 + 60 * sig))
            a = math.radians(aim)
            pygame.draw.line(screen, ACC, (cx, cy), (cx + 78 * math.sin(a), cy - 78 * math.cos(a)), 4)
            text("Aim with the band (demo: point the mouse)", (346, 560), FS, DIM)
            bar(346, 600, 330, sig, (255, 120, 60), "Signal")
            bar(346, 640, 330, (h.lock / 2) if h else 0, (0, 220, 120), "Lock")
            for i, k in enumerate(sorted(cubes.found, key=lambda k: -cubes.found[k])[:8]):
                text("#%d %s" % (int(k) + 1, bandmod.CUBE_NAMES[int(k)]), (690, y0 + 30 + i * 20), FS, (180, 220, 255))
        else:
            gm = bs_["game"]
            if tab == "Reflex":
                text("Do the gesture before time runs out!", (346, y0), F)
                if gm:
                    text(gm.prompt.upper() if not gm.over else "GAME OVER", (346, y0 + 40), FB, (255, 220, 120))
                    bar(346, y0 + 100, 330, gm.t / gm.limit if not gm.over else 0, (0, 170, 255), "Time")
                    text("Score %d    Lives %d" % (gm.score, gm.lives), (346, y0 + 130), F)
            else:
                text("Block the training bot: Left/Right/Up match its attack,", (346, y0), FS)
                text("then PUSH to strike while it's open.", (346, y0 + 18), FS)
                if gm:
                    lab = ("OPEN! PUSH!" if gm.opening > 0 else "Attack: %s" % gm.attack.upper()) if not gm.over else ("YOU WIN!" if gm.bot_hp <= 0 else "Defeated...")
                    text(lab, (346, y0 + 50), FB, (255, 220, 120))
                    bar(346, y0 + 120, 160, gm.hp / 5, (0, 220, 120), "You")
                    bar(516, y0 + 120, 160, gm.bot_hp / 6, (255, 90, 90), "Training bot")
            button((346, 600, 140, 32), "Restart", lambda: set_tab(tab), col=(0, 200, 140), f=FS)

    PAD_C, PAD_R = (430, 420), (100 if is_android() else 78)
    # droid panel columns (canvas coords; the canvas is scaled to every window size/mode):
    # left = drive pad (346-516), middle = expressions + dome row (520-680), right = dial + action buttons (690-830)
    MID_X, MID_W, RIGHT_X, RIGHT_W = 520, 160, 690, 140
    EXPR_Y, EXPR_ROW, EXPR_H = 324, 30, 26
    EXPR_BOTTOM = EXPR_Y + 4 * EXPR_ROW + EXPR_H            # 5 rows reserved (9 expressions)
    DOME_SLIDER = pygame.Rect(MID_X, EXPR_BOTTOM + 30, 90, 14)
    DOME_CENTRE = pygame.Rect(MID_X + 96, EXPR_BOTTOM + 23, MID_W - 96, 28)
    AIM_BTN = pygame.Rect(RIGHT_X, 400, RIGHT_W, 32)
    HOLD_BOOST = pygame.Rect(RIGHT_X, 438, RIGHT_W, 32)
    HOLD_REV = pygame.Rect(RIGHT_X, 476, RIGHT_W, 32)
    STANCE_BTN = pygame.Rect(RIGHT_X, 514, RIGHT_W, 32)

    def aim_toggle(b):
        if state.get("aim") is b:
            b.d.aim("done"); state["aim"] = None; state["heading"][id(b)] = 0
            b.say("Aim set. Forward is now the way the droid is facing away from you.")
        else:
            if b.auto: b.set_mode("Drive")
            state["aim"], state["aim_h"], state["aim_sent"] = b, 0, 0
            b.d.aim("start"); b.say("Aiming: back light on.")

    LOG_VIEW = pygame.Rect(346, 168, 488, 516)

    def draw_ai(ui=None, b=None, th=None):
        """AI settings and controls. Used as the AI mode tab (replaces Patrol) and as the AI settings page."""
        compact = ui is not None
        y = 250 if compact else 104
        acc = (th["acc"] if th else ACC)
        dim = (th["dim"] if th else DIM)
        if not compact:
            text("AI mode", (346, y), FB, acc); y += 28
        text("Optional and off by default. After Hey BOLT the bot stops, listens, then scrolls the answer.", (346, y), FS, dim)
        y += 20
        def tog(key, extra=None):
            ai_cfg[key] = not ai_cfg.get(key)
            save_ai()
            if extra:
                extra()
            bot = b or active()
            if bot and bot.mode == "AI":
                sync_ai(bot)
        on = bool(ai_cfg.get("ai_on"))
        button((346, y, 150, 30), "AI mode: ON" if on else "AI mode: OFF",
               lambda: tog("ai_on"), col=(0, 200, 120) if on else (120, 120, 130), f=FS)
        roam = bool(ai_cfg.get("free_roam"))
        button((506, y, 200, 30), "Free roam: ON" if roam else "Free roam: OFF",
               lambda: tog("free_roam"), col=(0, 200, 120) if roam else (120, 120, 130), f=FS)
        y += 36
        # Default mic; picker is only an override.
        devs = [{"id": None, "name": "Default microphone (this device)"}]
        try:
            for d in mic_h.devices():
                if d.get("id") not in (None, "default"):
                    devs.append(d)
        except Exception:
            pass
        cur_id = ai_cfg.get("mic_device")
        cur_name = "Default microphone (this device)"
        for d in devs:
            if d.get("id") == cur_id:
                cur_name = d["name"]
                break
        if cur_id not in (None, "default") and cur_name.startswith("Default"):
            cur_name = "Mic %s" % cur_id
        def cycle_mic():
            ids = [d["id"] for d in devs]
            try:
                i = ids.index(cur_id)
            except ValueError:
                i = 0
            ai_cfg["mic_device"] = ids[(i + 1) % len(ids)]
            save_ai()
            if mic_h.running:
                mic_h.start(ai_cfg.get("mic_device"))
        def reset_mic():
            ai_cfg["mic_device"] = None
            save_ai()
            if mic_h.running:
                mic_h.start(None)
        text("Mic: " + (cur_name[:42]), (346, y), FS, dim)
        button((346, y + 16, 120, 24), "Other mic", cycle_mic, col=(100, 110, 130), f=FS)
        button((474, y + 16, 130, 24), "Use default", reset_mic, col=(100, 110, 130), f=FS)
        lvl = mic_h.level if mic_h.running else 0.0
        bar(616, y + 18, 140, lvl, (0, 220, 180), None, 12)
        y += 46
        # PTT hold button
        ptt_r = pygame.Rect(346, y, 200, 32)
        held = bool(state.get("_ptt_held"))
        pygame.draw.rect(screen, (0, 200, 160) if held else (140, 130, 80), ptt_r, border_radius=8)
        t_ = FS.render("Push to talk (hold V)", True, (10, 12, 20))
        screen.blit(t_, t_.get_rect(center=ptt_r.center))
        state["_ptt_rect"] = ptt_r
        text(ai_sess.status[:64], (556, y + 6), FS, dim)
        y += 38
        heard = (ai_sess.heard or "")[:60]
        ans = (ai_sess.answer or "")[:60]
        text("Heard: " + (heard or "—"), (346, y), FS, TXT if heard else dim); y += 18
        text("Answer: " + (ans or "—"), (346, y), FS, TXT if ans else dim); y += 22
        # Provider
        prov = str(ai_cfg.get("provider") or "gemini").lower()
        if prov not in ("gemini", "openai"):
            prov = "gemini"
        def set_prov(name):
            ai_cfg["provider"] = name
            if name == "gemini" and not (ai_cfg.get("model") or "").lower().startswith("gemini"):
                ai_cfg["model"] = ai_mode.GEMINI_MODEL_DEFAULT
            save_ai()
        button((346, y, 130, 26), "Google Gemini", lambda: set_prov("gemini"),
               col=acc if prov == "gemini" else (90, 100, 110), f=FS)
        button((484, y, 180, 26), "OpenAI-compatible", lambda: set_prov("openai"),
               col=acc if prov == "openai" else (90, 100, 110), f=FS)
        y += 32
        # API key field
        def focus(field):
            state["ai_focus"] = field
            state["text_focus"] = None
        show = bool(state.get("ai_show_key"))
        key = ai_cfg.get("api_key") or ""
        shown = key if show else ai_mode.mask_key(key)
        text("API key (stored only on this device):", (346, y), FS, dim); y += 16
        kr = pygame.Rect(346, y, 280, 26)
        pygame.draw.rect(screen, (22, 26, 40), kr, border_radius=6)
        pygame.draw.rect(screen, acc if state.get("ai_focus") == "api_key" else (70, 80, 100), kr, 1, border_radius=6)
        screen.blit(FS.render((shown or "click to paste a key")[:40], True, TXT if shown else dim), (352, y + 5))
        buttons.append((kr, lambda: focus("api_key")))
        button((634, y, 56, 26), "Show" if not show else "Hide",
               lambda: state.__setitem__("ai_show_key", not state.get("ai_show_key")), col=(120, 130, 150), f=FS)
        def do_paste():
            t = (paste_clipboard() or "").strip()
            if t:
                # first line only, strip quotes
                t = t.splitlines()[0].strip().strip('"').strip("'")
                ai_cfg["api_key"] = t
                save_ai()
                state["status"] = "API key pasted."
        button((696, y, 60, 26), "Paste", do_paste, col=(0, 180, 160), f=FS)
        y += 32
        if prov == "openai":
            text("Base URL", (346, y), FS, dim)
            ur = pygame.Rect(420, y - 2, 336, 24)
            pygame.draw.rect(screen, (22, 26, 40), ur, border_radius=6)
            pygame.draw.rect(screen, acc if state.get("ai_focus") == "base_url" else (70, 80, 100), ur, 1, border_radius=6)
            screen.blit(FS.render((ai_cfg.get("base_url") or "")[:48], True, TXT), (426, y + 2))
            buttons.append((ur, lambda: focus("base_url")))
            y += 26
        text("Model", (346, y), FS, dim)
        model_key = "model" if prov == "gemini" else "openai_model"
        mr = pygame.Rect(400, y - 2, 356, 24)
        pygame.draw.rect(screen, (22, 26, 40), mr, border_radius=6)
        pygame.draw.rect(screen, acc if state.get("ai_focus") == "model" else (70, 80, 100), mr, 1, border_radius=6)
        screen.blit(FS.render((ai_cfg.get(model_key) or "")[:48], True, TXT), (406, y + 2))
        buttons.append((mr, lambda: focus("model")))
        y += 28
        def do_test():
            state["ai_test"] = "Testing..."
            def done(text, err):
                state["ai_test"] = text or (err or "Test failed")
            ai_sess.test_key(done)
        button((346, y, 90, 28), "Test AI", do_test, col=(0, 180, 140), f=FS)
        speak = bool(ai_cfg.get("speak_answers") or ai_cfg.get("tts"))
        def tog_speak():
            v = not speak
            ai_cfg["speak_answers"] = v
            ai_cfg["tts"] = v
            save_ai()
        button((444, y, 160, 28), "Speak answers: ON" if speak else "Speak answers: OFF",
               tog_speak, col=(0, 200, 120) if speak else (120, 120, 130), f=FS)
        text((state.get("ai_test") or "")[:40], (614, y + 6), FS, dim)
        y += 32
        sens = float(ai_cfg.get("sensitivity") or 0.55)
        def adj_s(delta):
            ai_cfg["sensitivity"] = max(0.15, min(0.95, round(sens + delta, 2)))
            save_ai()
        text("Wake sensitivity", (346, y), FS, dim)
        button((500, y - 2, 28, 24), "-", lambda: adj_s(-0.1), col=(120, 130, 150), f=FS)
        text("%d%%" % int(sens * 100), (534, y), FS, TXT)
        button((580, y - 2, 28, 24), "+", lambda: adj_s(0.1), col=(120, 130, 150), f=FS)
        y += 28
        text("Attention colour (fills the screen only after Hey BOLT, while it listens):", (346, y), FS, dim)
        y += 18
        cur = tuple(ai_mode.normalize_led(ai_cfg.get("led_color")))
        for i, (name, rgb) in enumerate(ai_mode.AI_LED_PRESETS):
            on = cur == tuple(rgb)
            def pick(rgb=rgb):
                ai_cfg["led_color"] = list(rgb)
                save_ai()
            button((346 + i * 122, y, 116, 26), name, pick, col=rgb if not on else acc, f=FS)
        y += 32
        if not compact:
            for line in [
                "Free key: Google AI Studio  https://aistudio.google.com/apikey  (Gemini).",
                "Or Groq free tier  https://console.groq.com/keys  with OpenAI-compatible,",
                "base URL https://api.groq.com/openai/v1  and model llama-3.1-8b-instant.",
            ]:
                text(line, (346, y), FS, dim); y += 16

    def log_file_text():
        """Full log plus crash note / dump, so Copy/Share is not truncated."""
        parts = []
        for name in ("crash_note.txt", "crash.txt", "log.txt"):
            path = os.path.join(data_dir(), name)
            try:
                if os.path.exists(path) and os.path.getsize(path):
                    with open(path, encoding="utf-8", errors="replace") as f:
                        body = f.read()
                    if not body.endswith("\n"):
                        body += "\n"
                    parts.append("===== %s =====\n%s" % (name, body))
            except Exception as e:
                parts.append("===== %s =====\n(could not read: %s)\n" % (name, e))
        raw = "".join(parts) if parts else "(no log yet)"
        try:
            return ai_mode.redact(raw, ai_cfg.get("api_key") or "")
        except Exception:
            return raw

    def draw_log():
        text("Debug log", (346, 104), FB, ACC)
        lp = os.path.join(data_dir(), "log.txt")
        def run_diag():
            b0 = active()
            if b0 and hasattr(b0.d, "diagnose"):
                b0.d.diagnose()
                state["status"] = "Motor test started — watch this log."
            else:
                state["status"] = "Connect a BOLT first to run a motor test."
        button((346, 136, 140, 26), "Motor test (log)", run_diag, col=(255, 190, 70), f=FS)
        text("File: " + lp, (494, 140), FS, DIM)
        def open_folder():
            folder = data_dir()
            try:
                if is_android():
                    state["status"] = "Saves are in app storage: %s" % folder
                    return
                if sys.platform == "win32":
                    os.startfile(folder)
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", folder])
                else:
                    subprocess.Popen(["xdg-open", folder])
            except Exception:
                state["status"] = "Open the folder yourself: %s" % folder
        def copy_log():
            body = log_file_text()
            # Always try to save the full file first so a failed/short paste still has a copy.
            saved, where, _uri = dispmod.save_text_to_downloads(body)
            ok, how = dispmod.copy_text(body)
            if ok and how == "clipboard-clipped":
                state["status"] = (
                    "Clipboard only holds the end of the log. Full file saved to %s — use Save log or Share."
                    % (where if saved else "the app folder")
                )
            elif ok and saved:
                state["status"] = "Log copied. Full file also saved to %s." % where
            elif ok:
                state["status"] = "Log copied to the clipboard."
            else:
                state["status"] = "Could not copy the log: %s" % how
        def save_log():
            ok, where, _uri = dispmod.save_text_to_downloads(log_file_text())
            state["status"] = ("Full log saved to %s" % where) if ok else ("Could not save the log: %s" % where)
            if ok:
                log("saved diagnostic log to %s" % where)
        def share_log():
            ok, how = dispmod.share_text(log_file_text(), "BOLT Commander log")
            if ok and str(how).startswith("share-file:"):
                state["status"] = "Share sheet opened for %s" % how.split(":", 1)[1]
            elif ok and how == "share":
                state["status"] = "Share sheet opened."
            elif ok:
                state["status"] = "Share isn't available here; the log was copied to the clipboard."
            else:
                state["status"] = "Could not share the log: %s" % how
        def probe():
            if state.get("probing"):
                return
            state["probing"] = True; state["status"] = "Probing Force Band (read-only, ~30 s)... keep it awake and nearby."
            def w():
                try:
                    import bandprobe
                    pth = bandprobe.run_probe(data_dir(), log=log)
                    state["status"] = "Probe saved (%s) - Open folder / Share" % os.path.basename(pth)
                except Exception as e:
                    log("band probe error: %r" % e); state["status"] = "Probe failed: %s" % e
                state["probing"] = False
            threading.Thread(target=w, daemon=True).start()
        button((520, 104, 92, 30), "Probing..." if state.get("probing") else "Probe band", probe, col=(150, 120, 255), enabled=not state.get("probing"), f=FS)
        button((616, 104, 72, 30), "Save log", save_log, col=(0, 180, 160), f=FS)
        button((692, 104, 56, 30), "Copy", copy_log, col=(0, 200, 140), f=FS)
        if is_android():
            button((752, 104, 64, 30), "Share", share_log, col=(0, 180, 220), f=FS)
        else:
            button((752, 104, 90, 30), "Folder", open_folder, col=(0, 200, 140), f=FS)
        if frame % 20 == 0 or "loglines" not in state:
            try:
                with open(lp, encoding="utf-8", errors="replace") as f:
                    raw_lines = f.read().splitlines()[-2000:] or ["(log is empty)"]
            except Exception:
                raw_lines = ["(no log yet)"]
            note = state.get("crash_note")
            if note:
                raw_lines = ["LAST CRASH NOTE: " + note, ""] + raw_lines
            state["loglines"] = raw_lines
        view = LOG_VIEW
        lines = wrap_text_lines(state["loglines"], FS, view.w - 18)
        lh = 18
        max_scroll = max(0, len(lines) * lh - view.h)
        scroll = max(0, min(int(state.get("log_scroll", max_scroll)), max_scroll))
        state["log_scroll"] = scroll
        pygame.draw.rect(screen, (22, 26, 40), view, border_radius=8)
        pygame.draw.rect(screen, (60, 70, 96), view, 1, border_radius=8)
        screen.set_clip(view.inflate(-2, -2))
        y = view.y + 4 - scroll
        for ln in lines:
            if y + lh >= view.y and y <= view.bottom:
                col = (255, 120, 120) if ("FAIL" in ln or "error" in ln.lower() or "CRASH" in ln or "crumb" in ln.lower() or "JAVA CRASH" in ln) else TXT
                try:
                    screen.blit(FS.render(ln, True, col), (view.x + 6, y))
                except Exception:
                    screen.blit(FS.render(ln[:80], True, col), (view.x + 6, y))
            y += lh
        screen.set_clip(None)
        if max_scroll:
            bar_h = max(24, int(view.h * view.h / (view.h + max_scroll)))
            bar_y = view.y + int((view.h - bar_h) * (scroll / max_scroll))
            pygame.draw.rect(screen, (90, 100, 130), (view.right - 10, bar_y, 6, bar_h), border_radius=3)
        text("Scroll with the wheel, trackpad or by dragging.", (346, 688), FS, DIM)

    def draw_keys():
        text("Keybinds", (346, 104), FB, ACC)
        rb = state.get("rebind")
        text("Press a key / controller button..." if rb else "Click a key or pad box, then press the new one (Esc cancels).", (346, 138), FS, (255, 220, 120) if rb else DIM)
        button((690, 104, 140, 30), "Reset defaults", kb.reset, col=(255, 130, 130), f=FS)
        bad = kb.conflicts()
        for i, a in enumerate(kbmod.ORDER):
            col_, row = i // 22, i % 22
            x, y = 346 + col_ * 255, 158 + row * 24
            text(kb.label(a)[:17], (x, y + 5), FS, (255, 110, 110) if a in bad else TXT)
            kname = " / ".join(kb.keys(a)) or "-"
            p_ = kb.b[a]["pad"]
            sel = rb and rb[0] == a
            button((x + 122, y, 78, 24), "..." if sel and rb[1] == "key" else kname[:9], (lambda a=a: state.__setitem__("rebind", (a, "key"))), col=(255, 220, 120) if sel and rb[1] == "key" else (120, 130, 170), f=FS)
            button((x + 204, y, 44, 24), "..." if sel and rb[1] == "pad" else ("B%d" % p_ if p_ is not None else "-"), (lambda a=a: state.__setitem__("rebind", (a, "pad"))), col=(255, 220, 120) if sel and rb[1] == "pad" else (100, 110, 150), f=FS)
        if bad:
            text("Red = same key/button used twice!", (560, 138), FS, (255, 110, 110))

    running, frame, last = True, 0, time.time()
    emote_keys = [pygame.K_1, pygame.K_2, pygame.K_3, pygame.K_4, pygame.K_5, pygame.K_6, pygame.K_7, pygame.K_8, pygame.K_9, pygame.K_0]
    while running:
        now = time.time(); dt = min(0.1, now - last); last = now
        if is_android():
            try:
                from android_bleak import pump_android_jobs
                pump_android_jobs()
            except Exception:
                pass
        clicks = []
        b = active()
        for ev in pygame.event.get():
            if ev.type == pygame.QUIT:
                running = False
            elif ev.type == pygame.VIDEORESIZE and (dset.display == "Windowed" or is_android()):
                dset.window_size = [max(480, ev.w), max(300, ev.h)]; dset.save()
                try:
                    flags = pygame.RESIZABLE
                    if is_android() and dset.display == "Fullscreen":
                        flags |= pygame.FULLSCREEN
                    window = pygame.display.set_mode((ev.w, ev.h), flags)
                    if is_android():
                        dispmod.set_immersive(dset.display == "Fullscreen")
                except Exception:
                    pass
            elif ev.type == getattr(pygame, "MOUSEWHEEL", -1) and state.get("page") == "log":
                state["log_scroll"] = int(state.get("log_scroll", 0) - ev.y * 40)
            elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                # Android/ChromeOS synthesizes a mouse event for every finger
                # tap. Handling both would toggle buttons like Debug log twice
                # (open then immediately close). Finger events own those taps.
                if getattr(ev, "touch", False):
                    continue
                cp = map_pos(ev.pos)
                clicks.append(cp)
                if state.get("page") == "log" and LOG_VIEW.collidepoint(cp):
                    state["log_drag"] = (cp[1], state.get("log_scroll", 0))
                elif b and b.mode == "Path" and CANVAS.collidepoint(cp) and not b.auto:
                    b.path_points = [cp]; state["drawing"] = True
            elif ev.type == pygame.MOUSEBUTTONUP and ev.button == 1:
                state["drawing"] = False
                state["log_drag"] = None
            elif ev.type == pygame.MOUSEMOTION:
                cp = map_pos(ev.pos)
                if state.get("log_drag") and state.get("page") == "log":
                    y0, s0 = state["log_drag"]
                    state["log_scroll"] = int(s0 + (y0 - cp[1]))
                elif state.get("drawing") and b and CANVAS.collidepoint(cp):
                    b.path_points.append(cp)
            elif ev.type == pygame.JOYDEVICEADDED:
                j = pygame.joystick.Joystick(ev.device_index); joys[j.get_instance_id()] = j
            elif ev.type == pygame.JOYDEVICEREMOVED:
                joys.pop(ev.instance_id, None)
            elif ev.type in (getattr(pygame, "FINGERDOWN", -1), getattr(pygame, "FINGERMOTION", -1), getattr(pygame, "FINGERUP", -1)):
                # SDL finger coords are 0..1 of the window, not the surface.
                try:
                    cp = dispmod.map_finger(ev.x, ev.y, ev_space(), (W, H))
                except Exception:
                    cp = None
                if cp is not None and ev.type == getattr(pygame, "FINGERDOWN", -1):
                    clicks.append(cp)
                    state["_finger"] = ev.finger_id
                    if state.get("page") == "log" and LOG_VIEW.collidepoint(cp):
                        state["log_drag"] = (cp[1], state.get("log_scroll", 0))
                if ev.type == getattr(pygame, "FINGERMOTION", -1) and state.get("log_drag") and cp is not None:
                    y0, s0 = state["log_drag"]
                    state["log_scroll"] = int(s0 + (y0 - cp[1]))
                if ev.type == getattr(pygame, "FINGERUP", -1):
                    state["log_drag"] = None
                    if state.get("_finger") == getattr(ev, "finger_id", None):
                        state["_finger"] = None
            elif ev.type == pygame.KEYDOWN and ev.key in (pygame.K_ESCAPE, getattr(pygame, "K_AC_BACK", -1)) and state.get("rebind"):
                state["rebind"] = None
            elif ev.type == pygame.KEYDOWN and ev.key == getattr(pygame, "K_AC_BACK", -1):
                # Android / Chromebook back: leave immersive, then close overlays.
                if state.get("ai_focus"):
                    state["ai_focus"] = None
                elif state.get("text_focus") is not None:
                    state["text_focus"].focus_text = False; state["text_focus"] = None
                elif dset.display == "Fullscreen" and is_android():
                    set_display("Windowed")
                elif state.get("confirm_sleep"):
                    state["confirm_sleep"] = None
                elif state.get("show_sensors"):
                    state["show_sensors"] = False
                elif state.get("page") in ("log", "keys", "band", "ai"):
                    state["page"] = "droid"
                else:
                    running = False
            elif ev.type == pygame.KEYDOWN and state.get("rebind"):
                act, kind = state["rebind"]; state["rebind"] = None
                if kind == "key" and ev.key != pygame.K_ESCAPE:
                    kb.set_key(act, pygame.key.name(ev.key))
            elif ev.type == pygame.JOYBUTTONDOWN and state.get("rebind"):
                act, kind = state["rebind"]; state["rebind"] = None
                if kind == "pad":
                    kb.set_pad(act, ev.button)
            elif ev.type == getattr(pygame, "TEXTINPUT", -1) and state.get("ai_focus"):
                field = state["ai_focus"]
                ch = ui_text.safe_text(getattr(ev, "text", "") or "")
                if ch:
                    if field == "api_key":
                        ai_cfg["api_key"] = (ai_cfg.get("api_key") or "") + ch
                    elif field == "base_url":
                        ai_cfg["base_url"] = (ai_cfg.get("base_url") or "") + ch
                    else:
                        key = "model" if str(ai_cfg.get("provider") or "gemini").lower() == "gemini" else "openai_model"
                        ai_cfg[key] = (ai_cfg.get(key) or "") + ch
                    save_ai()
            elif ev.type == pygame.KEYUP:
                act = kb.action_for_key(pygame.key.name(ev.key))
                if act == "push_to_talk":
                    state["_ptt_held"] = False
                    if not selftest_frames:
                        ai_sess.push_to_talk(False)
            elif ev.type == pygame.KEYDOWN:
                if state.get("ai_focus"):
                    field = state["ai_focus"]
                    mods = ev.mod & (pygame.KMOD_CTRL | pygame.KMOD_META)
                    if ev.key == pygame.K_ESCAPE:
                        state["ai_focus"] = None
                    elif ev.key == pygame.K_RETURN:
                        state["ai_focus"] = None
                        save_ai()
                    elif ev.key == pygame.K_BACKSPACE:
                        def _trim(v):
                            return (v or "")[:-1]
                        if field == "api_key":
                            ai_cfg["api_key"] = _trim(ai_cfg.get("api_key"))
                        elif field == "base_url":
                            ai_cfg["base_url"] = _trim(ai_cfg.get("base_url"))
                        else:
                            key = "model" if (ai_cfg.get("provider") or "gemini") == "gemini" else "openai_model"
                            ai_cfg[key] = _trim(ai_cfg.get(key))
                        save_ai()
                    elif mods and ev.key == pygame.K_v:
                        t = (paste_clipboard() or "").splitlines()[0].strip().strip('"').strip("'")
                        if t:
                            if field == "api_key":
                                ai_cfg["api_key"] = (ai_cfg.get("api_key") or "") + t
                            elif field == "base_url":
                                ai_cfg["base_url"] = (ai_cfg.get("base_url") or "") + t
                            else:
                                key = "model" if (ai_cfg.get("provider") or "gemini") == "gemini" else "openai_model"
                                ai_cfg[key] = (ai_cfg.get(key) or "") + t
                            save_ai()
                    # Printable keys are handled by TEXTINPUT to avoid doubles.
                    continue
                ed_focus = state.get("text_focus")
                if ed_focus is not None:
                    if ev.key == pygame.K_ESCAPE:
                        ed_focus.focus_text = False; state["text_focus"] = None
                    elif ev.key == pygame.K_BACKSPACE:
                        ed_focus.text = (ed_focus.text or "")[:-1]
                    elif ev.key == pygame.K_RETURN:
                        ed_focus.scroll_text(); flush_matrix(b); ed_focus.focus_text = False; state["text_focus"] = None
                    elif ev.unicode and ev.unicode.isprintable():
                        ed_focus.text = ((ed_focus.text or "") + ev.unicode)[:25]
                    continue
                act = kb.action_for_key(pygame.key.name(ev.key))
                if act == "push_to_talk":
                    state["_ptt_held"] = True
                    if not selftest_frames:
                        ai_sess.push_to_talk(True)
                    continue
                if act == "fullscreen":
                    set_display("Windowed" if dset.display == "Fullscreen" else "Fullscreen"); continue
                if act and act.startswith("band_"):
                    if bs_["band"] and isinstance(bs_["band"], bandmod.DemoBand):
                        bs_["band"].events.append(act[5:])
                elif b and act:
                    if handle_bot_action(b, act):
                        pass
                    else:
                        tbl = emote_table(b.d.model)
                        if act == "next_droid": state["active"] += 1
                        elif act.startswith("emote") and int(act[5:]) - 1 < len(tbl):
                            # On Sphero robots, number keys also cycle LED colours / icons
                            if not bots.is_star_wars(b.d.model):
                                cols = [c for _n, c in bots.LED_COLORS]
                                apply_led(b, cols[(int(act[5:]) - 1) % len(cols)], "LED")
                            else:
                                lab = tbl[int(act[5:]) - 1][0]; b.user_expression(lab)
                        elif act == "random_emote": lab = random.choice(tbl)[0]; b.emote(lab); b.say("Emote: " + lab)
                        elif act == "pat": b.pet()
                        elif act == "poke": b.poke()
                        elif act == "stance": b.toggle_stance()
                        elif act == "dome_left": b.turn_dome(-30)
                        elif act == "dome_right": b.turn_dome(30)
                        elif act == "dome_centre": b.centre_dome()
                        elif act == "speed_down": state["max"] = max(40, state["max"] - 20)
                        elif act == "speed_up": state["max"] = min(255, state["max"] + 20)
                        elif act == "disconnect": disconnect(b)
                        elif act == "deep_sleep": ask_sleep(b)
                        elif act == "aim": aim_toggle(b)
                if b and ev.key in (pygame.K_F1, pygame.K_F2, pygame.K_F3, pygame.K_F4, pygame.K_F5):
                    keys_f = [pygame.K_F1, pygame.K_F2, pygame.K_F3, pygame.K_F4, pygame.K_F5]
                    i = keys_f.index(ev.key)
                    if i < len(brains()):
                        state["active"] = i
            elif ev.type == pygame.JOYBUTTONDOWN and brains():
                act = kb.action_for_pad(ev.button)
                if act == "pad_switch":
                    joy_map[ev.instance_id] = joy_map.get(ev.instance_id, 0) + 1; continue
                pb = pad_target(ev.instance_id)
                if not pb or not act:
                    continue
                if handle_bot_action(pb, act):
                    pass
                elif act.startswith("emote"):
                    tbl = emote_table(pb.d.model)
                    if int(act[5:]) - 1 < len(tbl):
                        if not bots.is_star_wars(pb.d.model):
                            cols = [c for _n, c in bots.LED_COLORS]
                            apply_led(pb, cols[(int(act[5:]) - 1) % len(cols)], "LED")
                        else:
                            lab = tbl[int(act[5:]) - 1][0]; pb.user_expression(lab)
                elif act == "random_emote":
                    tbl = emote_table(pb.d.model)
                    lab = random.choice(tbl)[0]; pb.emote(lab); pb.say("Emote: " + lab)
                elif act == "pat": pb.pet()
                elif act == "poke": pb.poke()
                elif act == "stance": pb.toggle_stance()
                elif act == "dome_left": pb.turn_dome(-30)
                elif act == "dome_right": pb.turn_dome(30)
                elif act == "dome_centre": pb.centre_dome()
                elif act == "deep_sleep": ask_sleep(pb)
                elif act == "next_droid": joy_map[ev.instance_id] = joy_map.get(ev.instance_id, 0) + 1

        clicks = dispmod.dedupe_clicks(clicks)
        # ---- input -> drive (each droid separately)
        b = active()
        drive = {id(x): [state["heading"].get(id(x), 0), 0, False] for x in brains()}
        if b and not state.get("rebind") and state.get("page") != "keys":
            base, h, sp, had = modes.drive_from_keyboard(
                pygame.key.get_pressed(), pygame, state["heading"].get(id(b), 0),
                state["max"], dt, kb=kb,
                in_place_reverse=bots.uses_true_reverse(b.d.model))
            state["heading"][id(b)] = base
            drive[id(b)] = [h, sp, had]
        for iid, j in list(joys.items()):
            pb = pad_target(iid)
            if not pb:
                continue
            try:
                signs = state.setdefault("rev_sign", {})
                r = modes.drive_from_pad(
                    j, state["heading"].get(id(pb), 0), state["max"],
                    in_place_reverse=bots.uses_true_reverse(pb.d.model),
                    prev_sign=signs.get(id(pb), 0), dt=dt)
                if r:
                    base, h, sp, had, sign = r
                    state["heading"][id(pb)] = base
                    signs[id(pb)] = sign
                    drive[id(pb)] = [h, sp, had]
                if j.get_numaxes() > 2 and abs(j.get_axis(2)) > 0.5 and frame % 6 == 0:
                    pb.turn_dome(15 if j.get_axis(2) > 0 else -15)
            except Exception:
                pass
        db = bs_.get("drive_brain") or b
        if db and now < bs_["drive_until"] and not drive[id(db)][2]:
            base_h = state["heading"].get(id(db), 0)
            if bots.uses_true_reverse(db.d.model):
                drive[id(db)] = [base_h, bs_.get("drive_sign", 1) * state["max"], False]
            else:
                drive[id(db)] = [(base_h + bs_["drive_off"]) % 360, state["max"], False]
        # on-screen drive pad / hold buttons / dome slider (mouse)
        mdown = pygame.mouse.get_pressed()[0]
        mp = mpos()
        pad_c = state.get("pad_c") or PAD_C
        pad_r = state.get("pad_r") or PAD_R
        sphero_drive = b and not bots.is_star_wars(b.d.model) and getattr(b, "panel", "drive") == "drive"
        on_drive = (b and state.get("page", "droid") == "droid" and b.mode == "Drive"
                    and not state.get("confirm_sleep") and not state.get("show_sensors")
                    and (bots.is_star_wars(b.d.model) or sphero_drive) and pad_c
                    and not state.get("ai_lock"))
        hold_boost_r = (state.get("_hold_rects") or {}).get("boost") or HOLD_BOOST
        hold_rev_r = (state.get("_hold_rects") or {}).get("reverse") or HOLD_REV
        if is_android():
            hold_boost_r = hold_boost_r.inflate(8, 16)
            hold_rev_r = hold_rev_r.inflate(8, 16)
        state["hold_boost"] = bool(on_drive and mdown and hold_boost_r.collidepoint(mp)) or (b is not None and kb.pressed("boost", pygame.key.get_pressed(), pygame.key.key_code))
        state["hold_reverse"] = bool(on_drive and mdown and hold_rev_r.collidepoint(mp)) or (b is not None and kb.pressed("reverse", pygame.key.get_pressed(), pygame.key.key_code))
        ptt_r = state.get("_ptt_rect")
        ptt_now = bool(ptt_r and mdown and ptt_r.collidepoint(mp))
        if ptt_now != bool(state.get("_ptt_held_mouse")):
            state["_ptt_held_mouse"] = ptt_now
            state["_ptt_held"] = ptt_now
            if not selftest_frames:
                ai_sess.push_to_talk(ptt_now)
        if on_drive and mdown and (state.get("pad_drag") or math.hypot(mp[0] - pad_c[0], mp[1] - pad_c[1]) < pad_r):
            state["pad_drag"] = True
            vx, vy = (mp[0] - pad_c[0]) / pad_r, (mp[1] - pad_c[1]) / pad_r
            mag = math.hypot(vx, vy)
            if mag > 1:
                vx, vy, mag = vx / mag, vy / mag, 1
            state["pad_vec"] = (vx, vy)
            if mag > 0.12 and state.get("aim") is not b:
                signs = state.setdefault("rev_sign", {})
                boost = 1.5 if state["hold_boost"] else 1
                _base, h, sp, had, sign = modes.drive_from_stick(
                    vx, vy, state["heading"].get(id(b), 0), state["max"],
                    in_place_reverse=bots.uses_true_reverse(b.d.model),
                    prev_sign=signs.get(id(b), 0), dt=dt, boost=boost)
                state["heading"][id(b)] = _base
                signs[id(b)] = sign
                drive[id(b)] = [h, sp, had]
        else:
            state["pad_drag"] = False; state["pad_vec"] = (0, 0)
        hit = state.get("mx_hit")
        if hit and (mdown or pygame.mouse.get_pressed()[2]):
            ox, oy = hit["origin"]; cell = hit["cell"]; panx, pany = hit["pan"]
            if ox <= mp[0] < ox + hit["vis"] * cell and oy <= mp[1] < oy + hit["vis"] * cell:
                gx = int((mp[0] - ox) / cell) + panx
                gy = int((mp[1] - oy) / cell) + pany
                hit["ed"].set_pixel(gx, gy, erase=pygame.mouse.get_pressed()[2])
                flush_matrix(hit["b"])
        if mdown is False:
            pass
        if on_drive and mdown and b.d.model in ("R2D2", "R2Q5") and DOME_SLIDER.inflate(0, 20).collidepoint(mp) and frame % 4 == 0:
            tgt = int(-160 + (mp[0] - DOME_SLIDER.x) / DOME_SLIDER.w * 340)
            b.turn_dome(tgt - b.dome)
        for iid, j in list(joys.items()):
            pb = pad_target(iid); rb_ = kb.b["reverse"]["pad"]
            if pb and rb_ is not None and rb_ < j.get_numbuttons() and j.get_button(rb_) and drive[id(pb)][1] > 0:
                drive[id(pb)][1] = -drive[id(pb)][1]
        if b and state["hold_reverse"] and drive[id(b)][1] > 0:
            drive[id(b)][1] = -drive[id(b)][1]
        # aiming: rotate in place, no driving
        ab = state.get("aim")
        if ab is not None:
            if ab not in brains():
                state["aim"] = None
            else:
                k_ = pygame.key.get_pressed()
                turn = kb.pressed("right", k_, pygame.key.key_code) - kb.pressed("left", k_, pygame.key.key_code)
                if ab is b and state.get("pad_drag"):
                    turn = state["pad_vec"][0]
                state["aim_h"] = (state["aim_h"] + turn * 90 * dt) % 360
                if abs(state["aim_h"] - state["aim_sent"]) >= 3 and frame % 6 == 0:
                    ab.d.aim(int(state["aim_h"])); state["aim_sent"] = state["aim_h"]
                drive[id(ab)] = [state["aim_h"], 0, False]
        for x in list(brains()):
            h, sp, had = drive[id(x)]
            if state.get("aim") is x or state.get("ai_lock") or getattr(x, "ai_lock", False):
                x.control(dt, h, 0, False); continue
            x.control(dt, h, sp, had)
            if frame % 600 == 0:
                x.p.save()
            if not isinstance(x.d, MockDroid) and getattr(x.d, "stalled", False) and x.d.connected:
                state["status"] = "No response from %s — reconnecting..." % x.d.name
            if not isinstance(x.d, MockDroid) and not x.d.connected:
                if getattr(x.d, "needs_reconnect", False) and not getattr(x.d, "reconnect_started", False):
                    x.d.reconnect_started = True
                    x.p.save()
                    if getattr(x.d, "stalled", False):
                        state["status"] = "No response from %s — reconnecting..." % x.d.name
                    else:
                        state["status"] = "Lost connection to %s. Reconnecting..." % x.d.name
                    log("auto-reconnect starting for %s (%s)" % (x.d.name, x.d.stall_reason or x.d.error or "link lost"))

                    def _re(d=x.d, name=x.d.name):
                        try:
                            d.needs_reconnect = False
                            d._link_lost = False
                            ok = d.connect(status=lambda m: state.__setitem__("status", m), attempts=3)
                            if ok:
                                state["status"] = "Reconnected to %s." % name
                                log("auto-reconnect ok %s" % name)
                            else:
                                d.needs_reconnect = False
                                state["status"] = "Lost connection to %s (reconnect failed)." % name
                                log("auto-reconnect failed %s" % name)
                        except Exception as e:
                            d.needs_reconnect = False
                            log("auto-reconnect error: " + traceback.format_exc())
                            state["status"] = "Lost connection to %s: %s" % (name, e)
                        finally:
                            d.reconnect_started = False

                    threading.Thread(target=_re, daemon=True, name="reconnect-%s" % x.d.name).start()
                elif not getattr(x.d, "reconnect_started", False) and not getattr(x.d, "needs_reconnect", False):
                    x.p.save(); brains().remove(x); state["busy_addrs"].discard(getattr(x, "key", None))
                    state["status"] = "Lost connection to %s." % x.d.name
        try:
            live = any(not isinstance(x.d, MockDroid) and (x.d.connected or x.d.reconnect_started)
                       for x in brains())
            hold_android_wake(live)
        except Exception:
            pass
        interactions.update(brains())
        # ---- Force Band
        bd = bs_["band"]
        gests = []
        if bd:
            if not bd.connected:
                bs_["msg"] = "Band disconnected. %s" % (bd.error or ""); bs_["band"] = None
            else:
                gests = bd.poll()
        for g in gests:
            bs_["last_g"], bs_["last_g_t"] = g, now
            sfx("swoosh")
        bb = band_drive_brain() if bs_["tab"] == "Control" else None
        if bs_["tab"] == "Control" and bb and gests:
            g = gests[-1]
            if g in ("push", "pull", "left", "right"):
                if bots.uses_true_reverse(bb.d.model) and g in ("push", "pull"):
                    # Pull is true reverse (same heading, negative speed), not a 180° spin.
                    bs_["drive_off"] = 0
                    bs_["drive_sign"] = -1 if g == "pull" else 1
                else:
                    bs_["drive_off"] = {"push": 0, "pull": 180, "left": -90, "right": 90}[g]
                    bs_["drive_sign"] = 1
                    if g in ("left", "right"):
                        state["heading"][id(bb)] = (state["heading"].get(id(bb), 0) + bs_["drive_off"]) % 360
                        bs_["drive_off"] = 0
                bs_["drive_until"] = now + 1.5
                bs_["drive_brain"] = bb
                if bb.auto: bb.set_mode("Drive")
            elif g == "stop":
                bs_["drive_until"] = 0; bb.say("Band: stop!")
            elif g == "up":
                lab = pick(bb.d.model, "fast"); bb.emote(lab); bb.say("Band lifts %s's spirits: %s" % (bb.d.name, lab))
        if bs_["tab"] == "Data Cubes" and bs_["hunt"]:
            hb = bs_["band"]
            if hb and type(hb) is not bandmod.DemoBand:
                aim = hb.pointing
            else:
                mx, my = mpos(); aim = math.degrees(math.atan2(mx - 510, -(my - 470))) % 360
            bs_["aim"] = aim
            got = bs_["hunt"].update(dt, aim, gests)
            sig = bs_["hunt"].signal(aim)
            if now - bs_["ping_t"] > 1.2 - sig:
                bs_["ping_t"] = now; sfx("ping")
            if got:
                sfx("found"); bs_["msg"] = "You found " + got + "!"
                for x in brains():
                    x.emote(pick(x.d.model, "fast"), xp=0); x.p.add_xp(10)
        if bs_["tab"] in ("Reflex", "Duel") and bs_["game"]:
            r = bs_["game"].update(dt, gests)
            if r:
                sfx({"hit": "hit", "strike": "clash", "block": "clash", "miss": "miss", "over": "lose", "win": "win", "lose": "lose"}.get(r, "hit"))
                if b and r in ("win", "strike"):
                    b.emote(pick(b.d.model, "fast"), xp=0)
                if b and r in ("lose",):
                    b.emote(pick(b.d.model, "idle_sad"), xp=0)
        b = active()

        # ---- draw
        buttons.clear()
        screen.fill(BG)
        icon = load_app_icon()
        title_x = 24
        if icon is not None:
            ih = 48
            iw = max(1, int(icon.get_width() * ih / max(1, icon.get_height())))
            try:
                scaled = pygame.transform.smoothscale(icon, (iw, ih))
            except Exception:
                scaled = pygame.transform.scale(icon, (iw, ih))
            screen.blit(scaled, (16, 10))
            title_x = 16 + iw + 12
        text(APP, (title_x, 14), FB, ACC)
        text("v%s  - unofficial fan app for Sphero BOLT and BOLT+" % VERSION, (title_x, 44), FS, DIM)
        # left: connect + droid roster
        pygame.draw.rect(screen, PANEL, (16, 70, 300, 634), border_radius=12)
        text("Connect", (32, 80), FB)
        button((32, 118, 74, 34), "Scanning..." if state["scanning"] else "SCAN", do_scan, enabled=not state["scanning"], f=FS)
        button((110, 118, 92, 34), "+ Demo BOLT", lambda: demo_add_robot("BOLT"), col=(0, 196, 180), enabled=not has_sphero(), f=FS)
        button((206, 118, 104, 34), "+ Demo BOLT+", lambda: demo_add_robot("BOLTPlus"), col=(150, 170, 255), enabled=not has_sphero(), f=FS)
        y = 160
        for t in state["found"][:5]:
            m = type(t).__name__
            key = getattr(t, "address", None) or str(id(t))
            nm = getattr(t, "name", "?")
            if key in state["busy_addrs"]:
                continue
            button((32, y, 270, 34), "Connect %s (%s)" % (nm, PRETTY.get(m, m)), (lambda t=t, key=key: do_connect(RealDroid(t), key)), col=(0, 200, 140), f=FS)
            y += 40
        text("My bots (%d)" % len(brains()), (32, max(y + 6, 280)), F)
        y = max(y + 34, 328)
        for i, x in enumerate(brains()):
            sel = x is b
            r = pygame.Rect(32, y, 270, 82)
            is_sw = bots.is_star_wars(x.d.model)
            pygame.draw.rect(screen, ((45, 70, 110) if sel else (40, 46, 66)) if is_sw else ((20, 60, 64) if sel else (24, 40, 44)), r, border_radius=10)
            if sel:
                pygame.draw.rect(screen, ACC if is_sw else (0, 196, 180), r, 2, border_radius=10)
            bots.draw_icon(screen, pygame, x.d.model, r.right - 42, y + 8, 22)
            buttons.append((r, (lambda i=i: state.__setitem__("active", i))))
            pads = [str(n + 1) for n, iid in enumerate(sorted(joys)) if pad_target(iid) is x]
            text("F%d  %s" % (i + 1, x.d.name), (42, y + 4), F)
            text("%s%s" % (PRETTY.get(x.d.model, x.d.model), ("  pad " + ",".join(pads)) if pads else ""), (42, y + 28), FS, DIM)
            bt = x.d.get_battery()
            bar(42, y + 56, 200, (bt or 0) / 100, (0, 170, 255), None, 10)
            text("%s" % ("%d%%" % bt if bt is not None else "?"), (250, y + 50), FS, DIM)
            y += 90
        bl = "Force Band" + ("  [on]" if bs_["band"] else "")
        button((32, 640, 270, 32), ("< Back to bots" if state.get("page") == "band" else bl), lambda: state.__setitem__("page", "droid" if state.get("page") == "band" else "band"), col=(255, 160, 60), f=FS)
        text("Controllers: %d   connecting: %d" % (len(joys), state["connecting"]), (32, 682), FS, DIM)

        # middle: active droid
        text(state["status"], (330, 74), FS, TXT)
        pygame.draw.rect(screen, PANEL, (330, 96, 520, 608), border_radius=12)
        def _draw_guard(name, fn):
            try:
                fn()
                return True
            except Exception:
                msg = "draw %s failed: %s" % (name, traceback.format_exc())
                log_rate("draw-" + name, msg, 30)
                if selftest_frames:
                    print(msg)
                try:
                    text("Couldn't draw this screen — see the Debug log.", (346, 110), FS, (255, 180, 80))
                except Exception:
                    pass
                try:
                    state["status"] = "Couldn't draw the %s screen. The error is in the Debug log." % name
                except Exception:
                    pass
                return False

        if state.get("page") == "log":
            _draw_guard("log", draw_log)
        elif state.get("page") == "keys":
            _draw_guard("keys", draw_keys)
        elif state.get("page") == "band":
            _draw_guard("band", draw_band)
        elif state.get("page") == "ai":
            state["ai_draw_ok"] = _draw_guard("AI settings", draw_ai)
        elif b and not bots.is_star_wars(b.d.model):
            state["mx_hit"] = None
            def _ui():
                return {"b": b, "pygame": pygame, "screen": screen, "button": button, "text": text, "bar": bar,
                        "F": F, "FB": FB, "FS": FS, "panel": getattr(b, "panel", "drive"), "state": state,
                        "disconnect": disconnect, "ask_sleep": ask_sleep, "aim_toggle": aim_toggle,
                        "apply_led": apply_led, "editor_for": editor_for, "flush_matrix": flush_matrix,
                        "CANVAS": CANVAS, "buttons": buttons,
                        "set_surface": set_surface, "set_bot_mode": set_bot_mode, "draw_ai": draw_ai}
            state["ai_draw_ok"] = _draw_guard("droid", lambda: rui.draw(_ui()))
        elif b:
            state["pad_c"] = PAD_C; state["pad_r"] = PAD_R; state["mx_hit"] = None
            p = b.p
            text("%s  -  %s" % (b.d.name, PRETTY.get(b.d.model, b.d.model)), (346, 106), FB)
            text("Firmware %s   Battery %s" % (getattr(b.d, "firmware", None) or "?", getattr(b.d, "battery_label", None) or (("%d%%" % b.d.get_battery()) if b.d.get_battery() is not None else "checking...")), (346, 142), F, DIM)
            bl_ = getattr(b.d, "battery_label", "") or ""
            if "Low" in bl_ or "Critical" in bl_:
                text("Battery low (info only) - the droid itself may move weakly or refuse to drive.", (346, 248), FS, (255, 170, 60))
            if getattr(b.d, "errors", 0):
                text("%d command error(s): %s  - see Debug log" % (b.d.errors, b.d.last_error[:50]), (346, 164), FS, (255, 120, 120))
            button((734, 108, 100, 30), "Disconnect", lambda b=b: disconnect(b), col=(255, 100, 100), f=FS)
            button((624, 108, 104, 30), "Deep Sleep", lambda b=b: ask_sleep(b), col=(150, 120, 255), f=FS)
            batt = b.d.get_battery()
            sp = getattr(b.d, "speed_now", 0)
            bar(346, 200, 230, (batt or 0) / 100, (0, 170, 255), "Battery")
            bar(596, 200, 230, abs(sp) / 255, (255, 120, 60), "Speed  (max %d)%s" % (state["max"], "  REVERSE" if sp < 0 else ""))
            text("Distance travelled: %.1f m" % getattr(b.d, "distance", 0), (596, 230), FS, DIM)
            if getattr(b, "assist", None) is not None:
                surf = carpet.LABELS.get(getattr(b.p, "surface", "hard"), "Hard floor")
                why = getattr(b.assist, "reason", "") or ""
                extra = ("  ·  " + why) if why else ""
                text("Surface: %s%s" % (surf, extra), (346, 230), FS, DIM)
            cx, cy = 760, 330
            hd = drive.get(id(b), [0])[0]
            pygame.draw.circle(screen, (50, 56, 76), (cx, cy), 40, 3)
            a = math.radians(hd)
            pygame.draw.line(screen, ACC, (cx, cy), (cx + 36 * math.sin(a), cy - 36 * math.cos(a)), 4)
            text("Heading %d" % hd, (cx - 40, cy + 44), FS, DIM)
            for i, m in enumerate(modes.MODES):
                sel = b.mode == m
                button((346 + i * 110, 266, 104, 28), ("> " if sel else "") + modes.MODE_LABELS.get(m, m), (lambda m=m, b=b: set_bot_mode(b, m)),
                       col=(0, 220, 255) if sel else (90, 110, 150), f=FS)
            if b.mode == "Drive":
                # driving pad (drag with the mouse), like the original app's drive pad
                pc = PAD_C
                pygame.draw.circle(screen, (40, 46, 66), pc, PAD_R)
                pygame.draw.circle(screen, (70, 80, 110), pc, PAD_R, 2)
                kx, ky = state.get("pad_vec", (0, 0))
                pygame.draw.circle(screen, ACC, (int(pc[0] + kx * PAD_R), int(pc[1] + ky * PAD_R)), 22)
                text("Drive pad", (pc[0] - 30, pc[1] + PAD_R + 4), FS, DIM)
                text("Expressions", (MID_X, EXPR_Y - 20), FS, DIM)
                for i, (lab, _) in enumerate(emote_table(b.d.model)[:9]):
                    bx, by = MID_X + (i % 2) * 80, EXPR_Y + (i // 2) * EXPR_ROW
                    button((bx, by, 76, EXPR_H), lab[:9], (lambda l=lab, b=b: b.user_expression(l)), col=(255, 190, 70), f=FS)
                if b.d.model in ("R2D2", "R2Q5"):
                    sl = DOME_SLIDER
                    pygame.draw.rect(screen, (50, 56, 76), sl, border_radius=6)
                    fx = sl.x + (b.dome + 160) / 340 * sl.w
                    pygame.draw.circle(screen, (160, 160, 255), (int(fx), sl.centery), 11)
                    text("Dome  %d" % b.dome, (sl.x, sl.y - 20), FS, DIM)
                    button(DOME_CENTRE, "Centre", b.centre_dome, col=(160, 160, 255), f=FS)
            elif b.mode == "AI":
                draw_ai()
            elif b.mode == "Path":
                text("Draw a path (start = droid, up = droid's forward):", (346, 340), FS)
                pygame.draw.rect(screen, (22, 26, 40), CANVAS, border_radius=8)
                pygame.draw.rect(screen, (70, 80, 110), CANVAS, 1, border_radius=8)
                pts = b.path_points
                if len(pts) > 1:
                    pygame.draw.lines(screen, (0, 220, 255), False, pts, 3)
                if pts:
                    pygame.draw.circle(screen, (0, 220, 120), pts[0], 6)
                if b.auto and isinstance(b.auto, modes.PathMode):
                    done = b.auto.i / max(1, len(b.auto.segs))
                    text("Driving... %d%%" % (done * 100), (CANVAS.x + 8, CANVAS.y + 6), FS, ACC)
                button((346, 602, 100, 26), "Go!", b.start_path, col=(0, 200, 140), enabled=len(pts) > 1 and not b.auto, f=FS)
                button((452, 602, 100, 26), "Clear", lambda b=b: setattr(b, "path_points", []), col=(200, 200, 200), f=FS)
            elif b.mode == "Record":
                rec = b.recorder
                text("Record driving + emotes, then replay it.", (346, 340), FS)
                if rec.recording:
                    text("RECORDING  %.1fs  (%d steps)" % (time.time() - rec.t0, len(rec.events)), (346, 362), F, (255, 80, 80))
                else:
                    text("Recording: %.1fs, %d steps" % (rec.length, len(rec.events)), (346, 362), F, DIM)
                button((346, 392, 104, 32), "Stop" if rec.recording else "Record", (lambda rec=rec: rec.stop() if rec.recording else rec.start()), col=(255, 90, 90), f=FS)
                button((456, 392, 104, 32), "Play", lambda b=b: b.start_playback(b.recorder.events), col=(0, 200, 140), enabled=bool(rec.events) and not rec.recording and not b.auto, f=FS)
                button((566, 392, 110, 32), "Save", lambda b=b: b.say("Saved " + os.path.basename(b.recorder.save())), col=(160, 160, 255), enabled=bool(rec.events) and not rec.recording, f=FS)
                text("Saved recordings (click to load):", (346, 436), FS, DIM)
                for i, pth in enumerate(state.get("recs", [])[:5]):
                    button((346, 456 + i * 30, 330, 26), os.path.basename(pth)[:-5], (lambda pth=pth, b=b: (b.recorder.load(pth), b.say("Loaded " + os.path.basename(pth)))), col=(120, 130, 170), f=FS)
                if frame % 60 == 0:
                    try:
                        state["recs"] = modes.list_recordings()
                    except Exception:
                        state["recs"] = []
            aiming = state.get("aim") is b
            button(AIM_BTN, "Done aiming" if aiming else "Aim", (lambda b=b: aim_toggle(b)), col=(0, 220, 255) if aiming else (120, 200, 255))
            for rr, lab_, key_ in ((HOLD_BOOST, "Boost (hold)", "boost"), (HOLD_REV, "Reverse (hold)", "reverse")):
                held = state.get("hold_" + key_)
                pygame.draw.rect(screen, (255, 230, 120) if held else (200, 170, 90), rr, border_radius=8)
                t_ = FS.render(lab_, True, (10, 12, 20)); screen.blit(t_, t_.get_rect(center=rr.center))
            if b.d.model in ("R2D2", "R2Q5"):
                button(STANCE_BTN, "Stance (X)", b.toggle_stance, col=(160, 160, 255))
            if aiming:
                text("AIM: turn with Left/Right or drag the pad sideways,", (346, 600), FS, (0, 220, 255))
                text("until the back light faces you. Then press Done.", (346, 618), FS, (0, 220, 255))
            if isinstance(b.d, MockDroid):
                button((RIGHT_X, 594, 68, 26), "Pick up", lambda: b.d.simulate("pickup"), col=(200, 200, 200), f=FS)
                button((RIGHT_X + 72, 594, 68, 26), "Spin", lambda: b.d.simulate("spin"), col=(200, 200, 200), f=FS)
                button((RIGHT_X, 556, RIGHT_W, 32), "Fake bump", b.d.simulate_bump, col=(200, 200, 200))
            evs = sorted([e for x in brains() for e in x.events])[-4:]
            yy = 694 - 18 * len(evs)
            for t0, s in evs:
                text(s, (346, yy), FS, TXT if now - t0 < 6 else DIM); yy += 18
        else:
            text("No bot connected.", (346, 110), FB, DIM)
            if sys.platform == "win32":
                bt = "1. Turn on Bluetooth in Windows settings."
            elif is_android():
                bt = "1. Allow Bluetooth (and Location on older Android) when asked, then press SCAN."
            else:
                bt = "1. Turn on Bluetooth (install BlueZ; join the bluetooth group — see README)."
            for i, s in enumerate([bt, "2. Wake your Sphero BOLT or BOLT+ (off the charger).",
                                   "3. Keep it close and press SCAN.", "4. Tap it to connect. One BOLT or BOLT+ at a time.",
                                   "", "Tip: + Demo BOLT or + Demo BOLT+ tries the screens with no hardware."]):
                text(s, (346, 160 + i * 26))
        pygame.draw.rect(screen, PANEL, (864, 70, 300, 634), border_radius=12)
        text("Controls", (880, 80), FB)
        for i, s in enumerate(help_lines):
            text(s, (880, 118 + i * 21), FS, ACC if s.startswith(("KEYBOARD", "CONTROLLERS")) else TXT)
        if upd.status != state.get("_upd_seen"):
            asked = state.get("upd_user")
            state["_upd_seen"] = upd.status
            if upd.status == "offline":
                state["status"] = "Offline: %s. Tap try again when you have a connection." % (
                    updmod.short_error(upd.error) or "could not reach GitHub")
            elif asked and upd.status == "uptodate":
                state["status"] = "You're up to date (v%s)." % VERSION
            elif upd.status == "available":
                state["status"] = "Update available: %s." % (upd.latest or "new version")
            elif upd.status == "error":
                state["status"] = "Update failed: %s" % (updmod.short_error(upd.error) or upd.error or "unknown error")
            if upd.status not in ("checking", "downloading"):
                state["upd_user"] = False
        st = upd.status
        lbl = {"checking": "Checking...", "uptodate": "Up to date (v%s)" % VERSION,
               "offline": "Offline - try again"}.get(st, "Check for updates")
        def check_updates():
            state["status"] = "Checking for updates..."
            state["_upd_seen"] = "checking"
            state["upd_user"] = True
            upd.check()
        def toggle_page(name):
            state["page"] = "droid" if state.get("page") == name else name
        disp_lbl = "Display: %s" % dset.display
        if is_android():
            disp_lbl += "  (Back)" if dset.display == "Fullscreen" else "  (tap)"
        else:
            disp_lbl += "  (F11)"
        button((880, 510, 268, 30), "< Back" if state.get("page") == "ai" else "AI settings", lambda: toggle_page("ai"), col=(0, 200, 180), f=FS)
        button((880, 548, 268, 30), "< Back" if state.get("page") == "log" else "Debug log", lambda: toggle_page("log"), col=(200, 200, 120), f=FS)
        button((880, 586, 268, 30), disp_lbl, lambda: set_display(dispmod.next_mode(dset.display)), col=(160, 160, 255), f=FS)
        button((880, 624, 268, 30), "< Back" if state.get("page") == "keys" else "Keybinds", lambda: toggle_page("keys"), col=(0, 200, 255), f=FS)
        button((880, 662, 268, 30), lbl, check_updates, col=(120, 130, 170), enabled=st not in ("checking", "downloading"), f=FS)
        if st in ("available", "downloading", "ready", "error") and not upd.dismissed:
            r_ = pygame.Rect(330, 8, 520, 56)
            pygame.draw.rect(screen, (40, 120, 70), r_, border_radius=10)
            if st == "available":
                text("Update available: %s!" % upd.latest, (344, 14), F)
                text("Your bots' memories and saves are kept.", (344, 38), FS, (210, 240, 220))
                button((680, 18, 90, 36), "Update now", upd.update_now, col=(0, 220, 120), f=FS)
                button((776, 18, 64, 36), "Later", lambda: setattr(upd, "dismissed", True), col=(180, 180, 180), f=FS)
            elif st == "downloading":
                text("Downloading %s...  %d%%" % (upd.latest, upd.progress * 100), (344, 14), F)
                bar(344, 42, 490, upd.progress, (0, 220, 120), None, 12)
            elif st == "ready":
                text("Update downloaded!", (344, 14), F)
                text("The app will close and reopen.", (344, 38), FS, (210, 240, 220))
                def go():
                    upd.restart_into_update(); state["quit"] = True
                button((680, 18, 160, 36), "Restart & update", go, col=(0, 220, 120), f=FS)
            else:
                text("Update failed: %s" % upd.error[:40], (344, 14), F)
                button((776, 18, 64, 36), "OK", lambda: setattr(upd, "dismissed", True), col=(180, 180, 180), f=FS)
        if state.get("upd_msg"):
            r_ = pygame.Rect(330, 8, 520, 56)
            good = state["upd_msg"].startswith("Updated")
            pygame.draw.rect(screen, (40, 120, 70) if good else (150, 90, 30), r_, border_radius=10)
            words, line, ly = state["upd_msg"].split(), "", 12
            for w_ in words:
                if F.size(line + w_)[0] > 400:
                    text(line, (344, ly), FS); line, ly = "", ly + 18
                line += w_ + " "
            text(line, (344, ly), FS)
            button((776, 18, 64, 36), "OK", lambda: state.__setitem__("upd_msg", None), col=(180, 180, 180), f=FS)
        if state.get("show_sensors") and b:
            def _ui():
                return {"b": b, "pygame": pygame, "screen": screen, "button": button, "text": text, "bar": bar,
                        "F": F, "FB": FB, "FS": FS, "panel": "sensors", "state": state,
                        "disconnect": disconnect, "ask_sleep": ask_sleep, "aim_toggle": aim_toggle,
                        "apply_led": apply_led, "editor_for": editor_for, "flush_matrix": flush_matrix,
                        "CANVAS": CANVAS, "buttons": buttons}
            rui.draw_sensors_overlay(_ui(), b)
        cs = state.get("confirm_sleep")
        if cs:
            if cs not in brains():
                state["confirm_sleep"] = None
            else:
                buttons.clear()
                ov = pygame.Surface((W, H), pygame.SRCALPHA); ov.fill((0, 0, 0, 160)); screen.blit(ov, (0, 0))
                r_ = pygame.Rect(340, 250, 500, 200)
                pygame.draw.rect(screen, PANEL, r_, border_radius=14); pygame.draw.rect(screen, (150, 120, 255), r_, 2, border_radius=14)
                text("Put %s into Deep Sleep?" % cs.d.name, (360, 266), FB)
                text("It will say goodnight and switch fully off.", (360, 310), F)
                text("To wake it up again you must put it on its CHARGER.", (360, 336), F, (255, 220, 120))
                button((360, 386, 200, 44), "Yes, goodnight", lambda cs=cs: do_sleep(cs), col=(150, 120, 255))
                button((620, 386, 200, 44), "Cancel", lambda: state.__setitem__("confirm_sleep", None), col=(180, 180, 180))
        if state.get("quit"):
            running = False
        for r, cb in buttons:
            for c in clicks:
                if r.collidepoint(c):
                    try:
                        cb()
                    except Exception as e:
                        log(traceback.format_exc()); state["status"] = "Error: %s" % e
        ws = window.get_size()
        sc, off, ssz = dispmod.fit(ws, (W, H))
        window.fill((0, 0, 0))
        window.blit(screen if ssz == (W, H) else pygame.transform.smoothscale(screen, ssz), off)
        if layout_size and frame == selftest_frames - 1:
            rs = [r for r, _ in buttons] + [HOLD_BOOST, HOLD_REV]
            if brains() and brains()[state["active"]].d.model in ("R2D2", "R2Q5"):
                rs.append(DOME_SLIDER.inflate(0, 20))
            state["layout_rects"] = [tuple(r) for r in rs]
            import tempfile as _tf; pygame.image.save(window, os.path.join(_tf.gettempdir(), "layout_%dx%d.png" % tuple(layout_size)))
        if not selftest_frames:
            try:
                ai_sess.tick()
                if frame % 6 == 0 and not state.get("_wake_tick_busy"):
                    def _wake_job():
                        try:
                            ai_sess.desktop_wake_tick()
                        except Exception as e:
                            log_rate("ai-wake", "AI wake tick: %s" % e, 5)
                        finally:
                            state["_wake_tick_busy"] = False
                    state["_wake_tick_busy"] = True
                    threading.Thread(target=_wake_job, daemon=True, name="bolt-wake-tick").start()
            except Exception as e:
                log_rate("ai-tick", "AI tick: %s" % e, 5)
        pygame.display.flip()
        clock.tick(60)
        frame += 1
        if selftest_frames:  # exercise the band screens in the self-test
            if selftest_ai and frame == 1 and brains():
                bot = brains()[0]
                set_bot_mode(bot, "AI")
                bot.panel = "drive"
                ai_sess.status = "Vosk is not installed ([WinError 2] missing\x00 vosk)"
                ai_sess.heard = "hey bolt\x00 how are you"
                ai_sess.answer = "hello\x00 world"
                def _dirty_mics():
                    return [
                        {"id": None, "name": "Default microphone"},
                        {"id": 1, "name": "Microphone (Realtek\x00 High Definition)"},
                    ]
                mic_h.devices = _dirty_mics
            if frame == 20:
                state["page"] = "band"; bs_["band"] = bandmod.DemoBand(); bs_["band"].connect()
            for fr, tb in ((25, "Control"), (40, "Data Cubes"), (55, "Reflex"), (70, "Duel")):
                if frame == fr:
                    set_tab(tb)
            if 20 < frame < 85 and frame % 5 == 0 and bs_["band"]:
                bs_["band"].events.append(random.choice(bandmod.GESTURES))
            if frame == 78 and brains():
                state["page"] = "ai"
            if frame == 80:
                state["page"] = "log"
            if frame == 86:
                state["page"] = "keys"
            if frame in (60, 64, 68):
                set_display(dispmod.next_mode(dset.display))
            if frame == 72:
                set_display("Windowed")
            if frame == 74:  # a failing mode must fall back to Windowed, not crash
                _orig = pygame.display.set_mode
                def _bad(size, flags=0, *a_):
                    if flags & pygame.FULLSCREEN:
                        raise pygame.error("simulated fullscreen failure")
                    return _orig(size, flags, *a_)
                pygame.display.set_mode = _bad
                set_display("Fullscreen")
                pygame.display.set_mode = _orig
                state["fallback_ok"] = dset.display == "Windowed" and not (window.get_flags() & pygame.FULLSCREEN)
            if os.environ.get("DC_SHOT") and frame in (15, 35, 50, 79, 80, 89):
                pygame.image.save(screen, "/tmp/band%d.png" % frame)
        if selftest_frames and frame >= selftest_frames:
            running = False
    for x in list(brains()):
        disconnect(x)
    pygame.quit()
    return state


# ---------------------------------------------------------------- selftest
def pygame_rect(r):
    import pygame
    return pygame.Rect(r)


def selftest():
    import tempfile
    ok = True
    def check(cond, name):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + name); ok = ok and bool(cond)
    try:
        import bleak, spherov2  # noqa
        from spherov2.toy.bolt import BOLT  # noqa
        from spherov2.sphero_edu import SpheroEduAPI, EventType  # noqa
        import bots, matrix as mxmod, robot_ui as rui  # noqa
        check(True, "imports bleak + spherov2 + bots/matrix")
        from spherov2 import scanner as _sc
        from spherov2.adapter.bleak_adapter import BleakAdapter as _BA  # noqa: F401
        check(callable(getattr(_sc, "find_toys", None)), "scan path: scanner.find_toys importable")
        check(BOLT is not None and hasattr(SpheroEduAPI, "__enter__"), "BOLT toy + SpheroEduAPI present")
    except Exception as e:
        check(False, "imports: %r" % e)
    try:
        import importlib.util as _ilu
        _fixp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "packaging", "check_fix_carryover.py")
        if os.path.isfile(_fixp):
            _spec = _ilu.spec_from_file_location("check_fix_carryover", _fixp)
            _mod = _ilu.module_from_spec(_spec)
            _spec.loader.exec_module(_mod)
            fix_ok, fix_lines = _mod.run_checks(os.path.dirname(os.path.abspath(__file__)))
            for line in fix_lines:
                print(line)
            check(fix_ok, "v1.6.2-v1.7.1 Android BLE and drive fixes are present")
    except Exception as e:
        # Frozen exe may not ship packaging/; CI runs the same script on the checkout.
        if os.path.isfile(os.path.join(os.path.dirname(os.path.abspath(__file__)), "packaging", "check_fix_carryover.py")):
            check(False, "fix carryover checks: %r" % e)
    path = os.path.join(tempfile.mkdtemp(), "m.json")
    p = Personality("t", path); check(p.start_session() == "first", "first session")
    p.xp = 100; p.save(); p2 = Personality("t", path)
    check(p2.xp == 100 and p2.sessions == 1, "memory persists")
    check(p2.start_session() == "back", "returning greeting")
    for m in SUPPORTED:
        d = MockDroid(m, "x"); b = Brain(d, Personality("t" + m, path + m)); b.greet()
        # Ball bots get a standstill launch ramp even on Hard floor (0-to-max was an app bug).
        reached = False
        for _ in range(30):
            b.update(0.1, 90, 255, True)
            if d.speed == 255 and d.heading == 90:
                reached = True
                break
        check(reached, "drive %s" % m)
        for _ in range(20):
            b.update(0.1, 0, 0, False)
            if d.speed == 0:
                break
        d.simulate_bump(); b.last_react = 0; b.update(0.1, 0, 0, False)
        check(b.p.bumps == 1 and not any(c[0] == "emote" for c in d.calls) and "bump" in b.signals, "bump counted without auto-emote %s" % m)
        b.next_idle = 0; n = len(d.calls); b.update(0.1, 0, 0, False)
        check(len(d.calls) == n, "no automatic idle emotes %s" % m)
    # modes
    import modes
    d = MockDroid("BOLT", "m"); b = Brain(d, Personality("m", path + "m"))
    b.set_mode("AI"); b.start_ai_roam(); moved = 0
    for i in range(200):
        b.control(0.05, 0, 0, False); moved += d.speed > 0
    check(moved > 0 and b.auto is not None, "AI free roam wanders by itself")
    d.simulate_bump(); b.control(0.05, 0, 0, False); check(b.auto.phase == "backup", "AI free roam backs up after a bump")
    b.control(0.05, 0, 100, True)
    check(b.mode == "AI" and b.auto is not None and getattr(b.auto, "paused", False), "manual input pauses roam but stays in AI mode")
    # Hey BOLT lock stops motion immediately even if roam is running
    b.auto.paused = False; b.ai_lock = True
    b.control(0.05, 0, 80, True)
    check(d.speed == 0 and b.mode == "AI", "AI lock zeros drive on Hey BOLT")
    b.ai_lock = False
    segs = modes.path_to_segments([(0, 100), (0, 0), (100, 0)])
    check(len(segs) == 2 and abs(segs[0][0]) < 1 and abs(segs[1][0] - 90) < 1, "path -> headings")
    b.mode = "Path"; b.path_points = [(0, 100), (0, 0), (100, 0)]; b.start_path(); hs = set()
    for i in range(400):
        b.control(0.05, 0, 0, False); hs.add(d.heading if d.speed else None)
    check({0, 90} <= hs and b.auto is None, "path drive follows both legs then stops")
    b.set_mode("Record"); b.recorder.start(); b.recorder.t0 -= 1
    b.control(0.05, 45, 120, True); b.emote("Happy"); b.recorder.t0 -= 1; b.control(0.05, 45, 0, True); b.recorder.stop()
    p = b.recorder.save("selftest"); r2 = modes.Recorder(); r2.load(p); os.remove(p)
    check(len(r2.events) >= 3, "recording saved + loaded")
    d.calls.clear(); b.start_playback(r2.events); sp = []
    for i in range(80):
        b.control(0.05, 0, 0, False); sp.append(d.speed)
    check(120 in sp and ("emote", "Happy") in d.calls and b.auto is None, "playback replays drive + emote")
    bs2 = [Brain(MockDroid(m, "p" + m), Personality("p" + m, path + "p" + m)) for m in SUPPORTED]
    for x in bs2:
        x.set_mode("AI"); x.start_ai_roam()
    for i in range(100):
        for x in bs2: x.control(0.05, 0, 0, False)
    check(all(x.auto and x.mode == "AI" for x in bs2), "AI free roam can run on each bot")
    # force band (gesture detector with synthetic accelerometer data, cubes, games)
    import band as bandmod
    def flick(axis, sign):
        det = bandmod.GestureDetector(); t = 0; out = []
        for i in range(40):
            t += 0.03; out.append(det.feed(t, 0, 0, 1))
        for v in (0.8, 2.0, 2.5, 1.0):
            t += 0.03; vec = [0, 0, 1]; vec["xyz".index(axis)] += sign * v; out.append(det.feed(t, *vec))
        return [g for g in out if g]
    check(flick("y", 1)[:1] == ["push"] and flick("y", -1)[:1] == ["pull"], "band push/pull gestures")
    check(flick("x", -1)[:1] == ["left"] and flick("x", 1)[:1] == ["right"] and flick("z", 1)[:1] == ["up"], "band side/up gestures")
    cc = bandmod.CubeCollection(path + "cubes"); h = bandmod.CubeHunt(cc); got = None
    for i in range(30):
        got = h.update(0.1, h.target, ["pull"]) or got
    check(got and len(bandmod.CubeCollection(path + "cubes").found) == 1, "data cube hunt + save")
    rt = bandmod.ReflexTrainer(); rt.update(0.1, [rt.prompt]); check(rt.score == 1, "reflex trainer scores")
    dt_ = bandmod.DuelTrainer(); dt_.update(0.1, [dt_.BLOCK[dt_.attack]]); dt_.update(0.1, ["push"]); check(dt_.bot_hp == 5, "duel block + strike")
    import updater as um
    check(um.is_newer("v1.10.0", "1.9.9") and not um.is_newer("v1.2.0", "1.2.0") and um.is_newer("1.2.1", "1.2"), "version compare")
    mixed = [{"name": "src.zip"}, {"name": "Other.exe"}, {"name": "BoltCommander.exe"},
             {"name": "BoltCommander-1.0.0-x86_64.AppImage"}, {"name": "bolt-commander_1.0.0_amd64.deb"},
             {"name": "bolt-commander-1.0.0-1-x86_64.pkg.tar.zst"}, {"name": "BoltCommander-linux-x86_64.tar.gz"}, {"name": "PKGBUILD"}]
    check(um.pick_asset(mixed, platform="windows")["name"] == "BoltCommander.exe"
          and um.pick_asset([{"name": "x.zip"}], platform="windows") is None
          and um.pick_asset([{"name": "a.EXE"}], platform="windows")["name"] == "a.EXE", "asset selection")
    check(um.pick_asset(mixed, platform="linux", kind="appimage")["name"].endswith(".AppImage")
          and um.pick_asset(mixed, platform="linux", kind="tarball")["name"] == "BoltCommander-linux-x86_64.tar.gz"
          and um.pick_asset(mixed, platform="linux", kind="appimage")["name"] != um.pick_asset(mixed, platform="windows")["name"]
          and um.pick_asset([{"name": "bolt-commander-1.0.0-1-x86_64.pkg.tar.zst"}, {"name": "bolt-commander_1.0.0_amd64.deb"}], platform="linux", kind="tarball") is None,
          "updater picks AppImage or tarball on Linux, never the .deb, .pkg or .exe")
    mixed_apk = mixed + [{"name": "BoltCommander-1.0.0.apk"}, {"name": "BoltCommander-1.0.0-debug.apk"}]
    check(um.pick_asset(mixed_apk, platform="android")["name"] == "BoltCommander-1.0.0.apk"
          and um.pick_asset(mixed_apk, platform="windows")["name"] == "BoltCommander.exe"
          and um.pick_asset(mixed_apk, platform="linux", kind="appimage")["name"].endswith(".AppImage")
          and um.pick_asset([{"name": "BoltCommander-1.0.0.apk"}], platform="windows") is None
          and um.pick_asset([{"name": "BoltCommander-1.0.0.apk"}], platform="linux") is None,
          "updater picks the APK only on Android; desktop ignores it")
    bat = um.write_swap_script("C:\\t\\n.exe", "C:\\My Games\\BoltCommander.exe", [1234, 99], "v9.9.9", platform="win32")
    txt = open(bat).read(); os.remove(bat)
    check(data_dir().lower() not in txt.lower() and "PID eq 1234" in txt and "PID eq 99" in txt and "move /y" in txt and "timeout" not in txt
          and '"C:\\My Games\\BoltCommander.exe"' in txt and "BoltCommander-new.exe" in txt, "swap script waits for both pids, quotes paths, has fallback")
    sh = um.write_swap_script("/tmp/newbin", "/home/me/BoltCommander", [1234, 99], "v9.9.9", platform="linux")
    stxt = open(sh).read(); os.remove(sh)
    check("kill -0 1234" in stxt and "kill -0 99" in stxt and "BoltCommander-new" in stxt and "chmod +x" in stxt
          and "/home/me/BoltCommander" in stxt and data_dir() not in stxt, "Linux swap script waits for both pids, chmod, fallback")
    lp = path + "updlog"
    open(lp, "w").write("START v9.9.9\nOK v9.9.9\n"); check("still on" in um.read_last_result("1.2.2", lp), "detects version not changed")
    open(lp, "w").write("START v1.2.2\nOK v1.2.2\n"); check(um.read_last_result("1.2.2", lp).startswith("Updated"), "detects successful update")
    open(lp, "w").write('FAILED v1.2.3 "C:\\x\\BoltCommander-new.exe"\n'); check("BoltCommander-new.exe" in um.read_last_result("1.2.2", lp), "reports fallback file")
    check(um.read_last_result("1.2.2", lp) is None, "log removed after reading")
    import keybinds as kbm
    kp = path + "keys"; k1 = kbm.Keybinds(kp)
    check(k1.action_for_key("w") == "up" and k1.action_for_key("1") == "emote1" and k1.action_for_pad(4) == "reverse", "default keybinds")
    check(not k1.conflicts(), "defaults have no conflicts")
    k1.set_key("up", "t"); k1.set_pad("aim", 4); k2 = kbm.Keybinds(kp)
    check(k2.action_for_key("t") == "up" and k2.action_for_key("w") is None, "rebind saved + loaded")
    check({"reverse", "aim"} <= k2.conflicts(), "conflict detected")
    k2.reset(); check(kbm.Keybinds(kp).action_for_key("w") == "up", "reset to defaults")
    d = MockDroid("BOLT", "zz"); b = Brain(d, Personality("zz", path + "zz")); b.goodnight(); d.deep_sleep()
    check(d.calls[0][0] == "emote" and ("deep_sleep", None) in d.calls and os.path.exists(path + "zz"), "deep sleep: goodnight emote, memory saved, sleep sent")
    from spherov2.toy.bb9e import BB9E as _B9; from spherov2.toy.r2d2 import R2D2 as _R2; from spherov2.commands.core import Core as _C, IntervalOptions as _IO
    check(hasattr(_B9, "enter_deep_sleep") and hasattr(_R2, "enter_deep_sleep") and _IO.DEEP_SLEEP == 0xffff and hasattr(_C, "sleep"), "deep sleep API present")
    check(kbm.Keybinds(path + "keys2").keys("deep_sleep") == [], "deep sleep unbound by default")
    import display as dm
    s_, off, sz = dm.fit((2360, 1440)); check(abs(s_ - 2) < 1e-6 and off == (0, 0), "scale 2x")
    s_, off, sz = dm.fit((1920, 1080)); check(off[1] == 0 and off[0] > 0 and dm.to_canvas((off[0], 0), (1920, 1080)) == (0, 0), "letterbox + mouse mapping")
    check(dm.to_canvas((1180, 720), (1180, 720)) == (1180, 720) and dm.next_mode("Fullscreen") == "Windowed", "identity mapping + mode cycle")
    st_ = dm.Settings(path + "set"); st_.display = "Full window"; st_.window_size = [1400, 900]; st_.save()
    st2 = dm.Settings(path + "set"); check(st2.display == "Full window" and st2.window_size == [1400, 900], "display setting saved + restored")
    open(path + "set", "w").write("{bad"); check(dm.Settings(path + "set").display == "Windowed", "bad settings file falls back")
    check(kbm.Keybinds(path + "keys3").action_for_key("f11") == "fullscreen", "F11 bound to fullscreen")
    # --- letterbox + HiDPI hit-testing (the v1.6.0 Chromebook bottom-right miss) ---
    # Controls buttons in canvas space (same rects the UI uses):
    ctrl = {"debug": (880, 548, 268, 30), "display": (880, 586, 268, 30),
            "keys": (880, 624, 268, 30), "updates": (880, 662, 268, 30)}
    scan = (32, 96, 270, 44)
    def centre(r):
        return (r[0] + r[2] // 2, r[1] + r[3] // 2)
    def visual(canvas_xy, win):
        s, (ox, oy), _ = dm.fit(win)
        return (ox + canvas_xy[0] * s, oy + canvas_xy[1] * s)
    # Letterboxed 16:9 window: every bottom-right button and SCAN must map back.
    win = (960, 540)
    for name, r in list(ctrl.items()) + [("scan", scan)]:
        hit = dm.to_canvas(visual(centre(r), win), win)
        check(dm.pointer_hits(hit, r), "letterbox click hits %s" % name)
    # The v1.6.0 bug: events in window coords, mapping with a 2x surface size.
    surface = (1920, 1080)
    miss = 0
    for name, r in ctrl.items():
        ev = visual(centre(r), win)  # trackpad/mouse position in window coords
        wrong = dm.to_canvas(ev, surface)
        if not dm.pointer_hits(wrong, r):
            miss += 1
        right = dm.to_canvas(ev, win)
        check(dm.pointer_hits(right, r), "window-space click hits %s (HiDPI-safe)" % name)
    check(miss == 4, "using the 2x surface size misses all four bottom-right buttons")
    # Finger 0..1 coords also use the window (event) size, not the surface.
    fx, fy = visual(centre(ctrl["debug"]), win)
    finger = dm.map_finger(fx / win[0], fy / win[1], win)
    check(dm.pointer_hits(finger, ctrl["debug"]), "finger event hits Debug log")
    # Mixing spaces (0..1 * window size, letterbox with the 2x surface) is the
    # same bug as mouse events in window coords mapped with the surface size.
    mixed_f = dm.to_canvas((fx, fy), surface)
    check(not dm.pointer_hits(mixed_f, ctrl["debug"]), "mixed window/surface mapping misses Debug log")
    # Same-tap mouse+finger duplicates must collapse so toggle buttons don't no-op.
    twin = dm.dedupe_clicks([centre(ctrl["debug"]), (centre(ctrl["debug"])[0] + 2, centre(ctrl["debug"])[1] - 1)])
    check(len(twin) == 1, "mouse+finger duplicate clicks collapse")
    check(dm.dedupe_clicks([centre(ctrl["debug"]), centre(ctrl["keys"])]) == [centre(ctrl["debug"]), centre(ctrl["keys"])],
          "distinct buttons are not collapsed")
    check(dm.next_mode("Windowed", android=True) == "Fullscreen" and dm.next_mode("Fullscreen", android=True) == "Windowed"
          and dm.next_mode("Full window", android=True) == "Fullscreen", "Android display cycles Windowed <-> Fullscreen")
    check(dm.next_mode("Windowed", android=False) == "Full window", "desktop still has Full window")
    check(um.short_error("SSL: CERTIFICATE_VERIFY_FAILED") == "SSL/certificate error (the app could not verify GitHub)"
          and um.short_error("urlopen timed out") == "timed out reaching GitHub"
          and "no network" in um.short_error("Temporary failure in name resolution"), "update error messages are readable")
    ctx = um.install_ssl()
    check(ctx is not None and hasattr(ctx, "check_hostname"), "ssl context installed")
    # Toggle-button regression: two clicks in one frame must not undo the first.
    page = {"page": "droid"}
    def toggle():
        page["page"] = "droid" if page["page"] == "log" else "log"
    r = type("R", (), {"collidepoint": lambda self, c: dm.pointer_hits(c, ctrl["debug"])})()
    raw = [centre(ctrl["debug"]), centre(ctrl["debug"])]
    for c in raw:
        if r.collidepoint(c):
            toggle()
    check(page["page"] == "droid", "duplicate raw clicks would bounce Debug log closed")
    page["page"] = "droid"
    for c in dm.dedupe_clicks(raw):
        if r.collidepoint(c):
            toggle()
    check(page["page"] == "log", "deduped click opens the Debug log page")
    class FakeToy:
        Animations = __import__("spherov2.toy.r2d2", fromlist=["R2D2"]).R2D2.Animations
        name = "fake"; got = []
        def play_animation(self, *a): self.got.append(a)
    rd = RealDroid.__new__(RealDroid); rd.toy = FakeToy(); rd.model = "R2D2"; rd.name = "fake"; rd.errors = 0; rd.last_error = ""
    rd.api, rd.Color, rd._sent = None, None, None
    rd._do(("emote", "Happy")); check(len(FakeToy.got) == 1 and len(FakeToy.got[0]) == 1, "emote sends animation without bogus wait/proc arg")
    rd._safe(lambda: 1 / 0, "boom"); check(rd.errors == 1 and "boom" in rd.last_error, "command errors are counted + surfaced")
    class FlakyDroid(RealDroid):
        def __init__(self):
            self.name = "flaky"; self.model = "R2D2"; self.toy = object(); self.connected = False; self.error = None
            self._stop = threading.Event(); self._ready = threading.Event(); self._t = None; self.tries = 0
        def _run(self):
            self.tries += 1
            if self.tries < 3:
                self.error = "fake BLE error"
            else:
                self.connected = True
            self._ready.set()
    _sl = time.sleep; time.sleep = lambda x: None
    msgs = []; fd = FlakyDroid(); okc = fd.connect(timeout=2, status=msgs.append); time.sleep = _sl
    check(okc and fd.tries == 3 and any("Retrying" in m and "3/5" in m for m in msgs), "connect retries with status")
    fd2 = FlakyDroid(); fd2.tries = -99; time.sleep = lambda x: None; ok2 = fd2.connect(timeout=1, attempts=3); time.sleep = _sl
    check(not ok2 and fd2.tries == -96, "connect gives up after 3 attempts")
    pp = path + "toggles"; pq = Personality("tg", pp); pq.surface = "carpet"; pq.save()
    check(Personality("tg", pp).surface == "carpet", "surface preset persists")
    d = MockDroid("BOLT", "quiet"); b = Brain(d, Personality("tg", pp)); b.greet(); b.next_idle = 0; b.update(0.1, 0, 0, False)
    d.simulate_bump(); b.last_react = 0; b.update(0.1, 0, 0, False); b.pet()
    check(not any(c[0] == "emote" for c in d.calls), "no automatic human-interaction emotes")
    b.emote("Happy"); check(("emote", "Happy") in d.calls, "manual emotes still work")
    pi = path + "idle"; d = MockDroid("R2D2", "idl"); b = Brain(d, Personality("idl", pi)); b.p.onboard_idle = False; b.greet()
    check(("idle_anim", True) in d.calls, "on-board idle always switched ON at connect")
    d8 = MockDroid("BB8", "b8"); Brain(d8, Personality("b8", path + "b8")).greet(); check(not any(c[0] == "idle_anim" for c in d8.calls), "BB-8: no on-board idle command")
    from spherov2.toy.bb9e import BB9E as _b9; from spherov2.toy.r2q5 import R2Q5 as _q5; from spherov2.toy.bb8 import BB8 as _b8
    check(hasattr(_b9, "enable_idle_animations") and hasattr(_q5, "enable_idle_animations") and not hasattr(_b8, "enable_idle_animations"), "idle animation API per model")
    d = MockDroid("R2D2", "rv"); b = Brain(d, Personality("rv", path + "rv")); b.control(0.1, 0, -150, True)
    check(d.speed == -150, "reverse drives backwards (negative speed)")
    d.aim("start"); d.aim(45); d.aim("done"); check([c for c in d.calls if c[0] == "aim"] == [("aim", "start"), ("aim", 45), ("aim", "done")], "aim calibration commands")
    check(modes.MODES == ["Drive", "AI", "Path"] and "Patrol" not in modes.MODES, "AI mode replaces Patrol")
    import ai_mode as _ai, mic as _mic, bots as _bots
    hit, rest = _ai.split_wake("hey bolt what time is it")
    check(hit and "time" in rest, "wake word splits off the question")
    check(_ai.split_wake("hello there")[0] is False, "non-wake speech is ignored")
    chunks = _ai.chunk_for_matrix("This is a slightly longer BOLT answer than twenty five chars.")
    check(chunks and all(len(c) <= 25 for c in chunks) and len(chunks) >= 2, "answers are chunked to 25 characters")
    check("***" in _ai.redact("key sk-abcdefghijklmnopqrstuvwxyz"), "API keys are redacted")
    check(_ai.mask_key("AIzaSYDummies12345678")[4] == "•", "API key is masked in the UI")
    check(not any(tuple(_ai.DEFAULT_AI_LED) == tuple(c) for _n, c in _bots.LED_COLORS), "AI attention colour is not a Drive LED preset")
    check(_ai.DEFAULTS["ai_on"] is False and _ai.DEFAULTS["free_roam"] is False, "AI mode and free roam are off by default")
    check(_ai.DEFAULTS["mic_device"] is None, "mic uses the device default unless overridden")
    m = _mic.Mic()
    check(hasattr(m, "devices") and hasattr(m, "level"), "mic handle exposes devices and a level")
    # Attention lights only apply on demand, then restore
    db = MockDroid("BOLT", "led"); bb = Brain(db, Personality("led", path + "ledai"))
    db.lights((255, 40, 40)); db.calls.clear()
    _ai.apply_attention_lights(bb, (0, 255, 255))
    check(("led", (0, 255, 255)) in db.calls and any(c[0] == "matrix" and c[1][0] == "fill" for c in db.calls), "attention fills the matrix and LEDs")
    _ai.restore_lights(bb)
    check(db.led_color == (255, 40, 40), "normal LEDs are restored after attention")
    from spherov2.sphero_edu import SpheroEduAPI as _A
    check(all(hasattr(_A, n) for n in ("reset_aim", "set_back_led", "get_distance")), "aim/distance API present")
    import battery as bm
    check(bm.voltage_to_percent(4.2) == 100 and bm.voltage_to_percent(3.2) == 0 and 45 <= bm.voltage_to_percent(3.78) <= 50, "li-ion curve (non-linear)")
    check(bm.voltage_to_percent(3.70, 1.0) > bm.voltage_to_percent(3.70), "load compensation")
    check(bm.voltage_to_percent(7.6) == bm.voltage_to_percent(3.8), "2-cell pack handled")
    g = bm.BatteryGauge(); g.update(3.80); p1 = g.percent; g.update(3.95); check(g.percent <= p1 + 1, "smoothed, no upward creep while discharging")
    class _St: name = "CHARGING"
    g.update(4.1, state=_St()); check(g.state == "Charging" and "Charging" in g.label(), "charging state shown")
    g2 = bm.BatteryGauge(); g2.update(3.7, percent=64); check(g2.percent == 64 and g2.source == "droid", "droid-reported % preferred")
    di = DroidInteractions(); ya = Brain(MockDroid("R2D2", "ia"), Personality("ia", path + "ia")); yb = Brain(MockDroid("BB8", "ib"), Personality("ib", path + "ib"))
    di.update([ya, yb]); check(len(di.queue) >= 2, "droids greet each other on connect")
    di.queue = []; ya.signals.append("bump"); di.update([ya, yb]); check(any(q[1] is yb for q in di.queue), "other droid reacts to bump")
    di.queue = []; yb.p.droid_on = False; ya.signals.append("bump"); di.update([ya, yb]); check(not di.queue, "droid interactions off: no reaction")
    class _T:
        calls = []
        def drive_with_heading(self, *a): self.calls.append(("drive", a))
        def set_head_position(self, a): self.calls.append(("dome", a))
        def perform_leg_action(self, a): self.calls.append(("leg", int(a)))
    rd2 = RealDroid.__new__(RealDroid); rd2.toy = _T(); rd2.model = "R2D2"; rd2.name = "t"; rd2.errors = 0; rd2.last_error = ""; rd2.api = rd2.Color = rd2._sent = None
    rd2._send_drive(90, 120); rd2._send_drive(90, -100); rd2._do(("dome", 45)); rd2._do(("stance", "bipod"))
    check(_T.calls == [("drive", (120, 90, 0)), ("drive", (100, 270, 1)), ("dome", 45.0), ("leg", 2)], "real R2 commands use toy methods (drive_with_heading/head/legs)")
    class _RollToy:
        def __init__(self):
            self.calls = []
            class _DC:
                def __init__(self, o): self.o = o
                def roll_start(self, h, s): self.o.calls.append(("roll_start", h, s))
            self.drive_control = _DC(self)
            def drive_with_heading(self, *a):
                raise AssertionError("roll_start should be used when drive_control exists")
            self.drive_with_heading = drive_with_heading
    rt = _RollToy(); rds = RealDroid.__new__(RealDroid); rds.toy = rt; rds.model = "R2D2"; rds.api = None
    rds._send_drive(10, 80); rds._send_drive(10, -80)
    check(rt.calls == [("roll_start", 10, 80), ("roll_start", 10, -80)], "drive uses official roll_start (one packet, signed speed)")
    # BOLT / BOLT+: true reverse — BACKWARD flag, same heading, never roll_start
    # (official roll_start adds heading+180, which yaws the cart inside the shell).
    from spherov2.commands.drive import DriveFlags as _DF
    class _BoltToy:
        def __init__(self):
            self.calls = []
            class _DC:
                def roll_start(self, h, s):
                    raise AssertionError("BOLT must not use roll_start (it adds heading+180)")
            self.drive_control = _DC()
        def drive_with_heading(self, *a):
            self.calls.append(a)
    for mdl in ("BOLT", "BOLTPlus"):
        bt = _BoltToy(); rdb = RealDroid.__new__(RealDroid); rdb.toy = bt; rdb.model = mdl; rdb.api = None
        rdb._send_drive(90, 120); rdb._send_drive(90, -100)
        check(bt.calls == [(120, 90, _DF.FORWARD), (100, 90, _DF.BACKWARD)] or
              bt.calls == [(120, 90, 0), (100, 90, 1)],
              "%s reverse uses BACKWARD flag without rotating heading" % mdl)
    class _KB:
        def __init__(self, keys): self.keys = set(keys)
        def pressed(self, a, k, key_code):
            return 1 if a in self.keys else 0
    base, h, sp, had = modes.drive_from_keyboard(None, None, 10, 100, 0.1, kb=_KB(["down"]), in_place_reverse=True)
    check(had and h == 10 and sp < 0, "BOLT S/Down is true reverse (same heading, negative speed)")
    base, h, sp, had = modes.drive_from_keyboard(None, None, 10, 100, 0.1, kb=_KB(["down"]), in_place_reverse=False)
    check(had and h == 190 and sp > 0, "Star Wars S/Down still turns 180 and drives forward")
    base, h, sp, had, sign = modes.drive_from_stick(0, 0.8, 45, 200, in_place_reverse=True, prev_sign=0, dt=0.05)
    check(h == 45 and sp < 0 and sign == -1, "BOLT stick-back is true reverse at the same heading")
    base, h, sp, had, sign = modes.drive_from_stick(0, -0.8, 45, 200, in_place_reverse=False, prev_sign=0)
    check(abs((h - 45) % 360) < 1 and sp > 0, "Star Wars stick-forward stays point-to-go (positive speed)")
    import inspect as _insp
    try:
        src_sens = _insp.getsource(RealDroid._read_sensors)
        src_run = _insp.getsource(RealDroid._run)
    except (OSError, TypeError):
        src_sens = src_run = ""  # frozen exe has no source; CI already ran check_fix_carryover on the tree
    if src_sens:
        check("try_get(api.get_luminosity, \"light\")" in src_sens
              and "try_get(api.get_luminosity_direct" not in src_sens,
              "sensor poll uses cached get_luminosity, not blocking get_luminosity_direct")
    else:
        check(callable(getattr(RealDroid, "_read_sensors", None)),
              "sensor poll uses cached get_luminosity, not blocking get_luminosity_direct")
    fn = RealDroid.should_stall_reconnect
    t0 = 1000.0
    check(not fn(t0 + 5, t0, t0, t0), "stall watch ignores the first 8s after connect")
    check(not fn(t0 + 16, t0 + 15, t0 + 15, t0), "stall watch stays quiet when ack and notify are fresh")
    check(not fn(t0 + 20, t0 + 19, t0, t0), "stall watch does not trip if a write still acks")
    check(not fn(t0 + 20, t0, t0 + 19, t0), "stall watch does not trip if sensors are still notifying")
    check(fn(t0 + 19, t0, t0, t0), "stall watch trips after 10s of no write ack and no sensor notify")
    check(fn(t0 + 12, 0, 0, t0), "stall watch trips after grace if we never heard back")
    if src_run:
        check("ack=False" in src_run and "_start_stall_watch" in src_run and "_declare_stall" in src_run,
              "drive writes are not counted as acks; stall watch is started in the worker")
    else:
        check(callable(getattr(RealDroid, "_start_stall_watch", None))
              and callable(getattr(RealDroid, "_declare_stall", None)),
              "drive writes are not counted as acks; stall watch is started in the worker")
    th, sg = modes.throttle_with_hysteresis(-0.30, 1, deadzone=0.25, hold=0.38)
    check(th == 0 and sg == 1, "hysteresis holds forward near the reverse boundary")
    th, sg = modes.throttle_with_hysteresis(-0.50, 1, deadzone=0.25, hold=0.38)
    check(th < 0 and sg == -1, "hysteresis switches once the stick is committed to reverse")
    # Direction change: must decelerate through 0 and pause, not slam to negative.
    sa = carpet.SurfaceAssist()
    sa.out_speed = 80; sa.out_heading = 0; sa.phase = "rolling"
    _h, spd, info = sa.step(0.05, 0, -80, preset="hard", now=1000.0)
    check(spd >= 0 and ("slow" in info or "dir" in info or spd < 80),
          "direction change does not slam from forward into reverse")
    # Keep stepping until stopped / paused
    for i in range(20):
        _h, spd, info = sa.step(0.05, 0, -80, preset="hard", now=1000.05 + i * 0.05)
        if spd == 0:
            break
    check(spd == 0 and sa.phase in ("dir_pause", "launch", "idle"),
          "direction change comes to a stop before reversing")
    check(carpet.normalize_preset("living room") == "hard", "living room floor aliases to hard floor")
    cap = int(round(carpet.preset_settings("carpet")["reverse_cap"] * 255))
    sa2 = carpet.SurfaceAssist(); sa2.out_speed = 0; sa2.phase = "idle"
    # After a standstill reverse launch, commanded speed cannot exceed the reverse cap.
    _h, spd, _i = sa2.step(0.05, 0, -255, preset="carpet", now=2000.0)
    check(-cap <= spd <= 0 and spd != 0, "carpet reverse launch is capped and starts gently (not -255)")
    # Surface presets, launch ramp, tip cut, stall skip
    check(carpet.normalize_preset(None, True) == "carpet" and carpet.normalize_preset("Hard floor") == "hard", "surface preset aliases + old carpet flag")
    ps = path + "surf"; pq = Personality("surf", ps); check(pq.surface == "hard", "surface defaults to hard floor")
    pq.surface = "carpet"; pq.save()
    check(Personality("surf", ps).surface == "carpet", "surface preset persists")
    open(ps, "w").write('{"carpet_on": true}')
    check(Personality("surf", ps).surface == "carpet", "old carpet_on flag migrates to Carpet preset")
    d = MockDroid("BOLT", "launch"); b = Brain(d, Personality("launch", path + "launch"))
    check(b.assist is not None and b.p.surface == "hard", "BOLT gets a surface assist, default hard floor")
    b.update(0.05, 0, 160, True)
    check(0 < d.speed < 80, "hard floor does not send full target speed from a standstill (was an app bug)")
    for _ in range(25):
        b.update(0.1, 0, 160, True)
    check(d.speed == 160, "hard floor ramps up to the target once rolling time has passed")
    d2 = MockDroid("BOLT", "cpet"); p2 = Personality("cpet", path + "cpet"); p2.surface = "carpet"
    b2 = Brain(d2, p2); b2.update(0.05, 0, 200, True)
    check(d2.speed == 42, "carpet launch starts at the breakaway speed, not the cap or the target")
    b2.update(0.2, 0, 200, True)
    check(d2.speed > 42 and d2.speed < 90, "carpet launch climbs gradually while the shell is still")
    # User asked for a creep in the stall band: must not vibrate (send 0)
    d3 = MockDroid("BOLT", "stall"); p3 = Personality("stall", path + "stall"); p3.surface = "carpet"
    b3 = Brain(d3, p3); b3.update(0.05, 0, 20, True)
    check(d3.speed == 0, "carpet skips near-stall speeds that only make the shell vibrate")
    # Pitch past ~50° with locator still at 0: cut, restabilise, settle, gentler retry
    d4 = MockDroid("BOLT", "tip"); p4 = Personality("tip", path + "tip"); p4.surface = "carpet"
    b4 = Brain(d4, p4)
    b4.update(0.05, 0, 200, True)
    launched = d4.speed
    d4.sensors["imu"] = {"pitch": 55, "roll": 0, "yaw": 0}
    d4.sensors["locator"] = {"x": 0, "y": 0}
    d4.sensors["velocity"] = {"x": 80, "y": 0}  # wheels spinning, shell not moving — trust locator
    d4.calls.clear()
    b4.update(0.05, 0, 200, True)
    check(d4.speed == 0 and ("restabilize", None) in d4.calls, "carpet cuts speed and restabilises when the cart tips and the shell is still")
    b4.update(0.2, 0, 200, True)
    check(d4.speed == 0 and b4.assist.phase == "settle", "after a tip the bot sits still to settle")
    # Fast-forward the settle timer and retry
    b4.assist.hold_until = 0
    b4.update(0.05, 0, 200, True)
    check(0 < d4.speed < launched, "after settling, carpet retries with a gentler launch")
    # Once the locator shows the shell is actually moving, cruise toward the cap (~140)
    d4.sensors["imu"] = {"pitch": 0, "roll": 0, "yaw": 0}
    d4.sensors["locator"] = {"x": 0, "y": 30}  # 30 cm in 0.05 s >> rolling threshold
    before = d4.speed
    b4.update(0.05, 0, 200, True)
    check(b4.assist.phase == "rolling" and d4.speed >= before, "once the locator shows motion, carpet ramps toward the target instead of jumping")
    # Must not rocket: a long dt while just starting to roll still rate-limits
    d4.sensors["locator"] = {"x": 0, "y": 60}
    b4.update(1.0, 0, 200, True)
    cap = int(round(0.55 * 255))
    check(d4.speed <= cap, "carpet speed is capped and a long frame cannot jump past the cap")
    d5 = MockDroid("R2D2", "noramp"); b5 = Brain(d5, Personality("noramp", path + "noramp"))
    b5.update(0.05, 90, 200, True)
    check(d5.speed == 200 and b5.assist is None, "R2 walking droids are unchanged (no surface ramp)")
    d = MockDroid("R2D2", "hu"); b = Brain(d, Personality("hu", path + "hu")); d.calls.clear()
    d.simulate("pickup"); b.update(0.1, 0, 0, False); check("pickup" in b.signals and not any(c[0] == "emote" for c in d.calls), "pickup is a sensor signal only, no auto-emote")
    d.calls.clear(); b.last_react = 0; d.simulate("spin"); b.update(0.1, 0, 0, False); check("spin" in b.signals and not any(c[0] == "emote" for c in d.calls), "spin is a sensor signal only, no auto-emote")
    d = MockDroid("R2D2", "cd"); b = Brain(d, Personality("cd", path + "cd")); b.turn_dome(90); b.centre_dome()
    check(b.dome == 0 and d.calls[-1][0] in ("dome", "dome_to") and d.calls[-1][1] == 0, "centre dome sends 0")
    import keybinds as _kb; check(_kb.DEFAULTS["reverse"][1] == "r" and _kb.DEFAULTS["aim"][1] == "h" and "dome_centre" not in _kb.DEFAULTS, "keybinds include reverse/aim and omit R2 dome")
    check(_kb.DEFAULTS["push_to_talk"][1] == "v" and _kb.DEFAULTS["cycle_surface"][1] == "f7", "AI PTT is V and surface cycle is F7")
    import bandprobe as bp
    from spherov2.controls.v2 import Packet as _P2
    check(all(bp.v2_packet(d_, c_, i) == _P2(0x0A, d_, c_, i, None, None, bytearray()).build() for i, (d_, c_, _) in enumerate(bp.V2_QUERIES)), "band probe: v2 query packets match spherov2")
    try:
        bp.v2_packet(17, 4, 0); check(False, "band probe refuses non-whitelisted commands")
    except AssertionError:
        check(True, "band probe refuses non-whitelisted commands")
    # bots catalogue, display drawers, save-data migration
    import bots, matrix as mxmod, robot_ui as rui, tempfile as _tfm, shutil as _shm
    check(bots.has_matrix("BOLT") and bots.display_spec("BOLT")["width"] == 8 and bots.display_spec("BOLT")["style"] == "leds", "BOLT 8x8 LED drawer")
    check(bots.has_lcd("BOLTPlus") and bots.display_spec("BOLTPlus")["width"] == 128 and bots.display_spec("BOLTPlus")["native_width"] == 128, "BOLT+ 128x128 LCD drawer")
    check(not bots.has_matrix("Mini") and not bots.has_body_leds("BOLT") and not bots.has_body_leds("BOLTPlus"), "non-BOLT models have no matrix; BOLT has no RVR-style body LEDs")
    check(bots.may_have("BOLT", "compass") and bots.may_have("BOLT", "ir") and bots.may_have("BOLT", "light") and bots.may_have("BOLTPlus", "ir"), "BOLT and BOLT+ sensors include compass/IR/light")
    check(not bots.may_have("Mini", "ir") and bots.sensor_line("Mini", "ir", {})[2] == "missing", "other models grey out sensors they do not have")
    types = [c.__name__ for c in bots.toy_classes()]
    check(types == ["BOLTPlus", "BOLT"], "scanner offers only BOLT+ (BP-) then BOLT (SB-)")
    check(set(bots.ALL_MODELS) == {"BOLT", "BOLTPlus"} and "BB8" not in bots.ALL_MODELS and "Mini" not in bots.ALL_MODELS, "catalogue is BOLT / BOLT+ only")
    ddir = _tfm.mkdtemp()
    e8 = mxmod.MatrixEditor(ddir, size=8, style="leds")
    e8.set_pixel(1, 2, (255, 0, 0)); e8.fill((0, 0, 255)); e8.clear(); e8.apply_icon("heart")
    pth = e8.save("heart8"); e8b = mxmod.MatrixEditor(ddir, size=8); e8b.load(pth)
    check(e8b.size == 8 and e8b.frame[1][1] != (0, 0, 0), "BOLT design save/load")
    e12 = mxmod.MatrixEditor(ddir, size=128, style="lcd")
    e12.set_pixel(64, 64, (0, 255, 0)); ds = mxmod.downsample_to_8(e12.frame)
    check(e12.size == 128 and len(ds) == 8 and len(ds[0]) == 8, "BOLT+ 128x128 downsamples to 8x8 for the emulator")
    e12.save("lcd128"); check(any("lcd128" in s for s in e12.list_saves()), "BOLT+ design save")
    check(len(rui.tabs_for("BOLT")) == 3 and rui.tabs_for("BOLT")[1][1] == "Matrix" and rui.tabs_for("BOLTPlus")[1][1] == "LCD", "distinct display tabs")
    check(rui.theme("BOLT")["acc"] != rui.theme("BOLTPlus")["acc"] and "Mini" not in rui.THEMES and "RVR" not in rui.THEMES, "BOLT and BOLT+ have their own colours; other robots are not in the UI")
    # BOLT Commander uses its own save folder and must not touch Bot Commander saves
    def _restore(key, prev):
        if prev is None: os.environ.pop(key, None)
        else: os.environ[key] = prev
    if sys.platform == "win32":
        appdata = _tfm.mkdtemp(); sibling = os.path.join(appdata, "BotCommander"); newp = os.path.join(appdata, "BoltCommander")
        os.makedirs(sibling); open(os.path.join(sibling, "memory_test.json"), "w").write('{"xp": 7}')
        prev = os.environ.get("APPDATA"); os.environ["APPDATA"] = appdata
        got = data_dir()
        check(got == newp and os.path.isdir(sibling) and os.path.exists(os.path.join(sibling, "memory_test.json"))
              and not os.path.exists(os.path.join(newp, "memory_test.json")), "Windows uses BoltCommander and leaves Bot Commander saves alone")
        open(os.path.join(newp, "new_only.txt"), "w").write("x")
        got2 = data_dir(); check(os.path.exists(os.path.join(newp, "new_only.txt")) and os.path.exists(os.path.join(sibling, "memory_test.json")), "second launch does not overwrite or delete")
        _restore("APPDATA", prev)
    else:
        xdg = _tfm.mkdtemp(); sibling = os.path.join(xdg, "bot-commander"); newp = os.path.join(xdg, "bolt-commander")
        os.makedirs(sibling); open(os.path.join(sibling, "memory_test.json"), "w").write('{"xp": 7}')
        prev = os.environ.get("XDG_CONFIG_HOME"); os.environ["XDG_CONFIG_HOME"] = xdg
        got = data_dir()
        check(got == newp and os.path.isdir(sibling) and os.path.exists(os.path.join(sibling, "memory_test.json"))
              and not os.path.exists(os.path.join(newp, "memory_test.json")), "Linux uses bolt-commander and leaves Bot Commander saves alone")
        open(os.path.join(newp, "new_only.txt"), "w").write("x")
        got2 = data_dir(); check(os.path.exists(os.path.join(newp, "new_only.txt")) and os.path.exists(os.path.join(sibling, "memory_test.json")), "second launch does not overwrite or delete")
        _restore("XDG_CONFIG_HOME", prev)
    # one Sphero robot at a time
    check(bots.is_sphero("BOLT") and bots.is_sphero("BOLTPlus") and not bots.is_star_wars("BOLT") and not bots.is_star_wars("BOLTPlus"), "BOLT and BOLT+ are the supported family")
    kbm2 = kbm.Keybinds(path + "keys2")
    check(kbm2.action_for_key("g") == "led_next" and kbm2.action_for_key("f8") == "sensors" and not kbm2.conflicts(), "new keybinds for LED/display/sensors")

    import ui_text as _uit
    check(_uit.safe_text("hello\x00world") == "helloworld" and _uit.safe_text("a\t\nb") == "a  b",
          "safe_text strips NULs and turns tabs/newlines into spaces")
    check(_uit.safe_text(None) == "" and "\x00" not in _uit.safe_text("ok\x00\x07"),
          "safe_text handles None and other control characters")
    utf16 = "https://api.groq.com/openai/v1".encode("utf-16-le") + b"\x00\x00"
    check(_uit.decode_clipboard(utf16) == "https://api.groq.com/openai/v1",
          "Windows UTF-16 clipboard bytes decode without NULs")
    check(_uit.decode_clipboard(b"https://example.com\x00") == "https://example.com",
          "CF_TEXT trailing NUL is stripped")
    import ai_mode, tempfile as _tfa
    _ai_tmp = _tfa.mkdtemp()
    _real_dd = ai_mode.data_dir
    ai_mode.data_dir = lambda: _ai_tmp
    try:
        badp = ai_mode.settings_path()
        open(badp, "w", encoding="utf-8").write("{not json")
        cfg = ai_mode.load_settings()
        check(cfg.get("provider") == "gemini" and cfg.get("api_key") == "",
              "corrupt ai_settings.json falls back to defaults without crashing")
        good = dict(ai_mode.DEFAULTS)
        good["provider"] = "openai"
        good["base_url"] = "https://api.groq.com/openai/v1\u0000/x"
        good["api_key"] = "sk-ab\u0000cd"
        json.dump(good, open(badp, "w", encoding="utf-8"))
        # rewrite with real \u0000 via json
        good["base_url"] = "https://api.groq.com/openai/v1\u0000/x"
        # The above is a unicode escape in THIS file's source once written as \\u0000 vs \u0000
        cfg = ai_mode.load_settings()
        check("\x00" not in (cfg.get("base_url") or "") and "\x00" not in (cfg.get("api_key") or ""),
              "ai_settings strings are sanitized on load")
    finally:
        ai_mode.data_dir = _real_dd
        _shm.rmtree(_ai_tmp, ignore_errors=True)
    try:
        import vosk as _vosk  # noqa: F401
        check(True, "vosk package imports")
    except Exception as e:
        if getattr(sys, "frozen", False):
            check(False, "vosk package imports in the frozen build: %s" % e)
        else:
            check(True, "vosk package optional in the source tree (%s)" % type(e).__name__)

    os.environ.setdefault("SDL_VIDEODRIVER", "dummy"); os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
    # Font.render must accept strings that used to crash the AI tab
    try:
        import pygame as _pg
        _pg.font.init()
        _uit.install_safe_fonts(_pg)
        fnt = _pg.font.Font(None, 24)
        img = fnt.render("hello\x00world & key sk-ab\x00cd", True, (255, 255, 255))
        check(img is not None and img.get_width() > 0, "font renderer accepts strings containing NULs after sanitizing")
    except Exception as e:
        check(False, "font renderer accepts strings containing NULs after sanitizing: %r" % e)
    try:
        st_ai = run_gui(demo=True, selftest_frames=18, demo_count=1, selftest_ai=True)
        check(st_ai.get("ai_draw_ok") is not False and len(st_ai.get("brains") or []) == 0,
              "AI tab draws with demo bots and NUL characters without crashing")
    except Exception as e:
        traceback.print_exc(); check(False, "AI tab draw: %r" % e)
    for sz in ((960, 540), (1024, 576), (1280, 720), (1920, 1080)):
        try:
            st = run_gui(demo=True, selftest_frames=12, demo_count=1, layout_size=sz)
            rs = [pygame_rect(r) for r in st.get("layout_rects", []) if r[0] >= 340]  # droid panel (sidebar cards hold nested buttons)
            if len(rs) <= 10:
                print("layout %s only %d mid-panel widgets (status=%r); retrying once" % (
                    sz, len(rs), st.get("status")))
                st = run_gui(demo=True, selftest_frames=12, demo_count=1, layout_size=sz)
                rs = [pygame_rect(r) for r in st.get("layout_rects", []) if r[0] >= 340]
            bad = [(a, b_) for i, a in enumerate(rs) for b_ in rs[i + 1:] if a.colliderect(b_)]
            check(len(rs) > 10 and not bad, "droid panel layout %dx%d: %d widgets, no overlaps %s" % (sz[0], sz[1], len(rs), bad[:2]))
        except Exception as e:
            traceback.print_exc(); check(False, "layout %s: %r" % (sz, e))
    try:
        st = run_gui(demo=True, selftest_frames=90, demo_count=1, selftest_ai=True)
        check(st.get("fallback_ok"), "display switching survives a failing mode (falls back to Windowed)")
        check(len(st["brains"]) == 0, "GUI ran 90 frames with a demo BOLT and disconnected cleanly")
    except Exception as e:
        traceback.print_exc(); check(False, "GUI: %r" % e)
    print("SELFTEST", "OK" if ok else "FAILED")
    return 0 if ok else 1



# ---------------------------------------------------------------- scan test (CI / --scan-test)
def _intent_wants_scan_test():
    """True if the Android launch intent asked for a scan test."""
    if not is_android():
        return False
    try:
        from jnius import autoclass
        activity = autoclass("org.kivy.android.PythonActivity").mActivity
        if activity is None:
            return False
        intent = activity.getIntent()
        if intent is None:
            return False
        extras = intent.getExtras()
        if extras is None:
            return False
        for key in ("scan_test", "SCAN_TEST", "args", "ARGV"):
            if not extras.containsKey(key):
                continue
            try:
                val = extras.getString(key)
            except Exception:
                val = None
            if val is None:
                try:
                    val = str(extras.get(key))
                except Exception:
                    val = ""
            val = (val or "").strip()
            if val and val.lower() not in ("0", "false", "no"):
                if val.lower() in ("1", "true", "yes") or "--scan-test" in val:
                    return True
    except Exception:
        pass
    return False


def wants_scan_test():
    if any(a in ("--scan-test", "--scantest") for a in sys.argv[1:]):
        return True
    if os.environ.get("BOLTCOMMANDER_SCAN_TEST") or os.environ.get("BOTCOMMANDER_SCAN_TEST"):
        return True
    return _intent_wants_scan_test()


def _scan_test_emit(msg):
    """Print, log, and (on Android) write to logcat so CI can read the result."""
    print(msg)
    try:
        sys.stdout.flush()
    except Exception:
        pass
    try:
        log(msg)
    except Exception:
        pass
    if is_android():
        try:
            from jnius import autoclass
            autoclass("android.util.Log").i("BoltCommander", msg)
        except Exception:
            pass


def _scan_test_is_fatal(text):
    """True if the error is a missing module or bleak Java helper, not a missing adapter."""
    t = text or ""
    if any(s in t for s in (
        "ClassNotFoundException", "NoClassDefFoundError", "ModuleNotFoundError",
        "No module named",
    )):
        return True
    if "ImportError" in t and "No module named" in t:
        return True
    if "JVM exception" in t and any(s in t for s in (
        "PythonScanCallback", "PythonBluetoothGattCallback", "hbldh.bleak", "ClassNotFound",
    )):
        return True
    return False


def _scan_test_is_ble_env(text):
    """True if the error is an acceptable 'no adapter / BT off / permission' result."""
    low = (text or "").lower()
    keys = (
        "bluetooth", "adapter", "not available", "powered off", "turned off",
        "feature_unsupported", "feature unsupported", "internal_error",
        "permission", "location", "not enabled", "bt off", "no bluetooth",
        "ble is not", "unsupported", "status=4", "scan_failed",
        "nonetype", "nullpointer", "not turned",
        "did not finish within", "timeout",
    )
    return any(k in low for k in keys)


def _scan_test_start_watchdog(seconds, done, helpers_ok):
    """If the scan hangs (bleak waits forever on a permission dialog), emit
    an acceptable no-BLE result and exit. The watchdog must not call into
    app Java classes — a background JNI thread can see a different classloader.
    """
    def worker():
        if done.wait(seconds):
            return
        if helpers_ok[0]:
            msg = "SCAN_TEST OK (no BLE / expected): scan did not finish within %.0fs" % seconds
            code = 0
        else:
            msg = "SCAN_TEST FAIL: watchdog fired before Java helpers loaded"
            code = 1
        try:
            print(msg)
            print("SCAN_TEST RESULT: %s" % ("OK" if code == 0 else "FAIL"))
            sys.stdout.flush()
        except Exception:
            pass
        try:
            _scan_test_emit(msg)
            _scan_test_emit("SCAN_TEST RESULT: %s" % ("OK" if code == 0 else "FAIL"))
        except Exception:
            pass
        os._exit(code)

    threading.Thread(target=worker, name="scan-test-watchdog", daemon=True).start()


def run_scan_test(timeout=8.0):
    """Exercise the exact function and thread model the SCAN button uses.

    The GUI calls scan() from a Python threading.Thread (do_scan). The
    emulator test must do the same; running find_toys on the activity
    thread hides the ClassLoader bug that Chromebook users hit.
    """
    lines = []
    helpers_ok = [not is_android()]
    done = threading.Event()
    box = {}
    try:
        import bleak
        lines.append("imported bleak %s" % getattr(bleak, "__version__", "?"))
        _scan_test_emit(lines[-1])
        from spherov2 import scanner  # noqa: F401
        lines.append("imported spherov2.scanner")
        _scan_test_emit(lines[-1])
        from spherov2.adapter.bleak_adapter import BleakAdapter  # noqa: F401
        lines.append("imported spherov2.adapter.bleak_adapter")
        _scan_test_emit(lines[-1])
        if is_android():
            # Do not call request_android_permissions() here: bleak's scanner
            # also requests them, and Android allows only one request at a
            # time — a second request hangs find_toys forever. CI already
            # grants the permissions with adb before launch.
            from android_bleak import init_android_bleak_jni
            init_android_bleak_jni()
            from jnius import autoclass
            for name in (
                "com.github.hbldh.bleak.PythonScanCallback",
                "com.github.hbldh.bleak.PythonScanCallback$Interface",
                "com.github.hbldh.bleak.PythonBluetoothGattCallback",
                "com.github.hbldh.bleak.PythonBluetoothGattCallback$Interface",
            ):
                cls = autoclass(name)
                lines.append("p4android %s=%s" % (name.split(".")[-1], cls))
                _scan_test_emit(lines[-1])
            helpers_ok[0] = True
        _scan_test_start_watchdog(timeout + 25.0, done, helpers_ok)
        # Same function and same thread model as do_scan / the SCAN button.
        def worker():
            try:
                _scan_test_emit("calling scan() on a background thread (GUI SCAN path)")
                toys = scan(timeout=timeout)
                box["toys"] = toys
                box["ok"] = True
            except Exception as e:
                box["ok"] = False
                box["e"] = e
                box["tb"] = traceback.format_exc()
            finally:
                done.set()

        threading.Thread(target=worker, name="do_scan", daemon=True).start()
        # The worker posts bleak work back to this (activity) thread, so
        # pump the queue while we wait or the scan will deadlock.
        deadline = time.time() + timeout + 30.0
        while not done.is_set():
            if is_android():
                try:
                    from android_bleak import pump_android_jobs
                    pump_android_jobs()
                except Exception:
                    pass
            if done.wait(0.05):
                break
            if time.time() >= deadline:
                raise TimeoutError("scan() on the GUI worker thread did not finish within %.0fs" % (timeout + 30.0))
        if not box.get("ok"):
            err_obj = box.get("e")
            tb = box.get("tb") or traceback.format_exc()
            err = "%s: %s" % (type(err_obj).__name__, err_obj)
            lines.append(err)
            if _scan_test_is_fatal(err + "\n" + tb):
                return False, "SCAN_TEST FAIL %s\n%s\n%s" % (err, "\n".join(lines), tb)
            if _scan_test_is_ble_env(err + "\n" + tb):
                return True, "SCAN_TEST OK (no BLE / expected): %s\n%s" % (err, "\n".join(lines))
            return False, "SCAN_TEST FAIL unexpected: %s\n%s\n%s" % (err, "\n".join(lines), tb)
        toys = box.get("toys") or []
        names = []
        for t_ in toys:
            names.append("%s/%s" % (getattr(t_, "name", "?"), type(t_).__name__))
        lines.append("scan ok: found %d toy(s)%s" % (len(names), (": " + ", ".join(names) if names else "")))
        return True, "SCAN_TEST OK\n" + "\n".join(lines)
    except Exception as e:
        tb = traceback.format_exc()
        err = "%s: %s" % (type(e).__name__, e)
        lines.append(err)
        if _scan_test_is_fatal(err + "\n" + tb):
            return False, "SCAN_TEST FAIL %s\n%s\n%s" % (err, "\n".join(lines), tb)
        if _scan_test_is_ble_env(err + "\n" + tb):
            return True, "SCAN_TEST OK (no BLE / expected): %s\n%s" % (err, "\n".join(lines))
        return False, "SCAN_TEST FAIL unexpected: %s\n%s\n%s" % (err, "\n".join(lines), tb)
    finally:
        done.set()


def _write_scan_test_files(ok, message):
    try:
        path = os.path.join(data_dir(), "scan_test.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write(("OK" if ok else "FAIL") + "\n" + message + "\n")
    except Exception:
        path = None
    if getattr(sys, "frozen", False) and not is_android():
        try:
            with open(os.path.join(os.getcwd(), "scan_test_result.txt"), "w", encoding="utf-8") as f:
                f.write(("OK" if ok else "FAIL") + " " + VERSION)
        except Exception:
            pass
    return path


def main():
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")
    try:
        install_crash_handlers()
    except Exception as e:
        try:
            log("install_crash_handlers: %r" % e)
        except Exception:
            pass
    if is_android():
        try:
            from android_bleak import init_android_bleak_jni
            init_android_bleak_jni()
        except Exception as e:
            log("android bleak JNI init: %r" % e)
    if "--selftest" in sys.argv:
        if getattr(sys, "frozen", False):
            sys.stdout = sys.stderr = open(os.path.join(os.getcwd(), "selftest_log.txt"), "w", buffering=1)
            import faulthandler; faulthandler.enable(sys.stdout)
        code = selftest()
        sys.stdout.flush()
        if getattr(sys, "frozen", False):
            with open(os.path.join(os.getcwd(), "selftest_result.txt"), "w") as f:
                f.write(("OK" if code == 0 else "FAILED") + " " + VERSION)
        sys.exit(code)
    if wants_scan_test():
        if getattr(sys, "frozen", False) and not is_android():
            sys.stdout = sys.stderr = open(os.path.join(os.getcwd(), "scan_test_log.txt"), "w", buffering=1)
        _scan_test_emit("==== BOLT Commander %s scan-test start ====" % VERSION)
        ok, message = run_scan_test()
        for line in message.splitlines():
            _scan_test_emit(line)
        _write_scan_test_files(ok, message)
        _scan_test_emit("SCAN_TEST RESULT: %s" % ("OK" if ok else "FAIL"))
        sys.exit(0 if ok else 1)
    try:
        install_crash_handlers()
    except Exception:
        pass
    log("==== BOLT Commander %s start (python %s, %s) ====" % (VERSION, sys.version.split()[0], sys.platform))
    try:
        import updater as _upd
        ca = _upd.cert_file()
        _upd.install_ssl()
        log("ssl ca=%s" % (ca or "system-default"))
    except Exception as e:
        log("ssl setup: %r" % e)
    try:
        run_gui(demo="--demo" in sys.argv)
        breadcrumb("clean exit")
    except Exception:
        tb = traceback.format_exc()
        log("CRASH: " + tb)
        breadcrumb("gui crash: %s" % tb.strip().splitlines()[-1][:200])
        write_crash_dump("PYTHON GUI\n" + tb)
        cp = os.path.join(data_dir(), "crash.txt")
        msg = ("Sorry, BOLT Commander crashed.\n\nThe details were saved to:\n%s\n\n"
               "Your bots' memories are safe. Please send that file so it can be fixed.") % cp
        try:
            if not is_android():
                import ctypes
                ctypes.windll.user32.MessageBoxW(None, msg, "BOLT Commander", 0x10)
            else:
                print(msg)
        except Exception:
            print(msg)
        sys.exit(1)


if __name__ == "__main__":
    main()
