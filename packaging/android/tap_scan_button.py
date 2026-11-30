#!/usr/bin/env python3
"""Find the cyan SCAN button in an Android screencap and print tap coordinates.

The SCAN button is drawn by pygame (not an Android View), so uiautomator
cannot see it. Its fill color is ACC = (0, 170, 255). We take the leftmost
solid cyan blob that is button-sized, skipping the title text.
"""
import struct
import subprocess
import sys


ACC = (0, 170, 255)
TOL = 45


def close(px, acc=ACC, tol=TOL):
    return abs(px[0] - acc[0]) <= tol and abs(px[1] - acc[1]) <= tol and abs(px[2] - acc[2]) <= tol


def load_screencap(path):
    data = open(path, "rb").read()
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        from PIL import Image
        im = Image.open(path).convert("RGB")
        return im.width, im.height, list(im.getdata())
    if len(data) < 16:
        raise SystemExit("screencap too small")
    # raw: width, height, format, (optional extra) + pixels
    w, h, fmt = struct.unpack_from("<III", data, 0)
    header = 12
    if w <= 0 or h <= 0 or w > 10000 or h > 10000:
        raise SystemExit("bad raw header w=%s h=%s" % (w, h))
    bpp = 4
    if len(data) >= 16 + w * h * 4:
        header = 16
    pixels = data[header:]
    out = []
    for i in range(0, w * h * bpp, bpp):
        out.append((pixels[i], pixels[i + 1], pixels[i + 2]))
    return w, h, out


def blobs(w, h, pixels):
    seen = [False] * (w * h)
    found = []
    for i, px in enumerate(pixels):
        if seen[i] or not close(px):
            continue
        stack = [i]
        seen[i] = True
        cells = []
        while stack:
            j = stack.pop()
            cells.append(j)
            x, y = j % w, j // w
            for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                if 0 <= nx < w and 0 <= ny < h:
                    k = ny * w + nx
                    if not seen[k] and close(pixels[k]):
                        seen[k] = True
                        stack.append(k)
        xs = [c % w for c in cells]
        ys = [c // w for c in cells]
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
        bw, bh = x1 - x0 + 1, y1 - y0 + 1
        area = bw * bh
        fill = len(cells) / float(area or 1)
        found.append((len(cells), fill, x0, y0, bw, bh, (x0 + x1) // 2, (y0 + y1) // 2))
    return found


def pick_scan_button(w, h, found):
    # Title text is sparse and near the top; the SCAN button is a filled
    # rounded rect about 86x34 in a 1180x720 canvas, letterboxed.
    cands = []
    for n, fill, x0, y0, bw, bh, cx, cy in found:
        if fill < 0.45:
            continue
        if bw < 40 or bh < 16 or bw > int(w * 0.4) or bh > int(h * 0.2):
            continue
        # Prefer the left column, not the far right of the UI.
        if x0 > w * 0.55:
            continue
        cands.append((x0, y0, n, fill, bw, bh, cx, cy))
    if not cands:
        return None
    # Leftmost, then highest (SCAN is above other left-column controls
    # except the title, which is too sparse to pass fill).
    cands.sort(key=lambda t: (t[0], t[1]))
    return cands[0]


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "screen.raw"
    w, h, pixels = load_screencap(path)
    found = blobs(w, h, pixels)
    pick = pick_scan_button(w, h, found)
    if not pick:
        print("SCAN_BUTTON_NOT_FOUND size=%dx%d cyan_blobs=%d" % (w, h, len(found)), file=sys.stderr)
        for item in sorted(found, reverse=True)[:8]:
            print("  blob", item, file=sys.stderr)
        return 2
    x0, y0, n, fill, bw, bh, cx, cy = pick
    print("SCAN_BUTTON %d %d bbox=%d,%d %dx%d fill=%.2f pixels=%d screen=%dx%d" % (
        cx, cy, x0, y0, bw, bh, fill, n, w, h))
    # A tight grid so adb taps still hit if SDL event space is slightly offset.
    ys = sorted(set([cy, y0 + bh // 3, y0 + 2 * bh // 3, y0 + 4, y0 + bh - 4, cy - 15, cy + 15, cy + 30]))
    xs = sorted(set([cx, x0 + 8, x0 + bw // 2, x0 + bw - 8]))
    for y in ys:
        for x in xs:
            if 0 <= x < w and 0 <= y < h:
                print("TAP_GRID %d %d" % (x, y))
    return 0


if __name__ == "__main__":
    sys.exit(main())
