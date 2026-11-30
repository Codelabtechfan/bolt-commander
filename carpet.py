"""Surface presets and standstill-launch ramps for ball-shaped Sphero robots.

The app used to send the full target speed on the first drive packet from a
standstill. On carpet the shell can stick, the inner cart climbs the wall and
does a 'rolly polly' (full backward loop), then later the shell breaks free
and shoots off because the commanded speed was already high. Low residual
speeds also make the motors buzz without moving the shell.

This module:

* Always ramps from standstill on every surface (that 0-to-max jump was an
  app bug, not just a carpet problem).
* On Carpet / Rug (and more gently Outdoors): start at a breakaway speed
  above the stall band, climb slowly, and once the locator shows the shell
  is actually rolling, ramp smoothly to the target. Skip near-stall speeds
  that only vibrate. If IMU pitch/roll passes the tip threshold while the
  shell (locator) is still nearly stopped, cut speed, re-stabilise, sit
  still, then retry with a gentler ramp.
* Reverse uses a lower speed cap and gentler accel than forward. A change
  of direction decelerates to a stop, pauses briefly, then launches the
  other way so the cart cannot flip (the "roly poly") mid-reverse.
"""
import math
import time

# Spherical / ball chassis. Ollie is two-wheeled, RVR is a tank, R2 walks.
BALL_MODELS = ("BB8", "BB9E", "BOLT", "BOLTPlus", "Mini", "Sprk2", "Sphero")

PRESETS = ("hard", "carpet", "rug", "outdoor")
LABELS = {
    "hard": "Hard floor",
    "carpet": "Carpet",
    "rug": "Rug",
    "outdoor": "Outdoor",
}

# All speeds below are in the robot's 0-255 command units unless noted.
# Accel/decel are units per second. Locator / velocity thresholds are cm/s.
SETTINGS = {
    # Short launch ramp so we never slam 0 -> max. No stall-band skip (creep
    # is useful on a hard floor). Tip cut is a safety net only.
    "hard": {
        "cap": 1.00,
        "launch_start": 28,
        "launch_accel": 360,
        "cruise_accel": 480,
        "decel": 520,
        "stall_min": 0,
        "rolling_cm_s": 6.0,
        "flip_deg": 60.0,
        "settle_s": 0.35,
        "retry": False,
        "max_turn_at_cap": 180,
        "max_turn_at_rest": 720,
        "reverse_cap": 0.70,
        "reverse_launch_accel": 200,
        "reverse_cruise_accel": 260,
        "dir_change_pause_s": 0.16,
    },
    # Footage-driven: slow launch, stall skip, pitch+locator cut, gentler retry.
    "carpet": {
        "cap": 0.55,
        "launch_start": 42,
        "launch_accel": 55,
        "cruise_accel": 140,
        "decel": 200,
        "stall_min": 38,
        "rolling_cm_s": 8.0,
        "flip_deg": 50.0,
        "settle_s": 0.70,
        "retry": True,
        "retry_start_scale": 0.75,
        "retry_accel_scale": 0.60,
        "min_launch_start": 40,
        "min_launch_accel": 22,
        "max_turn_at_cap": 70,
        "max_turn_at_rest": 540,
        "reverse_cap": 0.40,
        "reverse_launch_accel": 36,
        "reverse_cruise_accel": 90,
        "dir_change_pause_s": 0.22,
    },
    # Deeper pile: start similarly, climb even slower, tip a bit earlier.
    "rug": {
        "cap": 0.45,
        "launch_start": 40,
        "launch_accel": 36,
        "cruise_accel": 100,
        "decel": 180,
        "stall_min": 36,
        "rolling_cm_s": 8.0,
        "flip_deg": 45.0,
        "settle_s": 0.85,
        "retry": True,
        "retry_start_scale": 0.80,
        "retry_accel_scale": 0.55,
        "min_launch_start": 38,
        "min_launch_accel": 16,
        "max_turn_at_cap": 55,
        "max_turn_at_rest": 540,
        "reverse_cap": 0.32,
        "reverse_launch_accel": 24,
        "reverse_cruise_accel": 70,
        "dir_change_pause_s": 0.25,
    },
    "outdoor": {
        "cap": 0.80,
        "launch_start": 36,
        "launch_accel": 200,
        "cruise_accel": 280,
        "decel": 320,
        "stall_min": 20,
        "rolling_cm_s": 8.0,
        "flip_deg": 55.0,
        "settle_s": 0.50,
        "retry": True,
        "retry_start_scale": 0.80,
        "retry_accel_scale": 0.70,
        "min_launch_start": 32,
        "min_launch_accel": 40,
        "max_turn_at_cap": 120,
        "max_turn_at_rest": 600,
        "reverse_cap": 0.60,
        "reverse_launch_accel": 140,
        "reverse_cruise_accel": 200,
        "dir_change_pause_s": 0.18,
    },
}


