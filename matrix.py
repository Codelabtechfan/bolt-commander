"""Display drawers for Sphero BOLT (8x8 RGB LEDs) and BOLT+ (128x128 LCD editor).

BOLT: every cell is a real LED; live preview sends that exact pixel.

BOLT+: the editor is 128x128 at full RGB (the real LCD resolution). Sphero does
not accept a custom 128x128 bitmap over Bluetooth, so sending to the robot
downsamples to the official 8x8 matrix emulator (64 colour circles on the LCD).
Designs are still saved at 128x128.

Designs are stored as JSON under the app data folder (matrix_designs/).
"""
import json, os

SIZE = 8  # default / BOLT
LCD_SIZE = 128  # BOLT+ native
MAX_FRAMES = 16
MAX_PALETTE = 16  # spherov2 register_matrix_animation palette limit
DEFAULT_FPS = 8
FPS_MIN, FPS_MAX = 1, 30
EMPTY = (0, 0, 0)

ICONS = {
    "smile": [
        "00100100",
        "00100100",
        "00000000",
        "00000000",
        "10000001",
        "01000010",
        "00111100",
        "00000000",
    ],
    "heart": [
        "01100110",
        "11111111",
        "11111111",
        "11111111",
        "01111110",
        "00111100",
        "00011000",
        "00000000",
    ],
    "arrow": [
        "00011000",
        "00111100",
        "01111110",
        "00011000",
        "00011000",
        "00011000",
        "00011000",
        "00000000",
    ],
    "check": [
        "00000001",
        "00000010",
        "00000100",
        "10001000",
        "01010000",
        "00100000",
        "00000000",
        "00000000",
    ],
    "cross": [
        "10000001",
        "01000010",
        "00100100",
        "00011000",
        "00011000",
        "00100100",
        "01000010",
        "10000001",
    ],
    "exclaim": [
        "00011000",
        "00011000",
        "00011000",
        "00011000",
        "00011000",
        "00000000",
        "00011000",
        "00011000",
    ],
    "plus": [
        "00011000",
        "00011000",
        "00011000",
        "11111111",
        "11111111",
        "00011000",
        "00011000",
        "00011000",
    ],
    "bolt": [
        "00001110",
        "00011100",
        "00111000",
        "01111110",
        "00011100",
        "00111000",
        "01100000",
        "01000000",
    ],
    "invader": [
        "00100100",
        "00111100",
        "01111110",
        "11011011",
        "11111111",
        "00100100",
        "01000010",
        "10000001",
    ],
    "eye": [
        "00000000",
        "00111100",
        "01000010",
        "01011010",
        "01011010",
        "01000010",
        "00111100",
        "00000000",
    ],
}

ICON_ORDER = list(ICONS)


def empty_frame(color=EMPTY, size=SIZE):
    return [[color for _ in range(size)] for _ in range(size)]


def clone_frame(frame):
    return [row[:] for row in frame]


