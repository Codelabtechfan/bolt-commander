"""BOLT Commander modes. Each mode's step(dt, brain) returns (heading, speed) or None when finished.
Drive (free roam) input is in drive_from_keyboard / drive_from_pad so it can be changed on its own."""
import json, math, os, random, time

MODES = ["Drive", "AI", "Path"]  # Drive, AI (replaces Patrol), Draw & Drive
MODE_LABELS = {"Drive": "Drive", "AI": "AI", "Path": "Draw & Drive"}


# ------------------------------------------------------------ Drive (free roam)
class DriveSettings:
    turn_rate = 140      # degrees per second when turning with keys
    boost = 1.5          # Shift multiplier
    deadzone = 0.25      # stick deadzone
    reverse_hold = 0.38  # |axis| needed to flip forward/back (hysteresis)


def throttle_with_hysteresis(axis, prev_sign=0, deadzone=0.25, hold=0.38):
    """Map a -1..1 axis (positive = forward) to a throttle, with a reverse deadband.

    Small jitter around 0 must not flip the sign. Once we are in a direction,
    the stick has to pass `hold` (wider than `deadzone`) the other way before
    we switch; otherwise we treat it as a stop and remember the last sign.
    Returns (throttle in -1..1, new_sign) where new_sign is -1, 0, or 1.
    """
    try:
        axis = float(axis)
    except (TypeError, ValueError):
        return 0.0, int(prev_sign or 0)
    if abs(axis) <= deadzone:
        return 0.0, int(prev_sign or 0)
    sign = 1 if axis > 0 else -1
    prev = int(prev_sign or 0)
    if prev and sign != prev and abs(axis) < hold:
        return 0.0, prev
    throttle = max(-1.0, min(1.0, axis))
    return throttle, sign


def drive_from_stick(x, y, base_heading, max_speed, s=DriveSettings, in_place_reverse=False,
                     prev_sign=0, dt=0.0, boost=1.0):
    """Translate a stick (x right, y down, pygame/screen space) into a drive command.

    Returns (new_base, heading, speed, had_input, sign). sign is the hysteresis
    memory for the next frame. had_input is False when the stick is idle.

    When in_place_reverse is True (BOLT / BOLT+), Y is a signed throttle at the
    current heading and X turns that heading — going backwards does not spin
    the aim 180°. Star Wars droids keep point-to-go (stick direction = heading,
    always a positive speed).
    """
    try:
        x, y = float(x), float(y)
    except (TypeError, ValueError):
        return float(base_heading) % 360, float(base_heading) % 360, 0, False, int(prev_sign or 0)
    mag = math.hypot(x, y)
    boost = 1.0 if boost is None else max(0.0, float(boost))
    base = float(base_heading) % 360
    if in_place_reverse:
        # Car-style: X turns, Y (up = forward) is signed speed.
        turning = abs(x) > s.deadzone
        if turning and dt:
            base = (base + x * s.turn_rate * dt) % 360
        throttle, sign = throttle_with_hysteresis(-y, prev_sign, s.deadzone, s.reverse_hold)
        if abs(throttle) <= 1e-6 and not turning:
            return base, base, 0, False, sign
        return base, base, throttle * max_speed * boost, True, sign
    if mag <= s.deadzone:
        return base, base, 0, False, int(prev_sign or 0)
    heading = (base + math.degrees(math.atan2(x, -y))) % 360
    speed = min(1.0, mag) * max_speed * boost
    return base, heading, speed, True, 1


def drive_from_keyboard(k, K, base_heading, max_speed, dt, s=DriveSettings, kb=None,
                        in_place_reverse=False):
    """k = pygame key state, K = pygame module, kb = Keybinds. Returns (new_base_heading, heading, speed, had_input)."""
    if kb is None:
        import keybinds, tempfile
        kb = keybinds.Keybinds(os.path.join(tempfile.gettempdir(), "_dc_default_keys.json"))
    key_code = getattr(getattr(K, "key", None), "key_code", None)
    p = lambda a: kb.pressed(a, k, key_code)
    fwd = p("up") - p("down")
    turn = p("right") - p("left")
    boost = p("boost")
    base = (base_heading + turn * s.turn_rate * dt) % 360
    h, sp = base, 0
    if fwd:
        sp = max_speed * (s.boost if boost else 1)
        if fwd < 0:
            if in_place_reverse:
                sp = -abs(sp)
            else:
                h = (h + 180) % 360
    if p("stop"):
        sp = 0
    return base, h, sp, bool(fwd or turn or p("stop"))


def drive_from_pad(j, base_heading, max_speed, s=DriveSettings, in_place_reverse=False,
                   prev_sign=0, dt=0.0):
    """Returns (new_base, heading, speed, had_input, sign) or None if stick is centred."""
    x, y = j.get_axis(0), j.get_axis(1)
    rt = (j.get_axis(5) + 1) / 2 if j.get_numaxes() > 5 else 0
    lt = (j.get_axis(4) + 1) / 2 if j.get_numaxes() > 4 else 0
    boost = 1 + 0.6 * rt - 0.5 * lt
    base, heading, speed, had, sign = drive_from_stick(
        x, y, base_heading, max_speed, s=s, in_place_reverse=in_place_reverse,
        prev_sign=prev_sign, dt=dt, boost=boost)
    if not had:
        return None
    return base, heading, speed, had, sign