def is_ball(model):
    return model in BALL_MODELS


def normalize_preset(value, carpet_on=None):
    """Map a saved value (or an old carpet-mode flag) to a preset key."""
    if isinstance(value, str):
        v = value.strip().lower().replace(" ", "_").replace("-", "_")
        aliases = {
            "hard": "hard",
            "hard_floor": "hard",
            "floor": "hard",
            "off": "hard",
            "none": "hard",
            "living": "hard",
            "living_room": "hard",
            "livingroom": "hard",
            "carpet": "carpet",
            "rug": "rug",
            "mat": "rug",
            "outdoor": "outdoor",
            "outdoors": "outdoor",
            "grass": "outdoor",
            "outside": "outdoor",
        }
        if v in aliases:
            return aliases[v]
    if carpet_on is True or (isinstance(carpet_on, str) and carpet_on.strip().lower() in ("1", "true", "yes", "on")):
        return "carpet"
    return "hard"



def next_preset(current):
    """Cycle hard -> carpet -> rug -> outdoor -> hard."""
    cur = normalize_preset(current)
    i = PRESETS.index(cur) if cur in PRESETS else 0
    return PRESETS[(i + 1) % len(PRESETS)]


def preset_settings(preset):
    return SETTINGS[normalize_preset(preset)]


def _axis(obj, *names):
    if obj is None:
        return None
    if isinstance(obj, dict):
        for n in names:
            if n in obj and obj[n] is not None:
                try:
                    return float(obj[n])
                except (TypeError, ValueError):
                    return None
        return None
    for n in names:
        if hasattr(obj, n):
            try:
                v = getattr(obj, n)
                return None if v is None else float(v)
            except (TypeError, ValueError):
                return None
    if isinstance(obj, (list, tuple)) and len(obj) >= 1:
        try:
            return float(obj[0])
        except (TypeError, ValueError):
            return None
    return None


def heading_delta(src, dst):
    return (dst - src + 180) % 360 - 180


def _vector_mag(obj, xname="x", yname="y"):
    x = _axis(obj, xname)
    y = _axis(obj, yname)
    if x is None and y is None:
        return None
    return math.hypot(x or 0.0, y or 0.0)


def pitch_roll(sensors):
    """IMU forward/back and left/right tilt in degrees, or (None, None)."""
    if not sensors:
        return None, None
    imu = sensors.get("imu") if isinstance(sensors, dict) else None
    return _axis(imu, "pitch"), _axis(imu, "roll")


def tilt_deg(sensors):
    p, r = pitch_roll(sensors)
    if p is None and r is None:
        # Fall back to accelerometer: horizontal g with a weak Z is a tip.
        accel = sensors.get("accel") if isinstance(sensors, dict) else None
        ax = _axis(accel, "x")
        ay = _axis(accel, "y")
        az = _axis(accel, "z")
        if ax is None and ay is None and az is None:
            return None
        ax, ay, az = ax or 0.0, ay or 0.0, az if az is not None else 1.0
        horiz = math.hypot(ax, ay)
        return math.degrees(math.atan2(horiz, abs(az) if az != 0 else 1e-6))
    vals = [abs(v) for v in (p, r) if v is not None]
    return max(vals) if vals else None


