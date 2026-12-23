"""Book mode and ID card mode.

Book mode: an open book on the glass is one scan with two pages. The
binding shows as a dark band (the pages curve away from the glass there) or,
on a flat magazine, as a thin dark line. find_binding() looks for it near
the middle, across or along the scan, and split_book() cuts the scan there.

A book usually lies sideways on an A4 scanner. The two halves then need a
quarter turn, and which way depends on where the top of the book points;
upright() lets Windows' text recognition decide, by reading a page both
ways.

ID card mode: card_item() cuts the card out of a scan of each side, and
id_page() puts the two sides on one page at their true size.

Needs numpy.
"""
from PIL import Image

import canoscan as cs

DARK_EDGE = 70       # gray level under which an outer strip is "no book":
#                      what the scanner sees past the book with the lid open
MIN_DIP = 7.0        # gray levels the binding must be darker than both pages
CARD_GAP_MM = 12     # between the two sides of a card on the page


class BookError(RuntimeError):
    pass


def _np():
    try:
        import numpy
        return numpy
    except ImportError:
        raise BookError("Book and ID card mode need numpy "
                        "(run setup.bat to install it).")


def trim_dark(img):
    """Cut away the dark surround of a book scanned with the lid open:
    the box (x0, y0, x1, y1) of what is left. Only strips that are dark
    all along are taken off, so a page is never cut into."""
    np = _np()
    small = img.convert("L")
    small.thumbnail((400, 400))
    a = np.asarray(small, np.float32)
    h, w = a.shape

    def edge(profile):
        dark = profile < DARK_EDGE
        lo = 0
        while lo < len(dark) // 3 and dark[lo]:
            lo += 1
        hi = len(dark)
        while hi > 2 * len(dark) // 3 and dark[hi - 1]:
            hi -= 1
        return lo, hi

    # a strip counts by its brighter part: a page edge with a dark photo on
    # it still has paper somewhere
    x0, x1 = edge(np.percentile(a, 80, axis=0))
    y0, y1 = edge(np.percentile(a, 80, axis=1))
    fx, fy = img.width / w, img.height / h
    return (round(x0 * fx), round(y0 * fy), round(x1 * fx), round(y1 * fy))


