"""Sphero BOLT / BOLT+ catalogue, capabilities, and small UI helpers for BOLT Commander.

This app supports only the original Sphero BOLT and Sphero BOLT+, with equal
support and no bias. Shared helpers from Bot Commander are kept; other Sphero
and Star Wars models are not scanned or shown in the UI.
"""
import os

# ---------------------------------------------------------------------------
# Families and pretty names
# ---------------------------------------------------------------------------
STAR_WARS = ("BB8", "BB9E", "R2D2", "R2Q5")  # not offered in this app; kept for shared helpers
SPHERO_MODELS = ("BOLT", "BOLTPlus")
ALL_MODELS = SPHERO_MODELS

PRETTY = {
    "BOLT": "Sphero BOLT", "BOLTPlus": "Sphero BOLT+",
}

# BLE advertised-name prefixes used by the official toys (and our scanner).
PREFIXES = {
    "BOLT": ("SB-",), "BOLTPlus": ("BP-",),
}

# Sensors a model is known to have. "try" means we enable/read it and grey it
# out only if the hardware never returns a value.
_ALL = ALL_MODELS
_BOLT = ("BOLT", "BOLTPlus")
SENSOR_KEYS = (
    ("accel", "Accelerometer", "g", _ALL),
    ("gyro", "Gyroscope", "deg/s", _ALL),
    ("imu", "Orientation (IMU)", "deg", _ALL),
    ("locator", "Locator / position", "cm", _ALL),
    ("velocity", "Velocity", "cm/s", _ALL),
    ("compass", "Compass", "deg", _BOLT),
    ("light", "Ambient light", "lux", _BOLT),
    ("ir", "Infrared (send / receive)", "", _BOLT),
    ("collision", "Collision detection", "", _ALL),
    ("battery", "Battery", "%", _ALL),
)

LED_COLORS = [
    ("Teal", (0, 200, 180)), ("Blue", (0, 120, 255)), ("Green", (0, 220, 80)),
    ("Yellow", (255, 200, 0)), ("Orange", (255, 140, 0)), ("Red", (255, 40, 40)),
    ("Pink", (255, 80, 180)), ("Purple", (160, 80, 255)), ("White", (255, 255, 255)),
    ("Off", (0, 0, 0)),
]


def pretty(model):
    return PRETTY.get(model, model)


def is_star_wars(model):
    return model in STAR_WARS


def uses_true_reverse(model):
    """BOLT / BOLT+: reverse in place with DriveFlags.BACKWARD, same heading."""
    return model in ("BOLT", "BOLTPlus")


def is_sphero(model):
    return model in SPHERO_MODELS


def has_matrix(model):
    """True if the bot can show custom drawings via the 8x8 matrix (or emulator)."""
    return model in ("BOLT", "BOLTPlus")


def has_lcd(model):
    """True for the BOLT+ 128x128 LCD (native full-screen display)."""
    return model == "BOLTPlus"


def display_spec(model):
    """How the display drawer should look and what it can actually send.

    BOLT has a real 8x8 RGB LED matrix; every cell is a LED we can set.

    BOLT+ has a 128x128 LCD. Sphero's own docs say a full custom bitmap
    (16,384 pixels per frame) is not sent over Bluetooth — built-in images
    and animations live on the robot, and custom drawings use the official
    8x8 matrix emulator (64 colour circles on the LCD). Both are full RGB.
    """
    if model == "BOLT":
        return {
            "kind": "matrix", "title": "BOLT 8x8 LED matrix",
            "width": 8, "height": 8, "native_width": 8, "native_height": 8,
            "color": "rgb", "style": "leds",
            "note": "Each cell is a real RGB LED.",
        }
    if model == "BOLTPlus":
        return {
            "kind": "lcd", "title": "BOLT+ 128x128 LCD",
            "width": 128, "height": 128, "native_width": 128, "native_height": 128,
            "color": "rgb", "style": "lcd",
            "note": "The editor is 128x128 at full RGB, matching the LCD. Sphero does not accept a custom 128x128 bitmap over Bluetooth (too much data), so live preview and playback are sent through the official 8x8 matrix emulator (64 colour circles). Designs are saved at 128x128.",
        }
    return None


def has_ir(model):
    return model in _BOLT


def has_compass(model):
    return model in _BOLT


def has_body_leds(model):
    return False


def may_have(model, key):
    for k, _lab, _unit, models in SENSOR_KEYS:
        if k == key:
            return model in models
    return False


def supports_deep_sleep(model):
    return True