def encoder_speed(sensors):
    """Wheel/encoder velocity magnitude in cm/s, or None if unreported."""
    if not sensors:
        return None
    return _vector_mag(sensors.get("velocity") if isinstance(sensors, dict) else None)


def locator_xy(sensors):
    if not sensors or not isinstance(sensors, dict):
        return None, None
    loc = sensors.get("locator")
    return _axis(loc, "x"), _axis(loc, "y")


class SurfaceAssist:
    """Per-bot filter sitting in front of d.drive().

    Applies a standstill launch ramp on every preset. Carpet / Rug add stall
    avoidance, locator-based traction detection and a tip cut + gentler retry.
    """

    def __init__(self):
        self.out_speed = 0.0
        self.out_heading = 0.0
        self.phase = "idle"          # idle | launch | rolling | settle
        self.reason = ""
        self.hold_until = 0.0
        self.retries = 0
        self.launch_start = None
        self.launch_accel = None
        self._loc_xy = None
        self._loc_t = None
        self._announced = False

    def reset(self):
        self.out_speed = 0.0
        self.phase = "idle"
        self.reason = ""
        self.hold_until = 0.0
        self.retries = 0
        self.launch_start = None
        self.launch_accel = None
        self._loc_xy = None
        self._loc_t = None
        self._announced = False

    def shell_speed(self, sensors, now, dt):
        """How fast the shell itself is translating, in cm/s.

        Prefers locator (position) over motor-encoder velocity: during a flip
        the wheels can spin inside a stuck shell, so encoder speed lies.
        """
        lx, ly = locator_xy(sensors)
        if lx is not None or ly is not None:
            xy = (lx or 0.0, ly or 0.0)
            prev, t_prev = self._loc_xy, self._loc_t
            self._loc_xy, self._loc_t = xy, now
            if prev is not None and t_prev is not None:
                elapsed = now - t_prev
                if elapsed <= 0:
                    elapsed = dt if dt > 0 else 0.05
                return math.hypot(xy[0] - prev[0], xy[1] - prev[1]) / elapsed
            return 0.0
        # No locator: do not trust encoder speed as "the shell is rolling".
        return None

    def _prepare_launch(self, cfg, gentler=False, reverse=False):
        start = cfg["launch_start"]
        accel = cfg.get("reverse_launch_accel", cfg["launch_accel"]) if reverse else cfg["launch_accel"]
        if gentler or self.retries:
            scale_s = cfg.get("retry_start_scale", 0.75)
            scale_a = cfg.get("retry_accel_scale", 0.6)
            for _ in range(max(1, self.retries) if gentler or self.retries else 0):
                start *= scale_s
                accel *= scale_a
            start = max(cfg.get("min_launch_start", cfg["stall_min"] or 0), start)
            accel = max(cfg.get("min_launch_accel", 16), accel)
        stall = cfg["stall_min"]
        if stall and start < stall:
            start = stall
        self.launch_start = start
        self.launch_accel = accel
        self.phase = "launch"
        self.reason = "launch" if self.retries == 0 else "retry %d" % self.retries

    def _skip_stall(self, speed, cfg, target):
        """Avoid near-stall values that only vibrate the shell on pile."""
        stall = cfg["stall_min"]
        if not stall:
            return speed
        sign = 1 if speed >= 0 else -1
        if abs(speed) <= 0.5:
            return 0.0
        if abs(speed) < stall:
            if abs(target) >= stall:
                return sign * float(stall)
            return 0.0
        return speed

    def _slew_heading(self, heading, dt, cfg, cap_units):
        if self.out_heading is None:
            self.out_heading = heading
            return heading
        delta = heading_delta(self.out_heading, heading)
        if dt <= 0:
            self.out_heading = heading % 360
            return self.out_heading
        frac = min(1.0, abs(self.out_speed) / max(1.0, cap_units or 255))
        max_turn = cfg["max_turn_at_rest"] + (cfg["max_turn_at_cap"] - cfg["max_turn_at_rest"]) * frac
        limit = max_turn * dt
        if abs(delta) > limit:
            delta = limit if delta > 0 else -limit
        self.out_heading = (self.out_heading + delta) % 360
        return self.out_heading

    def step(self, dt, heading, target, sensors=None, preset="hard", now=None, restabilize=None):
        """Return (heading, speed, info) after applying the current preset.

        `target` is the already-signed command from the keyboard / pad /
        Force Band / autopilot. `info` is a short status string for the UI.
        """
        now = time.time() if now is None else now
        dt = 0.0 if dt is None else max(0.0, float(dt))
        cfg = preset_settings(preset)
        cap_units = max(1.0, float(cfg["cap"]) * 255.0)
        try:
            target = float(target)
        except (TypeError, ValueError):
            target = 0.0
        if target > cap_units:
            target = cap_units
        else:
            rev_cap = max(1.0, float(cfg.get("reverse_cap", cfg["cap"])) * 255.0)
            if target < -rev_cap:
                target = -rev_cap
        # A command inside the stall band cannot overcome carpet static friction;
        # sending it just makes the motors buzz. Treat it as "stop".
        if cfg["stall_min"] and 0 < abs(target) < cfg["stall_min"]:
            target = 0.0
            self.reason = "stall skip" if abs(self.out_speed) < 1 else self.reason

        heading = float(heading) % 360
        heading = self._slew_heading(heading, dt, cfg, cap_units)

        shell = self.shell_speed(sensors, now, dt)
        wheels = encoder_speed(sensors)
        tilt = tilt_deg(sensors)
        moving = shell is not None and shell >= cfg["rolling_cm_s"]
        shell_still = shell is None or shell < cfg["rolling_cm_s"]

        # Tip / flip: cart pitching over while the shell itself isn't going anywhere.
        if (tilt is not None and tilt >= cfg["flip_deg"] and shell_still
                and (abs(self.out_speed) > 1 or abs(target) > 1)
                and self.phase != "settle"):
            self.out_speed = 0.0
            self.phase = "settle"
            self.hold_until = now + cfg["settle_s"]
            self.reason = "cart tipping"
            if cfg.get("retry"):
                self.retries += 1
            if callable(restabilize):
                try:
                    restabilize()
                except Exception:
                    pass
            return heading, 0, self.reason

        if self.phase == "settle":
            if now < self.hold_until:
                self.out_speed = 0.0
                return heading, 0, "settling"
            # Ready to try again (or go idle if the user has let go).
            if abs(target) < 1:
                self.phase = "idle"
                self.retries = 0
                self.launch_start = self.launch_accel = None
                self.reason = ""
                return heading, 0, ""
            if cfg.get("retry"):
                self._prepare_launch(cfg, gentler=True, reverse=(target < 0))
            else:
                self.retries = 0
                self._prepare_launch(cfg, gentler=False, reverse=(target < 0))

        want_sign = 0 if abs(target) < 1 else (1 if target > 0 else -1)
        have_sign = 0 if abs(self.out_speed) < 1 else (1 if self.out_speed > 0 else -1)
        pause = float(cfg.get("dir_change_pause_s", 0.15) or 0.0)

        if self.phase == "dir_pause":
            if now < self.hold_until:
                self.out_speed = 0.0
                return heading, 0, "dir change"
            if abs(target) < 1:
                self.phase = "idle"
                self.retries = 0
                self.launch_start = self.launch_accel = None
                self.reason = ""
                return heading, 0, ""
            self._prepare_launch(cfg, gentler=True, reverse=(target < 0))
            # Fall through to launch / slew toward the new target.

        elif have_sign and want_sign and have_sign != want_sign:
            # Opposite direction: come to a stop, pause, then launch the other way.
            # Never slam from +speed to -speed in one frame (cart flip / roly poly).
            step = cfg["decel"] * dt
            if abs(self.out_speed) > max(cfg["stall_min"], 8) and step > 0 and abs(self.out_speed) > step:
                self.out_speed -= step if self.out_speed > 0 else -step
                self.out_speed = self._skip_stall(self.out_speed, cfg, 0.0)
                self.reason = "slow to reverse"
                return heading, int(round(self.out_speed)), self.reason
            self.out_speed = 0.0
            self.phase = "dir_pause"
            self.hold_until = now + pause
            self.reason = "dir change"
            return heading, 0, self.reason

        if abs(target) < 1:
            # Smooth stop; drop through the stall band straight to 0.
            if abs(self.out_speed) <= max(cfg["stall_min"], 8) or cfg["decel"] <= 0:
                self.out_speed = 0.0
            else:
                step = cfg["decel"] * dt
                if abs(self.out_speed) <= step:
                    self.out_speed = 0.0
                else:
                    self.out_speed -= step if self.out_speed > 0 else -step
                    self.out_speed = self._skip_stall(self.out_speed, cfg, 0.0)
            if abs(self.out_speed) < 0.5:
                self.out_speed = 0.0
                self.phase = "idle"
                self.retries = 0
                self.launch_start = self.launch_accel = None
                self.reason = ""
            return heading, int(round(self.out_speed)), self.reason

        # Traction: the shell itself is moving — climb to target smoothly,
        # never jump to an already-high command (the "shoots off" case).
        if moving:
            self.phase = "rolling"
            self.reason = "rolling"
            self.retries = 0
            accel = cfg.get("reverse_cruise_accel", cfg["cruise_accel"]) if target < 0 else cfg["cruise_accel"]
        else:
            # Still stuck or just starting: launch-from-standstill profile.
            reverse = target < 0
            if self.phase not in ("launch", "rolling"):
                self._prepare_launch(cfg, gentler=False, reverse=reverse)
            elif self.phase == "rolling" and shell_still:
                # Lost traction mid-run (hit a thicker patch). Re-launch gently.
                self._prepare_launch(cfg, gentler=bool(cfg.get("retry")), reverse=reverse)
            accel = self.launch_accel if self.launch_accel is not None else (
                cfg.get("reverse_launch_accel", cfg["launch_accel"]) if reverse else cfg["launch_accel"])
            # First command of a launch: start at the breakaway speed, not 0
            # and not the full target.
            if abs(self.out_speed) < 1:
                sign = 1 if target >= 0 else -1
                self.out_speed = sign * float(self.launch_start or cfg["launch_start"])
                self.out_speed = self._skip_stall(self.out_speed, cfg, target)
                # Do not also apply this frame's accel — that would overshoot
                # the carefully chosen start on a long dt.
                return heading, int(round(self.out_speed)), self.reason

        # Rate-limit toward the (already capped) target.
        # Use decel when slowing down so a release still stops promptly.
        gap = target - self.out_speed
        if gap == 0:
            cmd = target
        else:
            slowing = abs(target) < abs(self.out_speed) - 0.5
            rate = cfg["decel"] if slowing else accel
            step = rate * dt
            if abs(gap) <= step:
                cmd = target
            else:
                cmd = self.out_speed + (step if gap > 0 else -step)
        cmd = self._skip_stall(cmd, cfg, target)
        # Never exceed the current target in magnitude while launching — the
        # cruise phase may still climb up to it, but a launch must not jump past.
        if self.phase == "launch" and abs(cmd) > abs(target):
            cmd = target
        self.out_speed = cmd
        return heading, int(round(self.out_speed)), self.reason


# Back-compat name used in earlier notes.
CarpetAssist = SurfaceAssist
