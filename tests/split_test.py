"""Checks of "Split into separate items" on drawn scans; no scanner needed.

    python tests/split_test.py

The hard case is a pale item on the white lid: a photo-booth strip, a
business card, a print with a white border. Its paper looks like the empty
glass, so only its dark parts stand out; it is found by the thin shadow
along the paper's edges (canoscan._sheets)."""
import math
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import canoscan as cs  # noqa: E402

DPI = 300
MM = DPI / 25.4
failed = []


def check(name, ok, note=""):
    print(("ok   " if ok else "FAIL ") + name + (f"  [{note}]" if note else ""))
    if not ok:
        failed.append(name)


def glass(w_mm=216, h_mm=297, tint=True):
    """The empty glass under a white lid: white, pink towards one side."""
    w, h = round(w_mm * MM), round(h_mm * MM)
    a = np.full((h, w, 3), 254, np.float32)
    if tint:
        a[:, :, 1] -= np.linspace(0, 22, w)[None, :]
    return a


def card(w_mm, h_mm, shadow=("top", "right"), blobs=True, paper=253,
         frame=False):
    """A pale card: (picture RGBA-like float array, alpha). Dark blobs on
    it, well inside; a faint shadow line along the sides named."""
    w, h = round(w_mm * MM), round(h_mm * MM)
    im = Image.new("RGB", (w, h), (paper,) * 3)
    d = ImageDraw.Draw(im)
    if blobs:
        m = round(4 * MM)
        d.ellipse([m * 2, m * 2, h - m * 2, h - m * 2], fill=(200, 40, 60))
        x = h + m
        while x + h * 0.8 < w - 10 * MM:
            d.rectangle([x, m, x + h * 0.8, h - m], fill=(40, 40, 45))
            d.rectangle([x + m, m * 2, x + h * 0.8 - m, h - m * 3],
                        fill=(120, 130, 110))
            x += h * 0.8 + m
        d.rectangle([w - 7 * MM, 6 * MM, w - 5.5 * MM, h - 6 * MM],
                    fill=(150, 150, 150))          # small print at the end
    if frame:
        d.rectangle([0, 0, w - 1, h - 1], outline=(30, 30, 30), width=3)
    sh = Image.new("L", (w, h), 0)
    ds = ImageDraw.Draw(sh)
    for side in shadow:
        ds.line({"top": [0, 1, w, 1], "bottom": [0, h - 2, w, h - 2],
                 "left": [1, 0, 1, h], "right": [w - 2, 0, w - 2, h]}[side],
                fill=255, width=3)
    return im, sh


def lay(bg, piece, at_mm, angle):
    """Put a card on the glass, turned by `angle` degrees (clockwise on
    the screen), its centre at `at_mm`. Returns the corner points."""
    im, sh = piece
    alpha = Image.new("L", im.size, 255)
    r = im.rotate(-angle, expand=True, resample=Image.BICUBIC)
    ra = alpha.rotate(-angle, expand=True, resample=Image.BICUBIC)
    rs = sh.rotate(-angle, expand=True, resample=Image.BICUBIC).filter(
        ImageFilter.GaussianBlur(0.8))
    x0 = round(at_mm[0] * MM - r.width / 2)
    y0 = round(at_mm[1] * MM - r.height / 2)
    part = bg[y0:y0 + r.height, x0:x0 + r.width]
    al = np.asarray(ra, np.float32)[:, :, None] / 255
    part[:] = part * (1 - al) + np.asarray(r, np.float32) * al
    part -= np.asarray(rs, np.float32)[:, :, None] / 255 * 38   # the shadow
    return im.size


def picture(bg, noise=1.5, seed=1):
    rng = np.random.default_rng(seed)
    a = bg + rng.normal(0, noise, bg.shape)
    for _ in range(60):                    # dust on the glass
        x, y = rng.integers(20, a.shape[1] - 20), rng.integers(20, a.shape[0] - 20)
        a[y:y + 3, x:x + 3] -= 60
    return Image.fromarray(a.clip(0, 255).astype(np.uint8))


def near(a, b, tol):
    return abs(a - b) <= tol


def size_mm(im):
    return tuple(sorted((im.width / MM, im.height / MM), reverse=True))


def marks(im):
    """How much of the picture's dark and coloured parts an item holds."""
    a = np.asarray(im.convert("RGB"), np.int32)
    return int(((a.max(axis=2) < 200) | (a.max(axis=2) - a.min(axis=2) > 60)).sum())


