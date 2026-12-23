"""Book mode and ID card mode on made-up scans, without a scanner.

    .venv\\Scripts\\python tests\\book_test.py [folder for its pictures]

Draws open books (two pages of text, a shadow or a thin line at the
binding, the dark surround of an open lid), lays them on the glass every
way round, and checks where book.py cuts them and in which order the pages
come out. The checks marked "(reads the text)" use Windows' text
recognition and are skipped where it is missing. Needs numpy.
"""
import sys, tempfile, time
sys.dont_write_bytecode = True
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageFilter
import canoscan as cs
import book

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="canoscan-book-"))
OUT.mkdir(exist_ok=True)
bad = []
def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""), flush=True)
    if not ok: bad.append(name)

WORDS = ("the quick brown fox jumps over the lazy dog while seven wizards quietly "
         "judge twelve boxing matches near the old stone bridge every morning").split()
def font(size):
    for name in ("arial.ttf", "segoeui.ttf", "DejaVuSans.ttf"):
        try: return ImageFont.truetype(name, size)
        except OSError: pass
    return ImageFont.load_default()

def page(w, h, title, seed, photo=False):
    """One book page: a title, lines of text, optionally a dark picture."""
    rng = np.random.default_rng(seed)
    im = Image.new("L", (w, h), 236)
    d = ImageDraw.Draw(im)
    d.text((w * 0.12, h * 0.06), title, font=font(round(h * 0.035)), fill=30)
    # a mark in one outer corner tells the pages apart, and which way is up:
    # top left on the left page, bottom right on the right page
    if "LEFT" in title: d.rectangle([w * 0.03, h * 0.015, w * 0.1, h * 0.05], fill=0)
    if "RIGHT" in title: d.rectangle([w * 0.9, h * 0.95, w * 0.97, h * 0.985], fill=0)
    y, f = h * 0.14, font(round(h * 0.022))
    while y < h * 0.9:
        if photo and h * 0.35 < y < h * 0.62:
            d.rectangle([w * 0.12, h * 0.35, w * 0.88, h * 0.62], fill=70)
            d.ellipse([w * 0.3, h * 0.4, w * 0.5, h * 0.55], fill=150)
            y = h * 0.65
            continue
        line = " ".join(rng.choice(WORDS, 9))
        d.text((w * 0.12, y), line, font=f, fill=40)
        y += h * 0.032
    return im

def spread(pw=620, ph=900, kind="shadow", surround=30, margin=40, off=0, photo=False):
    """An open book lying straight: (picture, where its binding is)."""
    left = page(pw + off, ph, "CHAPTER ONE LEFT", 1, photo)
    right = page(pw - off, ph, "CHAPTER TWO RIGHT", 2)
    book_im = Image.new("L", (2 * pw, ph), 236)
    book_im.paste(left, (0, 0)); book_im.paste(right, (pw + off, 0))
    a = np.asarray(book_im, np.float32)
    x = np.arange(2 * pw) - (pw + off)
    if kind == "shadow":                 # the pages curve down into the binding
        a *= (1 - 0.75 * np.exp(-(x / (pw * 0.06)) ** 2))[None, :]
    elif kind == "line":                 # a magazine lying flat
        a[:, pw + off - 1:pw + off + 2] *= 0.55
    book_im = Image.fromarray(a.clip(0, 255).astype(np.uint8))
    glass = Image.new("L", (2 * pw + 2 * margin, ph + 2 * margin), surround)
    glass.paste(book_im, (margin, margin))
    return glass.filter(ImageFilter.GaussianBlur(0.6)), margin + pw + off, (left, right)

def same(a, b):
    """How alike two pictures are after bringing them to one size (0 = equal)."""
    a = a.convert("L").resize((120, 170)); b = b.convert("L").resize((120, 170))
    return float(np.abs(np.asarray(a, np.float32) - np.asarray(b, np.float32)).mean())

def corner(p):
    """Which corner of a page carries the mark: 'tl', 'tr', 'bl', 'br' or '?'."""
    a = np.asarray(p.convert("L"), np.float32)
    h, w = a.shape
    ch, cw = round(h * 0.13), round(w * 0.2)
    dark = {"tl": a[:ch, :cw], "tr": a[:ch, -cw:], "bl": a[-ch:, :cw], "br": a[-ch:, -cw:]}
    share = {k: float((v < 20).mean()) for k, v in dark.items()}
    best = max(share, key=share.get)
    return best if share[best] > 0.02 else "?"