# ---------------------------------------------------------------------------
# spherov2 toy types to pass to the scanner (BOLT+ prefix first)
# ---------------------------------------------------------------------------
def toy_classes():
    """Return spherov2 (and local) toy classes in scanner-priority order.

    Only Sphero BOLT (SB-) and BOLT+ (BP-) are offered. BOLT+ is listed first
    so a BP-XXXX advertisement is not matched as a BOLT.
    """
    from spherov2.toy.bolt import BOLT
    from spherov2.types import ToyType

    class BOLTPlus(BOLT):
        # Official BOLT+ IDs are BP-XXXX. The 128x128 LCD can emulate the
        # 8x8 matrix API used by original BOLT lessons.
        toy_type = ToyType("Sphero BOLT+", "BP-", "BP", .075)

    # Keep a reference so type(toy).__name__ == "BOLTPlus"
    globals()["BOLTPlus"] = BOLTPlus
    return [BOLTPlus, BOLT]


def format_vec(val, keys=("x", "y", "z"), places=2):
    """Format a sensor dict or scalar for the UI. Returns None if no data."""
    if val is None:
        return None
    if isinstance(val, dict):
        parts = []
        for k in keys:
            if k in val and val[k] is not None:
                try:
                    parts.append("%s %+.*f" % (k.upper(), places, float(val[k])))
                except (TypeError, ValueError):
                    parts.append("%s %s" % (k.upper(), val[k]))
        return "  ".join(parts) if parts else None
    if isinstance(val, (tuple, list)) and len(val) >= 3 and not isinstance(val, (str, bytes)):
        try:
            return "R %d  G %d  B %d" % (int(val[0]), int(val[1]), int(val[2]))
        except (TypeError, ValueError):
            return str(val)
    if hasattr(val, "r") and hasattr(val, "g"):
        return "R %d  G %d  B %d" % (int(val.r), int(val.g), int(val.b))
    try:
        return "%.*f" % (places, float(val))
    except (TypeError, ValueError):
        return str(val)


def sensor_line(model, key, sensors):
    """Return (label, text, state) where state is ok, waiting, or missing."""
    lab = next((l for k, l, _u, _m in SENSOR_KEYS if k == key), key)
    unit = next((u for k, l, u, _m in SENSOR_KEYS if k == key), "")
    if not may_have(model, key):
        return lab, "Not on this model", "missing"
    raw = (sensors or {}).get(key)
    if key == "battery":
        raw = (sensors or {}).get("battery")
    if key == "collision":
        n = (sensors or {}).get("collision")
        if n is None:
            return lab, "Waiting for data...", "waiting"
        return lab, "%s hits" % n, "ok"
    if key == "ir":
        last = (sensors or {}).get("ir")
        if last is None:
            return lab, "Listening... (no message yet)", "waiting"
        return lab, "Last message on channel %s" % last, "ok"
    text = format_vec(raw, keys=("x", "y", "z") if key in ("accel", "locator", "velocity")
                      else ("pitch", "roll", "yaw") if key in ("gyro", "imu")
                      else ("x", "y", "z"))
    if text is None:
        return lab, "Waiting for data...", "waiting"
    if unit and key not in ("color",):
        text = "%s  %s" % (text, unit)
    return lab, text, "ok"


def draw_icon(surface, pygame, model, x, y, size=28):
    """Simple geometric icon for a BOLT / BOLT+ (a sphere with a tiny matrix)."""
    r = pygame.Rect(x, y, size, size)
    cx, cy, s = r.centerx, r.centery, size
    teal, dark = (0, 196, 180), (12, 40, 46)
    if model == "BOLTPlus":
        teal, dark = (150, 170, 255), (18, 18, 32)
    pygame.draw.circle(surface, teal, (cx, cy), s // 2 - 1)
    pygame.draw.circle(surface, dark, (cx, cy), s // 2 - 4)
    for i in range(3):
        for j in range(3):
            pygame.draw.rect(surface, teal, (cx - 5 + i * 4, cy - 5 + j * 4, 3, 3))
    return r


def next_led_color(current):
    cols = [c for _n, c in LED_COLORS if c != (0, 0, 0)]
    if current in cols:
        return cols[(cols.index(current) + 1) % len(cols)]
    return cols[0]


# Educational (Sphero Edu-like) palette used by the robot screen
EDU = {
    "panel": (18, 52, 58),
    "panel2": (14, 40, 46),
    "acc": (0, 196, 180),
    "acc2": (80, 220, 160),
    "text": (230, 246, 244),
    "dim": (120, 160, 158),
    "warn": (255, 180, 60),
    "grid": (10, 32, 36),
}