t0 = time.time()
# ---- the strip: a pale card, askew, its shadow on two sides -------------
for angle in (35, -20, 3, 0, 60, 88):
    bg = glass()
    lay(bg, card(152, 51), (108, 150), angle)
    im = picture(bg)
    items = cs.split_items(im, True, DPI)
    w, h = size_mm(items[0])
    check(f"pale strip at {angle} degrees: one item, the whole paper",
          len(items) == 1 and near(w, 152, 2.5) and near(h, 51, 2.5),
          f"{len(items)} item(s), {w:.1f} x {h:.1f} mm")
    whole = marks(im)
    check("... nothing of it lost", marks(items[0]) > whole * 0.97,
          f"{marks(items[0]) / whole:.3f}")
    lv = cs.deskew_angle(items[0], limit=8)
    check("... and level", abs(lv) <= 0.5, f"{lv:+.1f} degrees left")

# ---- which sides show a shadow ------------------------------------------
for sides, want in ((("top",), (155, 49.5)),
                    (("top", "bottom", "left", "right"), (152, 51)),
                    (("bottom", "left"), (152, 51))):
    bg = glass()
    lay(bg, card(152, 51, sides), (108, 150), 25)
    items = cs.split_items(picture(bg), True, DPI)
    w, h = size_mm(items[0])
    check(f"shadow on {'+'.join(sides)}: one item",
          len(items) == 1 and near(w, want[0], 5) and near(h, want[1], 5),
          f"{len(items)} item(s), {w:.1f} x {h:.1f} mm")
for sides in (("left",), ()):
    bg = glass()
    lay(bg, card(152, 51, sides), (108, 150), 25)
    im = picture(bg)
    items = cs.split_items(im, True, DPI)
    kept = sum(marks(i) for i in items) / marks(im)
    check(f"shadow on {'+'.join(sides) or 'no side'}: no worse than by the "
          "dark parts alone", 1 <= len(items) <= 2 and kept > 0.9,
          f"{len(items)} item(s), {kept:.2f} of the print kept")

# ---- Auto-select and the ID card use the paper's edge too ---------------
bg = glass()
lay(bg, card(152, 51), (108, 150), 35)
im = picture(bg)
prev = im.resize((round(216 * 75 / 25.4), round(297 * 75 / 25.4)), Image.BOX)
sel = cs.detect_content(prev, (216, 297))
c, s = abs(math.cos(math.radians(35))), abs(math.sin(math.radians(35)))
want = (152 * c + 51 * s, 152 * s + 51 * c)
check("Auto-select from a 75 dpi preview takes in the whole strip",
      sel is not None and near(sel[2], want[0], 5) and near(sel[3], want[1], 5),
      f"{sel and tuple(round(v) for v in sel)} mm, the paper is "
      f"{want[0]:.0f} x {want[1]:.0f}")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import book  # noqa: E402
bg = glass(216, 130)
lay(bg, card(85.6, 54, ("top", "left"), blobs=False), (90, 60), 7)
a = np.asarray(Image.fromarray(bg.clip(0, 255).astype(np.uint8)))
im = Image.fromarray(a)
ImageDraw.Draw(im).rectangle([round(70 * MM), round(52 * MM), round(100 * MM),
                              round(62 * MM)], fill=(60, 60, 90))
one = book.card_item(picture(np.asarray(im, np.float32)), DPI)
w, h = size_mm(one)
check("ID card: a plain pale card comes out whole, by its edges",
      near(w, 85.6, 2.5) and near(h, 54, 2.5) and one.width > one.height,
      f"{w:.1f} x {h:.1f} mm")

# ---- several things on the glass ----------------------------------------
bg = glass()
lay(bg, card(152, 51), (108, 60), 8)
lay(bg, card(90, 55, ("left", "bottom")), (60, 150), -12)
photo = Image.new("RGB", (round(100 * MM), round(70 * MM)), (70, 90, 120))
ImageDraw.Draw(photo).ellipse([200, 150, 700, 600], fill=(200, 180, 90))
lay(bg, (photo, Image.new("L", photo.size, 0)), (140, 235), 5)
im = picture(bg)
items = cs.split_items(im, True, DPI)
sizes = [tuple(round(v) for v in size_mm(i)) for i in items]
check("two pale cards and a photo: three items", len(items) == 3, str(sizes))
check("... each its own size", len(items) == 3 and all(
    any(near(s[0], a, 4) and near(s[1], b, 4) for s in sizes)
    for a, b in ((152, 51), (90, 55), (100, 70))), str(sizes))