# ------------------------------------------------------------ AI free roam (gentle wander while AI mode is on)
class AiRoamMode:
    """Slow wander used only when 'Free roam in AI mode' is on.

    Yields to a manual stick/keys without leaving AI mode, and is paused
    while the bot is answering Hey BOLT. Collision (bump) makes it back up
    and turn away. Speeds stay low so the carpet launch ramp can keep up.
    """
    name = "AI roam"
    yields_to_driver = True
    yields_to_ai = True

    def __init__(self, brain):
        self.b = brain
        self.phase, self.t = "pause", 0.4
        h = getattr(getattr(brain, "d", None), "heading", None)
        self.heading = float(h) if h is not None else random.uniform(0, 360)
        self.speed = 0
        self.paused = False
        brain.roam_bump = False
        brain.patrol_bump = False  # leftover alias some bump paths still set

    def step(self, dt, brain):
        if self.paused or getattr(brain, "ai_lock", False):
            return (self.heading, 0)
        self.t -= dt
        bumped = getattr(brain, "roam_bump", False) or getattr(brain, "patrol_bump", False)
        if bumped:
            brain.roam_bump = False
            brain.patrol_bump = False
            self.phase, self.t = "backup", 0.7
            self.heading = (self.heading + 180) % 360
            try:
                brain.say("%s turns away from a bump." % brain.d.name)
            except Exception:
                pass
        if self.t <= 0:
            if self.phase == "backup":
                self.heading = (self.heading + random.choice([-1, 1]) * random.uniform(70, 130)) % 360
                self.phase, self.t = "wander", random.uniform(2.0, 4.0)
            elif self.phase == "wander" and random.random() < 0.25:
                self.phase, self.t = "pause", random.uniform(1.2, 2.8)
            else:
                self.phase, self.t = "wander", random.uniform(2.0, 4.5)
                self.heading = (self.heading + random.uniform(-80, 80)) % 360
        if self.phase == "pause":
            return (self.heading, 0)
        # Gentle: well under the old patrol cap of 140, and easy on carpet.
        speed = 42 if self.phase == "backup" else 56
        return (self.heading, speed)


# ------------------------------------------------------------ Path (draw to drive)
class PathMode:
    """Follows a drawn path with roll timing. 1 canvas pixel ~ CM_PER_PX cm; SPEED ~ CM_PER_SEC."""
    name = "Path"
    SPEED, CM_PER_SEC, CM_PER_PX = 70, 45.0, 1.0

    def __init__(self, brain, points):
        self.segs = path_to_segments(points, self.CM_PER_PX, self.CM_PER_SEC)
        self.i, self.t = 0, self.segs[0][1] if self.segs else 0
        self.last_h = 0

    def step(self, dt, brain):
        if self.i >= len(self.segs):
            return None
        h, dur = self.segs[self.i]
        self.t -= dt
        if self.t <= 0:
            self.i += 1
            if self.i < len(self.segs):
                self.t = self.segs[self.i][1]
        self.last_h = h
        return (h, self.SPEED)


def simplify(points, min_dist=12):
    out = []
    for p in points:
        if not out or math.hypot(p[0] - out[-1][0], p[1] - out[-1][1]) >= min_dist:
            out.append(p)
    return out


def path_to_segments(points, cm_per_px=1.0, cm_per_sec=45.0):
    """Screen points -> [(heading_deg, seconds)]. Up on screen = heading 0 (droid's forward/aim)."""
    pts = simplify(points)
    segs = []
    for a, b in zip(pts, pts[1:]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        d = math.hypot(dx, dy)
        if d < 1:
            continue
        segs.append((math.degrees(math.atan2(dx, -dy)) % 360, d * cm_per_px / cm_per_sec))
    return segs


# ------------------------------------------------------------ Record & playback
def rec_dir():
    from droid_commander import data_dir
    d = os.path.join(data_dir(), "recordings")
    os.makedirs(d, exist_ok=True)
    return d


class Recorder:
    def __init__(self):
        self.recording = False
        self.events = []  # (t, "drive", heading, speed) | (t, "emote", label)
        self.t0 = 0
        self._last = None

    def start(self):
        self.recording, self.events, self.t0, self._last = True, [], time.time(), None

    def stop(self):
        self.recording = False
        if self._last is not None and self._last[1]:
            self.events.append((time.time() - self.t0, "drive", self._last[0], 0))

    def tick(self, heading, speed):
        if not self.recording:
            return
        cur = (int(heading), int(speed))
        if cur != self._last:
            self.events.append((round(time.time() - self.t0, 3), "drive", cur[0], cur[1]))
            self._last = cur

    def emote(self, label):
        if self.recording:
            self.events.append((round(time.time() - self.t0, 3), "emote", label))

    @property
    def length(self):
        return self.events[-1][0] if self.events else 0

    def save(self, name=None):
        name = name or time.strftime("rec_%Y%m%d_%H%M%S")
        path = os.path.join(rec_dir(), name + ".json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"events": self.events}, f)
        return path

    def load(self, path):
        with open(path, encoding="utf-8") as f:
            self.events = [tuple(e) for e in json.load(f)["events"]]


def list_recordings():
    d = rec_dir()
    return sorted((os.path.join(d, f) for f in os.listdir(d) if f.endswith(".json")), key=os.path.getmtime, reverse=True)


class PlaybackMode:
    name = "Playback"

    def __init__(self, brain, events):
        self.ev, self.i, self.t, self.cur = list(events), 0, 0.0, (0, 0)

    def step(self, dt, brain):
        self.t += dt
        while self.i < len(self.ev) and self.ev[self.i][0] <= self.t:
            e = self.ev[self.i]
            if e[1] == "drive":
                self.cur = (e[2], e[3])
            elif e[1] == "emote":
                brain.d.emote(e[2])
            self.i += 1
        if self.i >= len(self.ev):
            return None
        return self.cur