def bits_to_frame(rows, color, size=SIZE):
    """Stamp an 8x8 0/1 icon onto a size x size frame (scaled up if needed)."""
    out = empty_frame(size=size)
    src = 8
    scale = max(1, size // src)
    rgb = tuple(color)
    for y, row in enumerate(rows):
        for x, ch in enumerate(row):
            if ch != "1":
                continue
            for dy in range(scale):
                for dx in range(scale):
                    yy, xx = y * scale + dy, x * scale + dx
                    if 0 <= yy < size and 0 <= xx < size:
                        out[yy][xx] = rgb
    return out


def downsample_to_8(frame):
    """Average each block of a larger frame down to 8x8 (BOLT+ -> emulator)."""
    n = len(frame)
    if n == 8:
        return clone_frame(frame)
    out = empty_frame(size=8)
    block = n // 8
    if block < 1:
        return out
    for y in range(8):
        for x in range(8):
            r = g = b = c = 0
            for yy in range(y * block, (y + 1) * block):
                for xx in range(x * block, (x + 1) * block):
                    pr, pg, pb = frame[yy][xx]
                    r += pr; g += pg; b += pb; c += 1
            if c:
                out[y][x] = (r // c, g // c, b // c)
    return out


def design_dir(data_dir):
    d = os.path.join(data_dir, "matrix_designs")
    os.makedirs(d, exist_ok=True)
    return d


class MatrixEditor:
    """In-memory multi-frame design the UI and the robot both use.

    size is 8 for the BOLT LED matrix, 128 for the BOLT+ LCD editor.
    style is "leds" (square cells) or "lcd" / "circles" (BOLT+ look).
    zoom / pan apply to the large LCD editor.
    """

    def __init__(self, data_dir, size=SIZE, style="leds"):
        self.size = int(size or SIZE)
        self.style = style
        self.dir = design_dir(data_dir)
        self.frames = [empty_frame(size=self.size)]
        self.i = 0
        self.color = (0, 200, 180)
        self.fps = DEFAULT_FPS
        self.transition = False
        self.live = True
        self.text = "HELLO"
        self.focus_text = False
        self.name = "untitled"
        self.icon_i = 0
        self.zoom = 2 if self.size > 8 else 1
        self.pan_x = 0
        self.pan_y = 0
        # pending robot updates
        self.pending = []

    @property
    def frame(self):
        return self.frames[self.i]

    def _touch(self, kind):
        self.pending.append(kind)

    def _send_preview(self):
        """What actually goes to the robot: exact 8x8, or a downsampled preview."""
        if self.size == 8:
            self._touch(("frame", clone_frame(self.frame)))
        else:
            self._touch(("frame", downsample_to_8(self.frame)))

    def set_pixel(self, x, y, color=None, erase=False):
        n = self.size
        if not (0 <= x < n and 0 <= y < n):
            return
        rgb = EMPTY if erase else (color or self.color)
        rgb = tuple(int(max(0, min(255, c))) for c in rgb)
        if self.frames[self.i][y][x] == rgb:
            return
        self.frames[self.i][y][x] = rgb
        if self.live:
            if self.size == 8:
                self._touch(("pixel", x, y, rgb))
            else:
                # debounce as a full 8x8 emulator frame (too many pixels to stream)
                self._touch(("frame", downsample_to_8(self.frame)))

    def fill(self, color=None):
        rgb = tuple(color or self.color)
        self.frames[self.i] = empty_frame(rgb, self.size)
        if self.live:
            if self.size == 8:
                self._touch(("fill", rgb))
            else:
                self._touch(("fill", rgb))  # emulator fill is still a solid colour

    def clear(self):
        self.frames[self.i] = empty_frame(size=self.size)
        if self.live:
            self._touch(("clear",))

    def apply_icon(self, name=None, color=None):
        if name is None:
            name = ICON_ORDER[self.icon_i % len(ICON_ORDER)]
            self.icon_i += 1
        if name not in ICONS:
            return name
        self.frames[self.i] = bits_to_frame(ICONS[name], color or self.color, self.size)
        if self.live:
            self._send_preview()
        return name

    def add_frame(self):
        if len(self.frames) >= MAX_FRAMES:
            return False
        self.frames.insert(self.i + 1, empty_frame(size=self.size))
        self.i += 1
        if self.live:
            self._send_preview()
        return True

    def dup_frame(self):
        if len(self.frames) >= MAX_FRAMES:
            return False
        self.frames.insert(self.i + 1, clone_frame(self.frame))
        self.i += 1
        if self.live:
            self._send_preview()
        return True

    def del_frame(self):
        if len(self.frames) <= 1:
            self.clear()
            return
        del self.frames[self.i]
        self.i = min(self.i, len(self.frames) - 1)
        if self.live:
            self._send_preview()

    def prev_frame(self):
        self.i = (self.i - 1) % len(self.frames)
        if self.live:
            self._send_preview()

    def next_frame(self):
        self.i = (self.i + 1) % len(self.frames)
        if self.live:
            self._send_preview()

    def set_fps(self, fps):
        self.fps = max(FPS_MIN, min(FPS_MAX, int(fps)))

    def set_zoom(self, zoom):
        self.zoom = max(1, min(16, int(zoom)))

    def pan(self, dx, dy):
        maxp = max(0, self.size - 1)
        self.pan_x = max(0, min(maxp, self.pan_x + int(dx)))
        self.pan_y = max(0, min(maxp, self.pan_y + int(dy)))

    def play_animation(self):
        self._touch(("anim", self.to_payload()))

    def scroll_text(self, text=None):
        t = (text if text is not None else self.text) or "HELLO"
        t = t[:25]
        self._touch(("scroll", t, tuple(self.color), self.fps))
        return t

    def show_character(self, ch):
        ch = (ch or "?")[:1]
        self._touch(("char", ch, tuple(self.color)))

    def to_payload(self):
        """Palette-compressed 8x8 frames for spherov2.register_matrix_animation."""
        palette = [EMPTY]
        frames = []
        src_frames = [downsample_to_8(fr) if self.size != 8 else fr for fr in self.frames]
        for fr in src_frames:
            out = []
            for row in fr:
                ridx = []
                for px in row:
                    px = tuple(px)
                    if px not in palette:
                        if len(palette) >= MAX_PALETTE:
                            px = _nearest(px, palette)
                        else:
                            palette.append(px)
                    ridx.append(palette.index(px) if px in palette else _nearest_index(px, palette))
                out.append(ridx)
            frames.append(out)
        return {"frames": frames, "palette": palette, "fps": self.fps, "transition": bool(self.transition)}

    def to_json(self):
        return {
            "name": self.name, "fps": self.fps, "transition": self.transition,
            "size": self.size, "style": self.style,
            "frames": [_frame_to_list(fr) for fr in self.frames],
        }

    def from_json(self, data):
        frs = data.get("frames") or []
        size = int(data.get("size") or (len(frs[0]) if frs else self.size) or self.size)
        self.size = size
        loaded = []
        for fr in frs:
            if not isinstance(fr, list) or not fr:
                continue
            grid = empty_frame(size=size)
            for y, row in enumerate(fr[:size]):
                for x, px in enumerate((row or [])[:size]):
                    if isinstance(px, (list, tuple)) and len(px) >= 3:
                        grid[y][x] = (int(px[0]), int(px[1]), int(px[2]))
            loaded.append(grid)
        if not loaded:
            loaded = [empty_frame(size=size)]
        self.frames, self.i = loaded[:MAX_FRAMES], 0
        self.fps = max(FPS_MIN, min(FPS_MAX, int(data.get("fps") or DEFAULT_FPS)))
        self.transition = bool(data.get("transition"))
        self.name = str(data.get("name") or "untitled")
        if self.live:
            self._send_preview()

    def save(self, name=None):
        name = "".join(c for c in (name or self.name or "design") if c.isalnum() or c in "-_ ")[:40].strip() or "design"
        self.name = name
        path = os.path.join(self.dir, name + ".json")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.to_json(), f)
        os.replace(tmp, path)
        return path

    def load(self, path):
        with open(path, encoding="utf-8") as f:
            self.from_json(json.load(f))
        self.name = os.path.splitext(os.path.basename(path))[0]

    def list_saves(self):
        try:
            names = [os.path.join(self.dir, f) for f in os.listdir(self.dir) if f.endswith(".json")]
            return sorted(names, key=os.path.getmtime, reverse=True)
        except Exception:
            return []

    def pop_pending(self):
        # collapse repeated "frame" previews so live 128x128 painting doesn't flood the queue
        out, self.pending = self.pending, []
        compacted = []
        for cmd in out:
            if compacted and cmd[0] == "frame" and compacted[-1][0] == "frame":
                compacted[-1] = cmd
            else:
                compacted.append(cmd)
        return compacted


def _frame_to_list(fr):
    return [[list(px) for px in row] for row in fr]


def _nearest(px, palette):
    def d(c):
        return (c[0] - px[0]) ** 2 + (c[1] - px[1]) ** 2 + (c[2] - px[2]) ** 2
    return min(palette, key=d)


def _nearest_index(px, palette):
    return palette.index(_nearest(px, palette))


def cell_at(origin, cell, mx, my, size=SIZE, pan=(0, 0)):
    """Return (x, y) grid coord under the mouse, or None."""
    ox, oy = origin
    px, py = pan
    nvis_x = 0  # unused; visibility is implied by the drawn rect
    if not (ox <= mx < ox + size * cell and oy <= my < oy + size * cell):
        # For zoomed views the drawn rect may show only a viewport; callers
        # should pass origin/cell of the visible viewport and size=visible cells.
        pass
    if not (ox <= mx and oy <= my):
        return None
    vx = int((mx - ox) / cell)
    vy = int((my - oy) / cell)
    x, y = vx + px, vy + py
    return (x, y)


def visible_span(ed, view_px):
    """How many cells fit in view_px at the current zoom, and the origin cell."""
    cell = max(1, int(ed.zoom) if ed.size > 8 else (view_px // ed.size if ed.size else 1))
    if ed.size == 8:
        return ed.size, ed.size, 0, 0, max(8, view_px // 8)
    vis = max(8, min(ed.size, view_px // max(1, ed.zoom)))
    px = max(0, min(ed.size - vis, ed.pan_x))
    py = max(0, min(ed.size - vis, ed.pan_y))
    return vis, vis, px, py, max(1, ed.zoom)


def draw_grid(surface, pygame, origin, cell, frame, selected_color=None, border=(80, 220, 160), style="leds",
              pan=(0, 0), vis=None):
    """Paint a (possibly zoomed) viewport of the grid."""
    n = len(frame)
    vw, vh = (vis, vis) if vis else (n, n)
    px, py = pan
    ox, oy = origin
    rect = pygame.Rect(ox, oy, vw * cell, vh * cell)
    bg = (6, 10, 16) if style in ("circles", "lcd") else (8, 24, 28)
    rounded = 4 if style in ("circles", "lcd") else 0
    pygame.draw.rect(surface, bg, rect, border_radius=rounded)
    for yy in range(vh):
        for xx in range(vw):
            x, y = xx + px, yy + py
            if not (0 <= x < n and 0 <= y < n):
                continue
            col = frame[y][x]
            if style == "leds":
                r = pygame.Rect(ox + xx * cell, oy + yy * cell, cell - 1, cell - 1)
                pygame.draw.rect(surface, col, r)
                if col == EMPTY:
                    pygame.draw.rect(surface, (30, 50, 52), r, 1)
            elif style == "circles":
                cx = ox + xx * cell + cell // 2
                cy = oy + yy * cell + cell // 2
                rad = max(2, cell // 2 - 1)
                pygame.draw.circle(surface, col if col != EMPTY else (22, 28, 36), (cx, cy), rad)
                if col == EMPTY:
                    pygame.draw.circle(surface, (40, 48, 58), (cx, cy), rad, 1)
            else:  # lcd: tight pixels, no gap
                r = pygame.Rect(ox + xx * cell, oy + yy * cell, cell, cell)
                pygame.draw.rect(surface, col if col != EMPTY else (10, 12, 18), r)
    pygame.draw.rect(surface, border, rect, 1, border_radius=rounded)
    return rect