def first_is_left(pages, originals=None):
    return [corner(p) for p in pages] == ["tl", "br"]

try:
    import scan_extras
    scan_extras.ocr_words(page(600, 300, "TEXT RECOGNITION WORKS", 3))
    reads = True
except Exception as e:
    reads = False
    print("text recognition not available:", str(e)[:70])

# ---- where the binding is
for kind, surround, label in (("shadow", 30, "shadow, lid open"), ("shadow", 236, "shadow, white lid"),
                              ("line", 236, "thin line (flat magazine)"), ("line", 30, "thin line, lid open")):
    im, at, orig = spread(kind=kind, surround=surround)
    im.save(OUT / f"spread_{kind}_{surround}.png")
    halves, sideways, found = book.split_book(im)
    cut = halves[0].width + (book.trim_dark(im)[0] if surround < 100 else 0)
    check(f"binding found: {label}", found and not sideways and abs(cut - at) <= 4, f"cut at {cut}, binding at {at}")
    check(f"... pages left then right", first_is_left(halves, orig), f"{halves[0].size} {halves[1].size}")
im, at, orig = spread(surround=30)
check("dark surround trimmed", abs(sum(h.width for h in book.split_book(im)[0]) - 1240) <= 8 and abs(book.split_book(im)[0][0].height - 900) <= 8, str([h.size for h in book.split_book(im)[0]]))
im, at, orig = spread(off=70)
halves, sideways, found = book.split_book(im)
check("binding off the middle", found and abs(halves[0].width + book.trim_dark(im)[0] - at) <= 4, f"pages {halves[0].width} and {halves[1].width} px wide")
im, at, orig = spread(photo=True)
halves, sideways, found = book.split_book(im)
check("a dark picture on a page is not the binding", found and abs(halves[0].width + book.trim_dark(im)[0] - at) <= 4)
im, at, orig = spread(kind="none", surround=236)
halves, sideways, found = book.split_book(im)
check("no binding to see: cut in the middle, and said so", not found and abs(halves[0].width - im.width // 2) <= 1)
single = page(700, 990, "ONE PAGE ONLY", 5)
halves, sideways, found = book.split_book(single)
check("a single page: nothing found", not found, f"sideways {sideways}")

# ---- every way round on the glass
im, at, orig = spread()
for deg, label in ((0, "straight"), (180, "upside down"), (90, "top of the book to the right"), (270, "top of the book to the left")):
    laid = im.rotate(deg, expand=True)        # counter-clockwise, as PIL turns
    halves, sideways, found = book.split_book(laid)
    need = {0: 0, 180: 180, 90: 90, 270: 270}[deg]    # the clockwise turn that undoes it
    check(f"{label}: binding", found and sideways == (deg in (90, 270)), f"sideways {sideways}")
    pages = book.arrange(halves, need)
    check(f"{label}: pages upright and in order after a turn of {need}", first_is_left(pages, orig) and pages[0].height > pages[0].width)
    if reads:
        t0 = time.time(); got = book.upright(halves, sideways)
        check(f"{label}: the turn is read from the text (reads the text)", got == need, f"{got} in {time.time() - t0:.1f}s")
check("right-to-left book", first_is_left(book.arrange(book.split_book(im)[0], 0, True)[::-1], orig))
blank = [Image.new("L", (600, 900), 236)] * 2
check("no text: no opinion on the turn", book.upright(blank, False, read=lambda p: []) is None)
check("no text recognition: no opinion", book.upright(book.split_book(im)[0], False, read=lambda p: 1 / 0) is None)

# ---- slightly crooked, then straightened by the app
im, at, orig = spread()
crooked = im.rotate(1.6, expand=True, fillcolor=30)
flat, angle = cs.straighten(crooked)
halves, sideways, found = book.split_book(flat)
check("crooked by 1.6 degrees, straightened first", found and first_is_left(halves, orig) and abs(angle) > 0.8, f"turned back by {angle:.1f}")
halves, sideways, found = book.split_book(crooked)
check("crooked by 1.6 degrees, not straightened: still found", found and first_is_left(halves, orig), f"found {found}, marks {[corner(p) for p in halves]}")

# ---- colour, and a full-size scan
big, at, orig = spread(pw=1650, ph=2340, margin=90)
rgb = Image.merge("RGB", [big, big.point(lambda v: v * 0.97), big.point(lambda v: v * 0.9)])
t0 = time.time(); halves, sideways, found = book.split_book(rgb)
check("colour scan at 300 dpi size", found and halves[0].mode == "RGB" and abs(halves[0].width + book.trim_dark(rgb)[0] - at) <= 8, f"{rgb.size} in {time.time() - t0:.2f}s")

# ---- ID card
def card(w, h, text, colour):
    c = Image.new("RGB", (w, h), colour)
    d = ImageDraw.Draw(c)
    d.rectangle([w * 0.06, h * 0.15, w * 0.34, h * 0.8], fill=(90, 90, 110))
    d.text((w * 0.4, h * 0.2), text, font=font(round(h * 0.12)), fill=(20, 20, 40))
    return c
dpi = 300
cw, ch = round(85.6 / 25.4 * dpi), round(54 / 25.4 * dpi)
def on_glass(c, angle, where):
    glass = Image.new("RGB", (round(216 / 25.4 * dpi), round(130 / 25.4 * dpi)), (246, 246, 244))
    r = c.rotate(angle, expand=True, fillcolor=(246, 246, 244), resample=Image.BICUBIC)
    glass.paste(r, where)
    return glass
front = book.card_item(on_glass(card(cw, ch, "FRONT 1234", (205, 222, 240)), 4, (300, 200)))
back = book.card_item(on_glass(card(cw, ch, "BACK 5678", (232, 226, 205)), -3, (420, 260)))
check("card cut out and levelled", abs(front.width - cw) <= 14 and abs(front.height - ch) <= 14 and abs(back.width - cw) <= 14, f"{front.size} and {back.size}, card is {(cw, ch)}")
upr = book.card_item(on_glass(card(cw, ch, "FRONT 1234", (205, 222, 240)), 90, (300, 100)))
check("a card standing on end is laid on its long side", upr.width > upr.height and abs(upr.width - cw) <= 14, str(upr.size))
pg = book.id_page(front, back, dpi)
a = np.asarray(pg.convert("L"), np.float32)
rows = np.where((a < 235).mean(axis=1) > 0.2)[0]
cols = np.where((a < 235).mean(axis=0) > 0.1)[0]
gaps = np.where(np.diff(rows) > 5)[0]
check("both sides on one A4 page", pg.size == (2480, 3508) and pg.mode == "RGB" and len(gaps) == 1, f"{pg.size}, cards in rows {rows[0]}..{rows[gaps[0]] if len(gaps) else '?'} and {rows[gaps[0] + 1] if len(gaps) else '?'}..{rows[-1]}")
check("at true size, centred", abs((rows[gaps[0]] - rows[0]) - front.height) <= 6 and abs((cols[0] + cols[-1]) / 2 - 1240) <= 8 and abs((rows[0] + rows[-1]) / 2 - 1754) <= 8, f"front {front.height} px high on the page {rows[gaps[0]] - rows[0]}")
check("front above back", same(pg.crop((cols[0], rows[0], cols[-1], rows[gaps[0]])), front) < same(pg.crop((cols[0], rows[0], cols[-1], rows[gaps[0]])), back))
pg.save(OUT / "id_page.png")
g = book.id_page(front.convert("L"), back.convert("L"), 150)
check("gray sides give a gray page", g.mode == "L" and g.size == (1240, 1754))
wide = book.id_page(Image.new("RGB", (3000, 1500), "gray"), back, dpi)
check("a side wider than the page is made smaller", (np.asarray(wide.convert("L")) < 200).any(axis=0).sum() <= 0.9 * 2480 + 2)
nothing = book.card_item(Image.new("RGB", (900, 500), (246, 246, 244)))
check("empty glass: the whole scan comes back", nothing.size == (900, 500))
print("pictures in", OUT)
print("FAILED:", bad or "none")
sys.exit(1 if bad else 0)
