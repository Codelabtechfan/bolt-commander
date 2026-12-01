"""Per-model screens for Sphero BOLT and BOLT+ in BOLT Commander.

Each model has its own colours and layout and only shows the controls and
sensors that model actually has.
"""
import os
import bots
import matrix as mxmod

# Distinct palettes (education / toy feel, no movie styling)
THEMES = {
    "BOLT": {
        "panel": (16, 54, 58), "acc": (0, 210, 190), "acc2": (90, 230, 200),
        "text": (230, 250, 248), "dim": (120, 168, 164),
        "tag": "Sphero BOLT  -  8x8 LED matrix",
    },
    "BOLTPlus": {
        "panel": (18, 18, 32), "acc": (150, 170, 255), "acc2": (200, 210, 255),
        "text": (236, 238, 255), "dim": (130, 140, 180),
        "tag": "Sphero BOLT+  -  128x128 LCD",
    },
}


def theme(model):
    return THEMES.get(model, THEMES["BOLT"])


def tabs_for(model):
    if model == "BOLT":
        return [("drive", "Drive"), ("display", "Matrix"), ("sensors", "Sensors")]
    if model == "BOLTPlus":
        return [("drive", "Drive"), ("display", "LCD"), ("sensors", "Sensors")]
    return [("drive", "Drive"), ("display", "Matrix"), ("sensors", "Sensors")]


def draw(ui):
    """Draw the model-specific middle panel. ui is a simple namespace/dict-like bag."""
    b = ui["b"]
    th = theme(b.d.model)
    model = b.d.model
    panel = ui["panel"]  # "drive" / "display" / "lights" / "sensors"
    tabs = tabs_for(model)
    if panel not in [t[0] for t in tabs]:
        panel = "drive"
        b.panel = "drive"
    # header
    ui["text"]("%s  -  %s" % (b.d.name, bots.pretty(model)), (346, 106), ui["FB"], th["acc"])
    ui["text"](th["tag"], (346, 136), ui["FS"], th["dim"])
    batt = b.d.get_battery()
    fw = getattr(b.d, "firmware", None) or "?"
    ui["text"]("Firmware %s   Battery %s" % (fw, getattr(b.d, "battery_label", None) or (("%d%%" % batt) if batt is not None else "checking...")), (346, 156), ui["FS"], th["dim"])
    ui["button"]((734, 108, 100, 30), "Disconnect", lambda b=b: ui["disconnect"](b), col=(255, 100, 100), f=ui["FS"])
    ui["button"]((624, 108, 104, 30), "Deep Sleep", lambda b=b: ui["ask_sleep"](b), col=(150, 120, 255), f=ui["FS"])
    for i, (key, lab) in enumerate(tabs):
        sel = panel == key
        ui["button"]((346 + i * 110, 178, 104, 28), ("> " if sel else "") + lab,
                     (lambda key=key, b=b: setattr(b, "panel", key)),
                     col=th["acc"] if sel else (70, 80, 90), f=ui["FS"])
    if panel == "drive":
        _draw_drive(ui, b, th)
    elif panel == "display":
        _draw_display(ui, b, th)
    elif panel == "lights":
        _draw_lights(ui, b, th)
    else:
        _draw_sensors(ui, b, th, overlay=False)
    evs = sorted(b.events)[-3:]
    yy = 694 - 18 * len(evs)
    for t0, s in evs:
        import time
        ui["text"](s, (346, yy), ui["FS"], th["text"] if time.time() - t0 < 6 else th["dim"]); yy += 18