boxes = cs.find_items(im, dpi=DPI)
check("find_items gives the same three boxes, top to bottom",
      len(boxes) == 3 and boxes[0][1] < boxes[1][1] < boxes[2][1], str(boxes))
check("not straightened: three whole boxes",
      [i.size for i in cs.split_items(im, False, DPI)]
      == [(b[2] - b[0], b[3] - b[1]) for b in boxes])

# ---- things that must stay as they were ---------------------------------
bg = glass()
lay(bg, (photo, Image.new("L", photo.size, 0)), (70, 80), 12)
lay(bg, (photo, Image.new("L", photo.size, 0)), (130, 200), -30)
im = picture(bg)
check("dark photos only: no paper edges seen", cs._sheets(im, DPI) == [])
items = cs.split_items(im, True, DPI)
check("... two items of the photo's size", len(items) == 2 and all(
    near(size_mm(i)[0], 100, 3) and near(size_mm(i)[1], 70, 3)
    for i in items), str([size_mm(i) for i in items]))

bg = glass()                               # a page of text with ruled lines
page = Image.new("RGB", (round(150 * MM), round(200 * MM)), (253,) * 3)
d = ImageDraw.Draw(page)
for y in range(200, page.height - 300, 60):
    for x in range(150, page.width - 200, 130):
        d.rectangle([x, y, x + 95, y + 22], fill=(40, 40, 40))
d.line([150, page.height - 220, page.width - 150, page.height - 220],
       fill=(30, 30, 30), width=4)         # a rule under the text
d.rectangle([150, 100, page.width - 150, 150], outline=(30, 30, 30), width=3)
lay(bg, (page, Image.new("L", page.size, 0)), (108, 150), 2)
im = picture(bg)
items = cs.split_items(im, True, DPI)
check("a page of text with rules: still one item, nothing cut off",
      len(items) == 1 and marks(items[0]) > marks(im) * 0.97,
      f"{len(items)} item(s), {[tuple(round(v) for v in size_mm(i)) for i in items]}")
lv = cs.deskew_angle(items[0], limit=8)
check("... and level", abs(lv) <= 0.6, f"{lv:+.1f}")

bg = np.full((round(297 * MM), round(216 * MM), 3), 25, np.float32)  # lid open
lay(bg, card(152, 51, ()), (108, 150), 20)
im = picture(bg)
items = cs.split_items(im, True, DPI)
w, h = size_mm(items[0])
check("lid open (dark around): the card by its outline, as before",
      len(items) == 1 and near(w, 152, 3) and near(h, 51, 3),
      f"{len(items)} item(s), {w:.1f} x {h:.1f}")
check("... no paper edges needed", cs._sheets(im, DPI) == [])

check("empty glass: the whole scan comes back",
      [i.size for i in cs.split_items(picture(glass()), True, DPI)]
      == [(round(216 * MM), round(297 * MM))])

# ---- other resolutions, and no resolution given -------------------------
bg = glass()
lay(bg, card(152, 51), (108, 150), 35)
full = picture(bg)
for dpi in (150, 600):
    im = full.resize((round(full.width * dpi / DPI), round(full.height * dpi / DPI)),
                     Image.LANCZOS)
    t = time.time()
    items = cs.split_items(im, True, dpi)
    w, h = (v * DPI / dpi for v in size_mm(items[0]))
    check(f"the strip at {dpi} dpi", len(items) == 1 and near(w, 152, 3)
          and near(h, 51, 3), f"{len(items)} item(s), {w:.1f} x {h:.1f} mm, "
          f"{time.time() - t:.1f} s")
items = cs.split_items(full, True)
w, h = size_mm(items[0])
check("the strip, resolution not given", len(items) == 1 and near(w, 152, 3)
      and near(h, 51, 3), f"{len(items)} item(s), {w:.1f} x {h:.1f} mm")
small = full.crop((round(15 * MM), round(60 * MM), round(200 * MM), round(240 * MM)))
items = cs.split_items(small, True, DPI)
w, h = size_mm(items[0])
check("the strip in a smaller scan area", len(items) == 1 and near(w, 152, 3)
      and near(h, 51, 3), f"{len(items)} item(s), {w:.1f} x {h:.1f} mm")
gray = cs.split_items(full.convert("L"), True, DPI)
check("the strip in gray", len(gray) == 1 and gray[0].mode == "L"
      and near(size_mm(gray[0])[0], 152, 3), str([i.size for i in gray]))

print(f"{time.time() - t0:.0f} s")
print("FAILED:", failed or "none")
sys.exit(1 if failed else 0)
