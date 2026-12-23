"""Checks of "Photo strip" (canoscan.find_frames) on drawn items; no scanner
needed.

    python tests/frames_test.py

One item, such as a photo-booth strip or a sheet of passport photos, is cut
into the separate pictures printed on it: at the bands of bare paper that
run right across between them."""
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import canoscan as cs  # noqa: E402

DPI = 300
MM = DPI / 25.4
failed = []
t0 = time.time()


def check(name, ok, note=""):
    print(("ok   " if ok else "FAIL ") + name + (f"  [{note}]" if note else ""))
    if not ok:
        failed.append(name)


def mm(box):
    return tuple(round(v / MM, 1) for v in box)


def near(a, b, tol):
    return abs(a - b) <= tol


def paper(w_mm, h_mm, tint=True, colour=254):
    """Bare paper as the scanner sees it: white, pink towards one end."""
    w, h = round(w_mm * MM), round(h_mm * MM)
    a = np.full((h, w, 3), colour, np.float32)
    if tint:
        a[:, :, 1] -= np.linspace(0, 16, w)[None, :]
    return Image.fromarray(a.clip(0, 255).astype(np.uint8))


def photo(d, x, y, w, h, seed=0):
    """A photo: dark ground, a face-coloured blob, a bright patch."""
    x, y, w, h = (v * MM for v in (x, y, w, h))
    d.rectangle([x, y, x + w, y + h], fill=(28 + seed * 3, 30, 34))
    d.ellipse([x + w * 0.25, y + h * 0.2, x + w * 0.75, y + h * 0.65],
              fill=(205, 160, 135))
    d.rectangle([x + w * 0.2, y + h * 0.7, x + w * 0.8, y + h * 0.97],
                fill=(120, 122, 118))
    d.rectangle([x + w * 0.05, y + h * 0.05, x + w * 0.2, y + h * 0.12],
                fill=(250, 250, 250))             # a white patch inside


def strip(gap=2.4, label=True, dust=False):
    """A photo-booth strip, 153 x 51 mm, lying on its side: a round logo
    with a line of writing beside it, three photos, small print at the end."""
    im = paper(153, 51)
    d = ImageDraw.Draw(im)
    d.ellipse([4 * MM, 5 * MM, 44 * MM, 45 * MM], fill=(215, 40, 65))
    for i in range(12):                           # sprigs around the logo
        d.line([24 * MM, 25 * MM, (24 + 22 * np.cos(i * 0.52)) * MM,
                (25 + 21 * np.sin(i * 0.52)) * MM], fill=(60, 110, 70), width=6)
    for y in np.arange(6, 44, 3.2):               # writing, up the strip
        d.rectangle([43.5 * MM, y * MM, 47 * MM, (y + 2.2) * MM],
                    fill=(225, 90, 120))
    x = 49.0
    for n in range(3):
        photo(d, x, 2.3, 31, 46.4, n)
        x += 31 + gap
    if label:
        for y in np.arange(4, 46, 1.6):
            d.rectangle([149 * MM, y * MM, 150.2 * MM, (y + 1.0) * MM],
                        fill=(120, 120, 120))
    if dust:
        rng = np.random.default_rng(3)
        for _ in range(60):
            px, py = rng.uniform(2, 151), rng.uniform(2, 49)
            d.ellipse([px * MM, py * MM, px * MM + 3, py * MM + 3],
                      fill=(90, 90, 90))
    return im


# ---- the photo-booth strip
s = strip()
t = time.time()
boxes = cs.find_frames(s, DPI)
took = time.time() - t
check("strip: four pictures", len(boxes) == 4,
      f"{len(boxes)}: {[mm(b) for b in boxes]}, {took:.2f} s")
if len(boxes) == 4:
    logo, *photos = boxes
    check("the writing stays with the logo",
          near(logo[0] / MM, 2.5, 2.5) and near(logo[2] / MM, 47.5, 1.2),
          str(mm(logo)))
    check("each photo whole, with a little paper around",
          all(near((b[2] - b[0]) / MM, 32, 0.8)
              and near((b[3] - b[1]) / MM, 47.4, 0.8) for b in photos),
          str([(round((b[2] - b[0]) / MM, 1), round((b[3] - b[1]) / MM, 1))
               for b in photos]))
    check("left to right", [b[0] for b in boxes] == sorted(b[0] for b in boxes))
    check("the small print at the end is left out",
          photos[-1][2] / MM < 148, f"last photo ends at {photos[-1][2] / MM:.1f} mm")
parts = cs.split_frames(s, DPI)
check("split_frames gives the pictures", [p.size for p in parts]
      == [(b[2] - b[0], b[3] - b[1]) for b in boxes] and parts[0].mode == "RGB")

up = s.rotate(90, expand=True)
boxes = cs.find_frames(up, DPI)
check("strip standing up: four, top to bottom", len(boxes) == 4
      and [b[1] for b in boxes] == sorted(b[1] for b in boxes),
      str([mm(b) for b in boxes]))

for dpi in (75, 150, 600):
    im = s.resize((round(s.width * dpi / DPI), round(s.height * dpi / DPI)),
                  Image.LANCZOS)
    boxes = cs.find_frames(im, dpi)
    w = [(b[2] - b[0]) / dpi * 25.4 for b in boxes[1:]]
    check(f"strip at {dpi} dpi", len(boxes) == 4
          and all(near(v, 32, 1.5) for v in w),
          f"{len(boxes)}, photo widths {[round(v, 1) for v in w]} mm")
