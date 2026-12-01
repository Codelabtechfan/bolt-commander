"""Safe text for pygame font rendering (desktop and Android).

pygame.font.Font.render raises ValueError if the string contains a NUL
byte. Windows clipboard paste (pygame.scrap / CF_TEXT / UTF-16-LE) and
PortAudio device names often include trailing or embedded \\x00, which
crashed the AI tab in v1.1.1.
"""
from __future__ import annotations

_PATCHED = False


class SafeFont:
    """Wrap a pygame Font so render/size always strip NULs and controls."""

    def __init__(self, font):
        object.__setattr__(self, "_font", font)

    def render(self, text, *args, **kwargs):
        return self._font.render(safe_text(text), *args, **kwargs)

    def size(self, text):
        return self._font.size(safe_text(text))

    def __getattr__(self, name):
        return getattr(self._font, name)

    def __setattr__(self, name, value):
        if name == "_font":
            object.__setattr__(self, name, value)
        else:
            setattr(self._font, name, value)


def wrap_font(font):
    if font is None or isinstance(font, SafeFont):
        return font
    return SafeFont(font)


def safe_text(value, fallback=""):
    """Return a font-safe string: no NULs or other C0/C1 control characters.

    Tabs and newlines become spaces so a single-line render stays valid.
    Bytes are decoded first (UTF-16-LE is common on the Windows clipboard).
    """
    if value is None:
        return fallback
    if isinstance(value, (bytes, bytearray, memoryview)):
        value = decode_clipboard(value)
    elif not isinstance(value, str):
        try:
            value = str(value)
        except Exception:
            return fallback
    if not value:
        return value
    out = []
    dirty = False
    for ch in value:
        o = ord(ch)
        if ch in "\t\n\r":
            out.append(" ")
            dirty = True
        elif o < 32 or (0x7F <= o < 0xA0):
            dirty = True
            continue
        else:
            out.append(ch)
    return "".join(out) if dirty else value


def decode_clipboard(raw):
    """Decode clipboard bytes or a string into safe plain text."""
    if raw is None:
        return ""
    if isinstance(raw, str):
        return safe_text(raw)
    if not isinstance(raw, (bytes, bytearray, memoryview)):
        try:
            return safe_text(str(raw))
        except Exception:
            return ""
    data = bytes(raw)
    if not data:
        return ""
    if data.startswith(b"\xff\xfe"):
        return safe_text(data.decode("utf-16-le", "replace"))
    if data.startswith(b"\xfe\xff"):
        return safe_text(data.decode("utf-16-be", "replace"))
    # Windows CF_UNICODETEXT / UTF-16-LE without a BOM: lots of zero bytes.
    # Only strip whole UTF-16 code units (two bytes). rstrip of zero bytes would
    # also eat the trailing 0x00 of the last ASCII character (e.g. the '1' in v1).
    if len(data) >= 2 and data.count(0) >= max(1, len(data) // 4):
        try:
            unit = data
            while len(unit) >= 2 and unit[-2:] == b"\x00\x00":
                unit = unit[:-2]
            if len(unit) % 2:
                unit += b"\x00"
            return safe_text(unit.decode("utf-16-le", "replace"))
        except Exception:
            pass
    data = data.replace(b"\x00", b"")
    for enc in ("utf-8", "cp1252", "latin-1"):
        try:
            return safe_text(data.decode(enc))
        except Exception:
            continue
    return safe_text(data.decode("utf-8", "replace"))


def install_safe_fonts(pygame_mod=None):
    """Wrap Font and SysFont constructors so every new font is NUL-safe.

    pygame.font.Font.render cannot be patched on the type itself (immutable
    C type). Wrapping the constructors covers desktop and Android alike.
    """
    global _PATCHED
    if pygame_mod is None:
        import pygame as pygame_mod
    font_mod = pygame_mod.font
    # pygame.quit()+init can restore the original constructors; re-wrap if needed.
    if getattr(font_mod.Font, "_bc_safe_text", False) and getattr(font_mod.SysFont, "_bc_safe_text", False):
        return
    orig_font = font_mod.Font
    orig_sys = font_mod.SysFont
    if getattr(orig_font, "_bc_safe_text", False):
        return

    def Font(*args, **kwargs):
        return SafeFont(orig_font(*args, **kwargs))

    def SysFont(*args, **kwargs):
        return SafeFont(orig_sys(*args, **kwargs))

    Font._bc_safe_text = True
    SysFont._bc_safe_text = True
    font_mod.Font = Font
    font_mod.SysFont = SysFont
    font_mod._bc_safe_text = True
    _PATCHED = True