def _draw_drive(ui, b, th):
    model = b.d.model
    # Unique pad placement / size per family so the screens feel different
    if model == "BOLT":
        pad_c, pad_r = (430, 430), 64
    else:  # BOLT+
        pad_c, pad_r = (430, 450), 58
    ui["state"]["pad_c"] = pad_c
    ui["state"]["pad_r"] = pad_r
    pygame = ui["pygame"]
    screen = ui["screen"]
    pygame.draw.circle(screen, (30, 36, 40), pad_c, pad_r)
    pygame.draw.circle(screen, th["acc"], pad_c, pad_r, 2)
    kx, ky = ui["state"].get("pad_vec", (0, 0))
    pygame.draw.circle(screen, th["acc"], (int(pad_c[0] + kx * pad_r), int(pad_c[1] + ky * pad_r)), 16)
    ui["text"]("Drive pad", (pad_c[0] - 30, pad_c[1] + pad_r + 4), ui["FS"], th["dim"])
    # modes: Drive, AI (replaces Patrol), Draw & Drive
    import modes, carpet as _carpet
    x0, y0 = 346, 216
    for i, m in enumerate(modes.MODES):
        sel = b.mode == m
        setm = ui.get("set_bot_mode") or (lambda m=m, b=b: b.set_mode(m))
        ui["button"]((x0 + i * 110, y0, 104, 26), ("> " if sel else "") + modes.MODE_LABELS.get(m, m),
                     (lambda m=m, b=b, setm=setm: setm(b, m)), col=th["acc"] if sel else (80, 90, 96), f=ui["FS"])
    if b.mode == "AI":
        drawer = ui.get("draw_ai")
        if drawer:
            drawer(ui, b, th)
    elif b.mode == "Path":
        ui["text"]("Draw a path on the canvas. Up on screen is this robot's forward.", (346, 250), ui["FS"], th["dim"])
        CANVAS = ui["CANVAS"]
        pygame.draw.rect(screen, (10, 16, 20), CANVAS, border_radius=8)
        pygame.draw.rect(screen, th["acc"], CANVAS, 1, border_radius=8)
        pts = b.path_points
        if len(pts) > 1:
            pygame.draw.lines(screen, th["acc"], False, pts, 3)
        if pts:
            pygame.draw.circle(screen, th["acc2"], pts[0], 6)
        ui["button"]((346, 602, 100, 26), "Go!", b.start_path, col=th["acc"], enabled=len(pts) > 1 and not b.auto, f=ui["FS"])
        ui["button"]((452, 602, 100, 26), "Clear", lambda b=b: setattr(b, "path_points", []), col=(200, 200, 200), f=ui["FS"])
    # colour chips (not on path canvas)
    if b.mode == "Drive":
        ui["text"]("LED colour  (G = next, N = off)", (560, 250), ui["FS"], th["dim"])
        for i, (name, rgb) in enumerate(bots.LED_COLORS):
            bx, by = 560 + (i % 5) * 52, 272 + (i // 5) * 32
            ui["button"]((bx, by, 48, 26), name[:6], (lambda rgb=rgb, name=name, b=b: ui["apply_led"](b, rgb, name)),
                         col=rgb if rgb != (0, 0, 0) else (60, 60, 60), f=ui["FS"])
        # Surface presets used to live in the Set menu. F7 cycles them.
        if _carpet.is_ball(b.d.model) and ui.get("set_surface"):
            # Sit under the LED chips (those start at x=560, y=272) so the layout selftest stays clean.
            ui["text"]("Surface  (F7 cycles)", (346, 338), ui["FS"], th["dim"])
            cur = _carpet.normalize_preset(getattr(b.p, "surface", "hard"))
            for i, key in enumerate(_carpet.PRESETS):
                on = cur == key
                ui["button"]((346 + i * 80, 356, 76, 26), _carpet.LABELS[key].split()[0],
                             (lambda k=key, b=b: ui["set_surface"](b, k)),
                             col=th["acc"] if on else (90, 100, 110), f=ui["FS"])
            if cur in ("carpet", "rug"):
                ui["text"]("Starts gently so the inner cart doesn't flip on a shag.", (346, 386), ui["FS"], th["dim"])
    # Aim / boost / reverse - shared actions, placed on the right of this panel
    aiming = ui["state"].get("aim") is b
    ui["button"]((690, 400, 140, 32), "Done aiming" if aiming else "Aim", lambda b=b: ui["aim_toggle"](b),
                 col=th["acc"] if aiming else (100, 140, 150))
    for key, lab, rect in (("boost", "Boost (hold)", (690, 438, 140, 32)), ("reverse", "Reverse (hold)", (690, 476, 140, 32))):
        held = ui["state"].get("hold_" + key)
        pygame.draw.rect(screen, th["acc2"] if held else (140, 130, 80), pygame.Rect(rect), border_radius=8)
        from ui_text import safe_text
        t_ = ui["FS"].render(safe_text(lab), True, (10, 12, 20)); screen.blit(t_, t_.get_rect(center=pygame.Rect(rect).center))
        ui["state"].setdefault("_hold_rects", {})[key] = pygame.Rect(rect)
    if aiming:
        ui["text"]("AIM: turn until the back light faces you, then press Done.", (346, 630), ui["FS"], th["acc"])


def _draw_lights(ui, b, th):
    model = b.d.model
    ui["text"]("Lights on %s" % bots.pretty(model), (346, 220), ui["F"], th["text"])
    ui["text"]("This robot has a main LED (no display to draw on).", (346, 248), ui["FS"], th["dim"])
    for i, (name, rgb) in enumerate(bots.LED_COLORS):
        bx, by = 346 + (i % 5) * 96, 280 + (i // 5) * 44
        ui["button"]((bx, by, 90, 38), name, (lambda rgb=rgb, name=name, b=b: ui["apply_led"](b, rgb, name)),
                     col=rgb if rgb != (0, 0, 0) else (60, 60, 60))
    ui["state"]["pad_c"] = None  # no drive pad on this tab


def _draw_display(ui, b, th):
    model = b.d.model
    spec = bots.display_spec(model) or {}
    ed = ui["editor_for"](b)
    pygame = ui["pygame"]
    screen = ui["screen"]
    ui["text"](spec.get("title") or "Display", (346, 216), ui["F"], th["acc"])
    # wrap the note
    note = spec.get("note") or ""
    words, line, ly = note.split(), "", 236
    for w in words:
        trial = (line + " " + w).strip()
        if ui["FS"].size(trial)[0] > 490:
            ui["text"](line, (346, ly), ui["FS"], th["dim"]); line, ly = w, ly + 16
        else:
            line = trial
    ui["text"](line, (346, ly), ui["FS"], th["dim"])
    gy = ly + 22
    # Palette
    ui["text"]("Paint colour", (346, gy), ui["FS"], th["dim"])
    for i, (name, rgb) in enumerate(bots.LED_COLORS):
        bx = 346 + i * 34
        r = pygame.Rect(bx, gy + 18, 30, 22)
        pygame.draw.rect(screen, rgb if rgb != (0, 0, 0) else (40, 40, 40), r, border_radius=3)
        if tuple(ed.color) == tuple(rgb):
            pygame.draw.rect(screen, th["acc2"], r, 2, border_radius=3)
        ui["buttons"].append((r, (lambda rgb=rgb, ed=ed: setattr(ed, "color", rgb))))
    # Tools
    yb = gy + 46
    def do(fn, *msg):
        def _():
            fn(); ui["flush_matrix"](b)
            if msg:
                b.say(msg[0])
        return _
    ui["button"]((346, yb, 70, 24), "Fill", do(ed.fill, "Filled"), col=th["acc"], f=ui["FS"])
    ui["button"]((420, yb, 70, 24), "Clear", do(ed.clear, "Cleared"), col=(180, 80, 80), f=ui["FS"])
    ui["button"]((494, yb, 80, 24), "Icon", do(lambda: ed.apply_icon(),), col=th["acc"], f=ui["FS"])
    ui["button"]((578, yb, 70, 24), "Live %s" % ("ON" if ed.live else "OFF"),
                 (lambda ed=ed: setattr(ed, "live", not ed.live)),
                 col=th["acc"] if ed.live else (90, 90, 90), f=ui["FS"])
    # Frames + fps
    yb += 28
    ui["text"]("Frame %d / %d    %d fps" % (ed.i + 1, len(ed.frames), ed.fps), (346, yb + 4), ui["FS"], th["text"])
    ui["button"]((520, yb, 36, 24), "<", do(ed.prev_frame), col=(90, 100, 110), f=ui["FS"])
    ui["button"]((560, yb, 36, 24), ">", do(ed.next_frame), col=(90, 100, 110), f=ui["FS"])
    ui["button"]((600, yb, 44, 24), "+", do(lambda: ed.add_frame() or None), col=th["acc"], f=ui["FS"])
    ui["button"]((648, yb, 44, 24), "Dup", do(lambda: ed.dup_frame() or None), col=th["acc"], f=ui["FS"])
    ui["button"]((696, yb, 44, 24), "-", do(ed.del_frame), col=(180, 80, 80), f=ui["FS"])
    ui["button"]((746, yb, 40, 24), "fps-", (lambda ed=ed: ed.set_fps(ed.fps - 1)), col=(90, 100, 110), f=ui["FS"])
    ui["button"]((790, yb, 40, 24), "fps+", (lambda ed=ed: ed.set_fps(ed.fps + 1)), col=(90, 100, 110), f=ui["FS"])
    yb += 28
    ui["button"]((346, yb, 100, 24), "Play anim", do(ed.play_animation, "Playing animation"), col=th["acc"], f=ui["FS"])
    ui["button"]((452, yb, 70, 24), "Fade %s" % ("ON" if ed.transition else "off"),
                 (lambda ed=ed: setattr(ed, "transition", not ed.transition)),
                 col=th["acc"] if ed.transition else (90, 90, 90), f=ui["FS"])
    # text scroll
    ui["text"]("Scroll text (click box, type, then Send):", (530, yb - 16) if False else (530, yb + 2), ui["FS"], th["dim"])
    # place text box under
    yb += 28
    box = pygame.Rect(346, yb, 280, 24)
    pygame.draw.rect(screen, (8, 10, 14), box, border_radius=4)
    pygame.draw.rect(screen, th["acc"] if ed.focus_text else (80, 90, 100), box, 1, border_radius=4)
    ui["text"]((ed.text or "")[-28:] or "HELLO", (352, yb + 4), ui["FS"], th["text"])
    ui["buttons"].append((box, (lambda ed=ed, st=ui["state"]: (setattr(ed, "focus_text", True), st.__setitem__("text_focus", ed)))))
    ui["button"]((632, yb, 80, 24), "Send text", do(lambda: ed.scroll_text(), "Scrolling"), col=th["acc"], f=ui["FS"])
    ui["button"]((718, yb, 64, 24), "Char", do(lambda: ed.show_character((ed.text or "A")[:1])), col=th["acc"], f=ui["FS"])
    # Grid
    yb += 32
    view = 264 if model == "BOLTPlus" else 256
    if model == "BOLT":
        # Large, accurate 8x8 LED cells — this is the priority drawer
        cell = 28
        origin = (346, yb)
        rect = mxmod.draw_grid(screen, pygame, origin, cell, ed.frame, border=th["acc"], style="leds")
        ui["state"]["mx_hit"] = {"origin": origin, "cell": cell, "pan": (0, 0), "vis": 8, "ed": ed, "b": b}
        ui["text"]("Click or drag to paint. Right-click erases. Live preview is on by default.", (346, yb + 8 * cell + 6), ui["FS"], th["dim"])
    else:
        # BOLT+ 128x128 LCD drawer with zoom + pan
        vis, _vh, panx, pany, cell = mxmod.visible_span(ed, view)
        origin = (346, yb)
        rect = mxmod.draw_grid(screen, pygame, origin, cell, ed.frame, border=th["acc"], style="lcd",
                               pan=(panx, pany), vis=vis)
        ui["state"]["mx_hit"] = {"origin": origin, "cell": cell, "pan": (panx, pany), "vis": vis, "ed": ed, "b": b}
        ui["text"]("Zoom %dx   view %d x %d of 128   pan %d,%d" % (ed.zoom, vis, vis, panx, pany), (346, yb + vis * cell + 4), ui["FS"], th["dim"])
        zy = yb
        ui["button"]((346 + view + 10, zy, 70, 24), "Zoom+", (lambda ed=ed: ed.set_zoom(ed.zoom * 2 if ed.zoom < 8 else ed.zoom + 1)), col=th["acc"], f=ui["FS"])
        ui["button"]((346 + view + 10, zy + 28, 70, 24), "Zoom-", (lambda ed=ed: ed.set_zoom(ed.zoom // 2 if ed.zoom > 2 else max(1, ed.zoom - 1))), col=th["acc"], f=ui["FS"])
        ui["button"]((346 + view + 10, zy + 56, 70, 24), "Up", (lambda ed=ed, vis=vis: ed.pan(0, -max(4, vis // 4))), col=(90, 100, 110), f=ui["FS"])
        ui["button"]((346 + view + 10, zy + 84, 70, 24), "Down", (lambda ed=ed, vis=vis: ed.pan(0, max(4, vis // 4))), col=(90, 100, 110), f=ui["FS"])
        ui["button"]((346 + view + 10, zy + 112, 70, 24), "Left", (lambda ed=ed, vis=vis: ed.pan(-max(4, vis // 4), 0)), col=(90, 100, 110), f=ui["FS"])
        ui["button"]((346 + view + 10, zy + 140, 70, 24), "Right", (lambda ed=ed, vis=vis: ed.pan(max(4, vis // 4), 0)), col=(90, 100, 110), f=ui["FS"])
    # Save / load
    sy = 640
    ui["button"]((346, sy, 70, 24), "Save", (lambda ed=ed, b=b: b.say("Saved " + os.path.basename(ed.save()))), col=th["acc"], f=ui["FS"])
    saves = ed.list_saves()[:3]
    for i, path in enumerate(saves):
        ui["button"]((422 + i * 130, sy, 124, 24), os.path.splitext(os.path.basename(path))[0][:14],
                     (lambda path=path, ed=ed, b=b: (ed.load(path), ui["flush_matrix"](b), b.say("Loaded " + os.path.basename(path)))),
                     col=(80, 90, 110), f=ui["FS"])
    ui["state"]["pad_c"] = None


def _draw_sensors(ui, b, th, overlay=False):
    """Live readings. Unsupported sensors are greyed out. overlay=True for the F8 panel on any bot including droids."""
    pygame = ui["pygame"]
    screen = ui["screen"]
    model = b.d.model
    sensors = getattr(b.d, "sensors", {}) or {}
    x, y = (360, 230) if overlay else (346, 216)
    if overlay:
        ui["text"]("Sensors  -  %s" % bots.pretty(model), (x, 210), ui["FB"], th["acc"])
        ui["text"]("Live readings where this model has the hardware. Others are greyed out.", (x, 240), ui["FS"], th["dim"])
        y = 266
    else:
        ui["text"]("Live sensors on %s" % bots.pretty(model), (x, y), ui["F"], th["acc"]); y += 26
        ui["text"]("Streaming stays on; this screen only reads them.", (x, y), ui["FS"], th["dim"]); y += 22
    for key, lab, unit, _models in bots.SENSOR_KEYS:
        name, val, st = bots.sensor_line(model, key, sensors)
        if st == "missing":
            col = (90, 96, 100)
            val = "Not on this model"
        elif st == "waiting":
            col = th["dim"]
        else:
            col = th["text"]
        ui["text"](name, (x, y), ui["FS"], col if st != "missing" else (80, 84, 88))
        ui["text"](val, (x + 200, y), ui["FS"], col)
        y += 20
        if y > 640:
            break
    if bots.has_compass(model):
        ui["button"]((x, 650, 160, 26), "Calibrate compass",
                     (lambda b=b: (b.d.compass_calibrate(), b.say("Calibrating compass..."))),
                     col=th["acc"], f=ui["FS"])
    if bots.has_ir(model):
        ui["button"]((x + 170, 650, 70, 26), "IR 0", (lambda b=b: b.d.ir_send(0)), col=th["acc"], f=ui["FS"])
        ui["button"]((x + 244, 650, 70, 26), "IR 1", (lambda b=b: b.d.ir_send(1)), col=th["acc"], f=ui["FS"])
        ui["button"]((x + 318, 650, 70, 26), "IR 4", (lambda b=b: b.d.ir_send(4)), col=th["acc"], f=ui["FS"])
        ui["text"]("Send a ping on that IR channel (BOLT / BOLT+).", (x, 680), ui["FS"], th["dim"])
    if not overlay:
        ui["state"]["pad_c"] = None


def draw_sensors_overlay(ui, b):
    """F8 overlay, used for every model including Star Wars droids. Does not change the underlying layout."""
    pygame = ui["pygame"]
    screen = ui["screen"]
    ov = pygame.Surface((1180, 720), pygame.SRCALPHA)
    ov.fill((0, 0, 0, 180))
    screen.blit(ov, (0, 0))
    model = b.d.model
    th = theme(model) if not bots.is_star_wars(model) else {
        "panel": (30, 36, 54), "acc": (0, 170, 255), "acc2": (80, 200, 255),
        "text": (235, 240, 250), "dim": (140, 150, 170),
    }
    r = pygame.Rect(300, 80, 580, 580)
    pygame.draw.rect(screen, th["panel"], r, border_radius=14)
    pygame.draw.rect(screen, th["acc"], r, 2, border_radius=14)
    # reuse sensor list with overlay origin
    bag = dict(ui)
    _draw_sensors(bag, b, th, overlay=True)
    ui["button"]((760, 100, 90, 30), "Close", lambda st=ui["state"]: st.__setitem__("show_sensors", False), col=(180, 180, 180))