check("strip, resolution not given", len(cs.find_frames(s)) == 4)
g = cs.split_frames(s.convert("L"), DPI)
check("strip in gray", len(g) == 4 and g[0].mode == "L", str(len(g)))
check("strip with dust on it", len(cs.find_frames(strip(dust=True), DPI)) == 4,
      str(len(cs.find_frames(strip(dust=True), DPI))))
check("strip without the small print", len(cs.find_frames(
    strip(label=False), DPI)) == 4)

# ---- photos that touch: nothing to cut at
tight = cs.find_frames(strip(gap=0.3), DPI)
check("photos a hair apart stay one picture", len(tight) == 2,
      str([mm(b) for b in tight]))

# ---- a sheet of passport photos, two rows of three
sheet = paper(120, 100, tint=False)
d = ImageDraw.Draw(sheet)
for r in range(2):
    for c in range(3):
        photo(d, 5 + c * 38, 4 + r * 48, 35, 45, r * 3 + c)
boxes = cs.find_frames(sheet, DPI)
order = [(round((b[1] / MM - 4) / 48), round((b[0] / MM - 5) / 38))
         for b in boxes]
check("passport sheet: six photos, row by row", len(boxes) == 6
      and order == [(r, c) for r in range(2) for c in range(3)]
      and all(near((b[2] - b[0]) / MM, 36, 0.8)
              and near((b[3] - b[1]) / MM, 46, 0.8) for b in boxes),
      f"{len(boxes)}: {order}")

# ---- one photo with a white border: nothing to cut
one = paper(100, 150, tint=False)
photo(ImageDraw.Draw(one), 8, 8, 84, 134)
check("one photo: no frames", cs.find_frames(one, DPI) == [])
kept = cs.split_frames(one, DPI)
check("one photo: handed back whole", len(kept) == 1 and kept[0] is one)

# ---- a strip printed on black
black = Image.new("RGB", (round(50 * MM), round(150 * MM)), (14, 14, 16))
d = ImageDraw.Draw(black)
for n in range(3):
    y = (4 + n * 48) * MM
    d.rectangle([4 * MM, y, 46 * MM, y + 44 * MM], fill=(150, 140, 120))
    d.ellipse([15 * MM, y + 8 * MM, 35 * MM, y + 30 * MM], fill=(210, 170, 150))
boxes = cs.find_frames(black, DPI)
check("strip on black paper: three photos", len(boxes) == 3,
      str([mm(b) for b in boxes]))

# ---- a page of text is not shredded into dozens of pieces
page = paper(210, 297, tint=False)
d = ImageDraw.Draw(page)
rng = np.random.default_rng(1)
y = 25.0
while y < 270:
    x = 25.0
    while x < 180:
        w = rng.uniform(4, 14)
        d.rectangle([x * MM, y * MM, (x + w) * MM, (y + 2.4) * MM],
                    fill=(40, 40, 40))
        x += w + 2
    y += 5.2 if int(y) % 9 else 11
t = time.time()
boxes = cs.find_frames(page, DPI)
check("page of text: few pieces, quickly", len(boxes) <= 6
      and time.time() - t < 3, f"{len(boxes)} pieces, {time.time() - t:.2f} s")

# ---- empty and tiny pictures do not trip it
check("blank paper", cs.find_frames(paper(100, 60), DPI) == [])
check("tiny picture", cs.find_frames(Image.new("RGB", (20, 12), "white"),
                                     DPI) == [])

# ---- the whole way: the strip askew on the glass, split, then cut
try:
    import cv2  # noqa: F401
except ImportError:
    cv2 = None
if cv2 is None:
    print("skip the strip on the glass: OpenCV is not installed")
else:
    w, h = round(216 * MM), round(297 * MM)
    a = np.full((h, w, 3), 254, np.float32)
    a[:, :, 1] -= np.linspace(0, 22, w)[None, :]
    bed = Image.fromarray(a.clip(0, 255).astype(np.uint8))
    piece = strip()
    ImageDraw.Draw(piece).line([0, 1, piece.width, 1], fill=(225, 222, 225),
                               width=3)           # the paper's shadow
    ImageDraw.Draw(piece).line([piece.width - 2, 0, piece.width - 2,
                                piece.height], fill=(225, 222, 225), width=3)
    alpha = Image.new("L", piece.size, 255)
    bed.paste(piece.rotate(-35, expand=True, resample=Image.BICUBIC),
              (round(25 * MM), round(80 * MM)),
              alpha.rotate(-35, expand=True, resample=Image.BICUBIC))
    items = cs.split_items(bed, True, DPI)
    cut = [f for i in items for f in cs.split_frames(i, DPI)]
    check("strip askew on the glass: one item, four pictures",
          len(items) == 1 and len(cut) == 4,
          f"{len(items)} item(s), {[tuple(round(v / MM, 1) for v in f.size) for f in cut]}")

print(f"{time.time() - t0:.0f} s")
print("FAILED:", failed or "none")
sys.exit(1 if failed else 0)