def _dip(profile, lo=0.3, hi=0.7):
    """The deepest dark valley in the middle part of a brightness profile:
    (position, depth). The depth is how far the valley lies under the
    brightest point within reach on each side, the lower of the two."""
    np = _np()
    n = len(profile)
    if n < 20:
        return n // 2, 0.0
    p = np.convolve(profile, np.ones(3) / 3, mode="same")
    reach = max(4, n // 8)
    best, where = 0.0, n // 2
    for i in range(int(n * lo), int(n * hi)):
        left = p[max(0, i - reach):i].max()
        right = p[i + 1:i + 1 + reach].max()
        depth = min(left, right) - p[i]
        if depth > best:
            best, where = depth, i
    return where, float(best)


def find_binding(img):
    """Where the binding of an open book runs in a scan:
    (sideways, position, found).

    sideways is False for a binding from top to bottom (the pages lie left
    and right) and True for one from left to right (the book lies turned
    on the glass). position is the pixel column, or row, to cut at.
    found is False if nothing like a binding showed; the position is then
    the middle of the longer side."""
    np = _np()
    small = img.convert("L")
    k = min(1.0, 900 / max(small.size))
    if k < 1:
        small = small.resize((max(1, round(small.width * k)),
                              max(1, round(small.height * k))), Image.BOX)
    a = np.asarray(small, np.float32)
    h, w = a.shape
    # The brighter part of each column (its 85th percentile): on a page
    # that is the paper between the lines, however dense the text; in the
    # binding the whole column is dark.
    x, dx = _dip(np.percentile(a, 85, axis=0))
    y, dy = _dip(np.percentile(a, 85, axis=1))
    # an open book is longer across its binding than along it
    if w >= h:
        dx *= 1.5
    else:
        dy *= 1.5
    if max(dx, dy) < MIN_DIP:
        return (h > w, (img.height if h > w else img.width) // 2, False)
    if dx >= dy:
        return False, min(img.width - 1, round((x + 0.5) / k)), True
    return True, min(img.height - 1, round((y + 0.5) / k)), True


def split_book(img):
    """Cut the scan of an open book at its binding:
    ([first half, second half], sideways, found). The halves are in the
    order they lie on the glass (left then right, or top then bottom) and
    not turned; see upright() and arrange()."""
    box = trim_dark(img)
    if (box[2] - box[0]) * (box[3] - box[1]) < 0.98 * img.width * img.height \
            and box[2] - box[0] > 32 and box[3] - box[1] > 32:
        img = img.crop(box)
    sideways, at, found = find_binding(img)
    if sideways:
        halves = [img.crop((0, 0, img.width, at)),
                  img.crop((0, at, img.width, img.height))]
    else:
        halves = [img.crop((0, 0, at, img.height)),
                  img.crop((at, 0, img.width, img.height))]
    return halves, sideways, found


def _words(img, read):
    """How much text recognition makes of a page: letters in words of
    three letters or more."""
    try:
        return sum(len(w[0]) for line in read(img) for w in line
                   if len(w[0]) >= 3 and w[0].isalpha())
    except Exception:              # no recognition on this PC: no opinion
        return 0


def upright(halves, sideways, read=None):
    """Which way the top of the book points, read from its text: the turn
    in degrees, clockwise, that sets the pages upright (0 or 180 for a
    book that lies straight, 90 or 270 for one that lies sideways), or
    None if the text does not say (pictures only, or no text recognition).

    `read(picture)` returns lines of words, as scan_extras.ocr_words."""
    if read is None:
        import scan_extras
        read = scan_extras.ocr_words
    # the half with more on it, small enough to be read quickly
    page = max(halves, key=lambda p: _ink(p))
    page = page.convert("L")
    page.thumbnail((1400, 1400))
    turns = (90, 270) if sideways else (0, 180)
    score = [_words(turn(page, t), read) for t in turns]
    if max(score) < 12 or max(score) < 2 * (min(score) + 4):
        return None
    return turns[score.index(max(score))]


def _ink(img):
    np = _np()
    small = img.convert("L")
    small.thumbnail((200, 200))
    return float(np.asarray(small, np.float32).std())


def turn(img, degrees):
    """Turn a picture clockwise by 0, 90, 180 or 270 degrees."""
    how = {90: Image.ROTATE_270, 180: Image.ROTATE_180,
           270: Image.ROTATE_90}.get(degrees % 360)
    return img.transpose(how) if how else img


def arrange(halves, degrees, right_to_left=False):
    """Turn the two halves upright and put them in reading order.

    Turned by 0 the left half is the first page; turned by 180 the book
    lay upside down and the right half is. A book whose top points left
    (turn 90) has its first page in the lower half, one whose top points
    right (turn 270) in the upper half."""
    pages = [turn(p, degrees) for p in halves]
    if degrees % 360 in (90, 180):
        pages.reverse()
    if right_to_left:
        pages.reverse()
    return pages


# ---------------------------------------------------------- ID card ----

def card_item(img, dpi=None):
    """The card in a scan of part of the glass: the largest item on it,
    levelled and trimmed, lying on its long side. The whole scan comes
    back if nothing stands out from the glass."""
    def area(b):
        return (b[2] - b[0]) * (b[3] - b[1])

    def largest(picture):
        boxes = cs.find_items(picture)
        return max(boxes, key=area) if boxes else None

    found = cs._items(img, dpi=dpi)
    if not found:
        return img
    box, sheet = max(found, key=lambda it: area(it[0]))
    if sheet:                  # a pale card, found by the edge of its paper
        item = cs._cut_sheet(img, sheet)
        return item.transpose(Image.ROTATE_90) \
            if item.height > item.width else item
    # Level the whole scan, not the cut-out: around the cut-out there is no
    # glass left to tell a plain, pale card from.
    angle = cs.deskew_angle(img.crop(box))
    if angle:
        img = cs.rotate_fine(img, angle, expand=True)
        box = largest(img) or box
    # find_items() is coarse (a 240-pixel mask): trim again on a cut-out
    # with some glass left around it
    pad = round(0.08 * max(box[2] - box[0], box[3] - box[1]))
    item = cs.crop_to_content(img.crop((
        max(0, box[0] - pad), max(0, box[1] - pad),
        min(img.width, box[2] + pad), min(img.height, box[3] + pad))))
    if item.height > item.width:
        item = item.transpose(Image.ROTATE_90)
    return item


def id_page(front, back, dpi, paper=(210.0, 297.0)):
    """Both sides of a card on one white page of `paper` mm, at their true
    size (made smaller only if a side is wider than the page), the front
    above the back, in the middle of the page."""
    colour = "RGB" if "RGB" in (front.mode, back.mode) else "L"
    W, H = (round(mm / 25.4 * dpi) for mm in paper)
    gap = round(CARD_GAP_MM / 25.4 * dpi)
    sides = [s.convert(colour) for s in (front, back)]
    room_w, room_h = 0.9 * W, (0.9 * H - gap) / 2
    k = min([1.0] + [room_w / s.width for s in sides]
            + [room_h / s.height for s in sides])
    if k < 1:
        sides = [s.resize((max(1, round(s.width * k)),
                           max(1, round(s.height * k))), Image.LANCZOS)
                 for s in sides]
    page = Image.new(colour, (W, H), "white")
    y = (H - sides[0].height - gap - sides[1].height) // 2
    for s in sides:
        page.paste(s, ((W - s.width) // 2, y))
        y += s.height + gap
    return page
