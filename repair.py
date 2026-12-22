"""Photo repairs: a colour cast, dust and scratches, unwanted objects.

    colour(img, restore, warmth, tint)        -> img   (cheap, used per redraw)
    remove_dust(img, strength, dpi)           -> (img, pixels changed)
    remove_object(img, stroke, diameter)      -> (box, patch) or None

colour() and remove_dust() need numpy; remove_object() also needs OpenCV
(`opencv-python-headless`), which fills the painted area from its
surroundings. All three take and return PIL images in mode RGB or L.
"""
import math

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

try:                       # optional: only remove_object() cannot do without
    import cv2
except ImportError:
    cv2 = None


class RepairError(RuntimeError):
    pass


# ---------------------------------------------------------------- colour ----

def _cast_curves(img):
    """Per-channel (low, high, gamma) that undo a colour cast.

    An old print fades unevenly: one dye goes first, so the picture turns
    red or yellow and flat. Each channel gets its own black and white point
    (which restores contrast and most of the balance), then its midtones are
    bent until the parts of the picture that are nearly gray are gray."""
    small = img.copy()
    small.thumbnail((256, 256))
    a = np.asarray(small, np.float32)
    lo = np.percentile(a, 0.5, axis=(0, 1))
    hi = np.percentile(a, 99.5, axis=(0, 1))
    flat = hi - lo < 24                    # a channel with nothing in it
    lo, hi = np.where(flat, 0, lo), np.where(flat, 255, hi)
    s = np.clip((a - lo) / (hi - lo), 0.0, 1.0)
    luma = s.mean(axis=2)
    mid = (luma > 0.2) & (luma < 0.8)
    colourful = s.max(axis=2) - s.min(axis=2)
    neutral = mid & (colourful < 0.25)
    if neutral.sum() >= 0.02 * mid.size:   # enough near-gray to go by
        pick, strength = neutral, 1.0
    elif mid.sum() >= 0.02 * mid.size:     # else the whole midtones, gently
        pick, strength = mid, 0.5
    else:
        return lo, hi, np.ones(3)
    means = np.clip(s[pick].mean(axis=0), 0.05, 0.95)
    target = float(means.mean())
    gamma = np.log(target) / np.log(means)
    gamma = np.clip(1 + strength * (gamma - 1), 0.5, 2.0)
    return lo, hi, gamma


def white_point(img, x, y, radius=6):
    """Channel gains (r, g, b) that make the spot at (x, y) neutral gray,
    for colour(balance=...). None if the spot is too dark to tell."""
    if img.mode != "RGB":
        return None
    r = max(1, int(radius))
    box = (max(0, int(x) - r), max(0, int(y) - r),
           min(img.width, int(x) + r + 1), min(img.height, int(y) + r + 1))
    if box[2] <= box[0] or box[3] <= box[1]:
        return None
    mean = np.asarray(img.crop(box), np.float32).reshape(-1, 3).mean(axis=0)
    if mean.min() < 12:
        return None
    gray = float(mean @ np.array([0.299, 0.587, 0.114], np.float32))
    return [round(float(v), 4) for v in np.clip(gray / mean, 0.4, 2.5)]


def colour(img, restore=False, warmth=0, tint=0, balance=None):
    """Colour corrections for an RGB image; anything else comes back as is.

    balance: channel gains from white_point(), applied first.
    restore: undo a colour cast (see _cast_curves).
    warmth:  -100 (bluer) .. 100 (more yellow-red).
    tint:    -100 (greener) .. 100 (more magenta)."""
    if img.mode != "RGB":
        return img
    if balance:
        ramp = np.arange(256, dtype=np.float32)
        img = img.point([v for c in range(3) for v in np.clip(
            ramp * balance[c] + 0.5, 0, 255).astype(np.uint8).tolist()])
    if not (restore or warmth or tint):
        return img
    x = np.arange(256, dtype=np.float32)
    lo, hi, gamma = _cast_curves(img) if restore else (
        np.zeros(3), np.full(3, 255.0), np.ones(3))
    w, t = warmth / 100.0, tint / 100.0
    gain = (1 + 0.25 * w + 0.08 * t, 1 - 0.20 * t, 1 - 0.25 * w + 0.08 * t)
    lut = []
    for c in range(3):
        v = np.clip((x - lo[c]) / (hi[c] - lo[c]), 0, 1) ** gamma[c]
        lut.extend(np.clip(v * gain[c] * 255 + 0.5, 0, 255).astype(np.uint8)
                   .tolist())
    return img.point(lut)


# ------------------------------------------------------ dust and scratches ----

def _rank(a, k, fn):
    """The smallest (fn=np.minimum) or largest (np.maximum) value in each
    k x k neighbourhood of a 2-D array."""
    r = k // 2
    for axis in (0, 1):
        pad = [(0, 0), (0, 0)]
        pad[axis] = (r, r)
        p = np.pad(a, pad, mode="edge")
        n = a.shape[axis]
        out = None
        for i in range(k):
            view = p[i:i + n] if axis == 0 else p[:, i:i + n]
            out = view.copy() if out is None else fn(out, view, out=out)
        a = out
    return a


def _mean(a, radius):
    """Mean over a (2*radius+1) square around each pixel of a uint8 array."""
    return np.asarray(Image.fromarray(a, "L").filter(
        ImageFilter.BoxBlur(radius)))


def _specks(plane, k, threshold, factor, bright):
    """Mask of small bright (or dark) things in a gray plane.

    What an opening with a k x k window takes away is everything bright
    that is narrower than k: specks, thin scratches, but also print screen
    dots and fine texture. So a pixel only counts when it stands out
    `factor` times more than such things do on average around it."""
    if bright:
        found = plane - _rank(_rank(plane, k, np.minimum), k, np.maximum)
    else:
        found = _rank(_rank(plane, k, np.maximum), k, np.minimum) - plane
    usual = _mean(found, 3 * k).astype(np.float32)
    return (found > threshold) & (found > factor * usual + 4)


CROWD = 5     # more specks than this within a few mm are texture, not dust


def _sift(light, dark, k, lines):
    """Drop from the two masks what is more likely part of the picture.

    Dust lies alone; print screen dots, grain and foliage come in crowds.
    A long thin dark line is usually drawn (an outline, a letter, a seam),
    a long thin light one usually a scratch. Needs OpenCV; without it the
    masks are used as they are."""
    both = light | dark
    if cv2 is None or not both.any():
        return both
    n, labels, stats, centres = cv2.connectedComponentsWithStats(
        both.view(np.uint8), connectivity=8)
    h, w = both.shape
    cx = np.clip(np.rint(centres[1:, 0]).astype(int), 0, w - 1)
    cy = np.clip(np.rint(centres[1:, 1]).astype(int), 0, h - 1)
    dots = np.zeros(both.shape, np.float32)
    np.add.at(dots, (cy, cx), 1)
    span = 6 * k + 1
    near = cv2.boxFilter(dots, -1, (span, span), normalize=False,
                         borderType=cv2.BORDER_CONSTANT)[cy, cx]
    area = stats[1:, cv2.CC_STAT_AREA]
    long = np.maximum(stats[1:, cv2.CC_STAT_WIDTH],
                      stats[1:, cv2.CC_STAT_HEIGHT]) > 3 * k
    is_dark = np.bincount(labels[dark], minlength=n)[1:] > area / 2
    keep = (near <= CROWD) | (long & ~is_dark)
    if not lines:
        keep &= ~(long & is_dark)
    return np.concatenate(([False], keep))[labels]


def _fill(src, mask, reach):
    """Replace the masked pixels of an array by what surrounds them."""
    if cv2 is not None:
        return cv2.inpaint(src, mask, reach, cv2.INPAINT_TELEA)
    def box(a, r):                     # sum over a (2r+1) square
        k = 2 * r + 1
        c = np.pad(np.pad(a, r, mode="edge"), ((1, 0), (1, 0))).cumsum(
            0, dtype=np.float64).cumsum(1)
        return c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]

    keep = (mask == 0).astype(np.float32)        # mean of the good neighbours
    weight = box(keep, 2 * reach)
    planes = src[..., None] if src.ndim == 2 else src
    out = planes.copy()
    for c in range(planes.shape[2]):
        value = box(planes[..., c] * keep, 2 * reach) / np.maximum(weight, 1)
        out[..., c] = np.where(mask > 0, np.clip(value + 0.5, 0, 255),
                               planes[..., c])
    return out[..., 0] if src.ndim == 2 else out


def remove_dust(img, strength=50, dpi=300, progress=None, lines=False):
    """Remove specks and thin scratches: (image, number of pixels changed).

    Finds what is small (up to about 0.6 mm across), much lighter or darker
    than what is around it, and alone; fills only those pixels from their
    neighbours. `strength` 0..100 sets how little a speck has to stand out.
    `lines` also takes long thin dark lines (a hair on the glass), which are
    otherwise left alone because drawn lines look the same. A full stop
    looks like a speck to this, so it suits photos better than text."""
    if img.mode not in ("RGB", "L"):
        img = img.convert("L" if img.mode == "1" else "RGB")
    strength = max(0, min(100, strength))
    k = max(5, int(round(dpi / 300 * 7)) | 1)
    threshold = 95 - 0.7 * strength
    factor = 6.0 - 0.03 * strength
    reach = max(3, k // 2)
    out = img.copy()
    changed, band, pad = 0, 1024, 8 * k
    for top in range(0, img.height, band):
        y0, y1 = max(0, top - pad), min(img.height, top + band + pad)
        src = np.asarray(img.crop((0, y0, img.width, y1)))
        # A light speck lifts every channel, a dark one lowers every channel.
        low = src.min(axis=2) if src.ndim == 3 else src
        high = src.max(axis=2) if src.ndim == 3 else src
        mask = _sift(_specks(low, k, threshold, factor, True),
                     _specks(high, k, threshold, factor, False), k, lines)
        r0 = top - y0
        r1 = r0 + min(band, img.height - top)
        if mask[r0:r1].any():
            mask = _rank(mask.view(np.uint8) * 255, 3, np.maximum)  # the halo
            fixed = _fill(src, mask, reach)
            keep = Image.fromarray(mask[r0:r1], "L")
            changed += int(np.count_nonzero(mask[r0:r1]))
            out.paste(Image.fromarray(fixed[r0:r1], img.mode), (0, top), keep)
        if progress:
            progress(100 * min(img.height, top + band) / img.height)
    return out, changed


# ----------------------------------------------------------- object removal ----

PATCH = 7             # side of the patches that are compared, pixels
WORK_PIXELS = 16000   # the search runs at a size where the hole is this big


def _halve(img, hole):
    """Half-size copies of a float picture (h, w, c) and its hole mask.

    A small pixel is made of the known pixels under it only, and is known
    itself when at least half of them are: a thin strip of picture between
    the hole and something else must not vanish, or that something else
    would seem to touch the hole and get drawn into it."""
    ph, pw = hole.shape[0] % 2, hole.shape[1] % 2
    if ph or pw:
        img = np.pad(img, ((0, ph), (0, pw), (0, 0)), mode="edge")
        hole = np.pad(hole, ((0, ph), (0, pw)), mode="edge")
    h, w = hole.shape[0] // 2, hole.shape[1] // 2
    known = (~hole).astype(np.float32)
    share = known.reshape(h, 2, w, 2).sum(axis=(1, 3))
    small = (img * known[..., None]).reshape(h, 2, w, 2, -1).sum(axis=(1, 3))
    return ((small / np.maximum(share, 1)[..., None]).astype(np.float32),
            share < 2)


def _patch_level(img, hole, nnf, rng, rounds):
    """One size of the patch-matching fill: (picture, matches) or None.

    Every patch that touches the hole looks for the patch outside the hole
    that is most like it (`nnf`, its centre per pixel); the hole is then
    rebuilt from what those matches say each of its pixels should be, and
    the search is repeated on the result. Matches are found the PatchMatch
    way: try what a neighbour found, shifted along; try at random around
    the best so far, ever closer."""
    r = PATCH // 2
    h, w, ch = img.shape
    near = cv2.dilate(hole.astype(np.uint8),
                      np.ones((PATCH, PATCH), np.uint8)) > 0
    valid = ~near                      # patches made of known pixels only
    vy, vx = np.nonzero(valid)
    if len(vy) < 4 * PATCH * PATCH:
        return None                    # nothing left to copy from
    ty, tx = np.nonzero(near)
    n = len(ty)
    idx = np.full((h, w), -1, np.int32)
    idx[ty, tx] = np.arange(n)
    wp = w + 2 * r
    oy, ox = np.mgrid[-r:r + 1, -r:r + 1]
    offs = (oy * wp + ox).ravel()
    tbase = (ty + r) * wp + tx + r
    if nnf is None:
        pick = rng.integers(0, len(vy), n)
        sy, sx = vy[pick], vx[pick]
    else:
        sy, sx = nnf[ty, tx, 0].copy(), nnf[ty, tx, 1].copy()
        bad = sy < 0                   # had no match at the size below
        bad |= ~valid[np.maximum(sy, 0), np.maximum(sx, 0)]
        if bad.any():
            pick = rng.integers(0, len(vy), int(bad.sum()))
            sy[bad], sx[bad] = vy[pick], vx[pick]
    hy, hx = np.nonzero(hole)
    img = img.copy()
    cost = np.zeros(n, np.float32)
    # What a patch knows for sure (pixels outside the hole) counts for more
    # than what is only a guess so far.
    sure = np.where(np.pad(hole, r).reshape(-1)[tbase[:, None] + offs],
                    0.3, 1.0).astype(np.float32)

    def padded():
        return np.pad(img, ((r, r), (r, r), (0, 0)), mode="edge").reshape(
            -1, ch)

    def vote(flat, weight):
        acc = np.zeros((len(hy), ch), np.float32)
        total = np.zeros(len(hy), np.float32)
        for dy in range(-r, r + 1):
            for dx in range(-r, r + 1):
                qy, qx = hy - dy, hx - dx
                ok = (qy >= 0) & (qy < h) & (qx >= 0) & (qx < w)
                j = idx[qy[ok], qx[ok]]
                src = (sy[j] + dy + r) * wp + sx[j] + dx + r
                wj = weight[j]
                acc[ok] += flat[src] * wj[:, None]
                total[ok] += wj
        img[hy, hx] = acc / total[:, None]

    if nnf is not None:                # a first guess from the size below
        vote(padded(), np.ones(n, np.float32))
    for _ in range(rounds):
        flat = padded()
        mine = flat[tbase[:, None] + offs]

        def cost_of(sel, cy, cx):
            d = flat[((cy + r) * wp + cx + r)[:, None] + offs] - mine[sel]
            return np.einsum("ijk,ijk,ij->i", d, d, sure[sel])

        def attempt(sel, cy, cx):
            if len(sel):
                c = cost_of(sel, cy, cx)
                better = c < cost[sel]
                s = sel[better]
                sy[s], sx[s], cost[s] = cy[better], cx[better], c[better]

        everyone = np.arange(n)
        cost[:] = cost_of(everyone, sy, sx)
        for sweep in range(2):
            for jump in ((1, 2, 4) if sweep == 0 else (1,)):
                for dy, dx in ((0, jump), (0, -jump), (jump, 0), (-jump, 0)):
                    ny, nx = ty - dy, tx - dx
                    ok = (ny >= 0) & (ny < h) & (nx >= 0) & (nx < w)
                    j = idx[np.clip(ny, 0, h - 1), np.clip(nx, 0, w - 1)]
                    cy, cx = sy[j] + dy, sx[j] + dx
                    ok &= (j >= 0) & (cy >= 0) & (cy < h) & (cx >= 0) & (cx < w)
                    sel = np.nonzero(ok)[0]
                    sel = sel[valid[cy[sel], cx[sel]]]
                    attempt(sel, cy[sel], cx[sel])
            reach = max(h, w) // (2 if sweep == 0 else 8)
            while reach >= 1:
                cy = np.clip(sy + rng.integers(-reach, reach + 1, n), 0, h - 1)
                cx = np.clip(sx + rng.integers(-reach, reach + 1, n), 0, w - 1)
                sel = np.nonzero(valid[cy, cx])[0]
                attempt(sel, cy[sel], cx[sel])
                reach //= 2
        # the better a match, the more its opinion counts
        soft = float(np.percentile(cost, 75)) + 1e-3
        vote(flat, np.exp(-cost / soft).astype(np.float32) + 1e-6)
    found = np.full((h, w, 2), -1, np.int32)
    found[ty, tx, 0], found[ty, tx, 1] = sy, sx
    return img, found, near


def _tone_shift(img, hole):
    """How much to lighten or darken the fill, per pixel, so that it meets
    its surroundings without a step in brightness or colour.

    Pieces copied from elsewhere can be a shade off. Along the rim, compare
    the fill just inside with the picture just outside; where they are the
    same thing (a small difference) take that difference, and spread it
    smoothly over the hole. Big differences are real edges: left alone."""
    h, w, ch = img.shape
    inside = hole.astype(np.float32)
    outside = 1 - inside

    def mean(weight):
        m = cv2.blur(img * weight[..., None], (9, 9)).reshape(h, w, ch)
        return m / np.maximum(cv2.blur(weight, (9, 9)), 1e-3)[..., None]

    ring = (cv2.dilate(hole.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
            ) & ~hole
    step = mean(outside) - mean(inside)
    alike = ring & (np.abs(step).max(axis=2) < 24)
    if alike.sum() < 0.3 * ring.sum():
        return None
    coded = np.full((h, w, ch), 128, np.uint8)
    coded[alike] = np.clip(step[alike] * 2 + 128.5, 0, 255)
    unknown = (hole | (ring & ~alike)).astype(np.uint8) * 255
    spread = cv2.inpaint(coded if ch > 1 else coded[..., 0], unknown, 5,
                         cv2.INPAINT_TELEA).reshape(h, w, ch)
    shift = cv2.GaussianBlur((spread.astype(np.float32) - 128) / 2, (0, 0),
                             2).reshape(h, w, ch)
    shift[~hole] = 0
    return shift


def _patch_fill(src, hole, progress=None):
    """Fill the hole of a picture (h, w, c) uint8 with matching pieces of
    the rest of it. None when there is too little picture left to use."""
    rng = np.random.default_rng(7)
    hf, wf, ch = src.shape
    full = src.astype(np.float32)
    count = int(hole.sum())
    scale = min(1.0, math.sqrt(WORK_PIXELS / count))
    if scale < 1:                      # search on a smaller copy
        size = (max(16, round(wf * scale)), max(16, round(hf * scale)))
        known = (~hole).astype(np.float32)
        share = cv2.resize(known, size, interpolation=cv2.INTER_AREA)
        work = cv2.resize(full * known[..., None], size,
                          interpolation=cv2.INTER_AREA).reshape(
            size[1], size[0], ch) / np.maximum(share, 1e-3)[..., None]
        whole = share < 0.5
        if not whole.any():
            whole = share < 0.999
    else:
        work, whole = full, hole
    levels = [(work, whole)]
    while (min(levels[-1][1].shape) >= 64 and levels[-1][1].sum() > 600
           and len(levels) < 6):
        levels.append(_halve(*levels[-1]))
    img, hl = levels[-1]
    first = cv2.inpaint(np.clip(img, 0, 255).astype(np.uint8),
                        hl.astype(np.uint8) * 255, 3, cv2.INPAINT_TELEA)
    img = img.copy()
    img[hl] = first.reshape(img.shape)[hl]
    nnf = None
    for depth in range(len(levels) - 1, -1, -1):
        base, hl = levels[depth]
        if nnf is not None:            # carry the matches up one size
            yy, xx = np.indices(hl.shape)
            nnf = 2 * nnf[np.minimum(yy // 2, nnf.shape[0] - 1),
                          np.minimum(xx // 2, nnf.shape[1] - 1)]
            none = nnf[..., 0] < 0
            nnf[..., 0] = np.minimum(nnf[..., 0] + yy % 2, hl.shape[0] - 1)
            nnf[..., 1] = np.minimum(nnf[..., 1] + xx % 2, hl.shape[1] - 1)
            nnf[none] = -1
            img = base
        rounds = 8 if depth == len(levels) - 1 else 4 if depth else 3
        done = _patch_level(img, hl, nnf, rng, rounds)
        if done is None:
            return None
        img, nnf, near = done
        if progress:
            progress(90 * (len(levels) - depth) / len(levels))
    # Build the answer at full size from the picture itself: each pixel is
    # copied from where its match (and those of its neighbours) points, so
    # the fill has the real grain and texture; it only blends at the seams
    # between pieces that come from different places.
    hw, ww = hl.shape
    fy, fx = hf / hw, wf / ww
    yy, xx = np.indices(hl.shape)
    offy = (nnf[..., 0] - yy) * fy
    offx = (nnf[..., 1] - xx) * fx
    hy, hx = np.nonzero(hole)
    acc = np.zeros((len(hy), ch), np.float32)
    cnt = np.zeros(len(hy), np.float32)
    step = max(1, int(round(max(fy, fx) / 2)))
    for a in range(-2, 3):
        for b in range(-2, 3):
            qy = np.clip(hy - a * step, 0, hf - 1)
            qx = np.clip(hx - b * step, 0, wf - 1)
            wy = np.minimum((qy / fy).astype(np.intp), hw - 1)
            wx = np.minimum((qx / fx).astype(np.intp), ww - 1)
            py = hy + np.rint(offy[wy, wx]).astype(np.intp)
            px = hx + np.rint(offx[wy, wx]).astype(np.intp)
            ok = near[wy, wx] & (py >= 0) & (py < hf) & (px >= 0) & (px < wf)
            sel = np.nonzero(ok)[0]
            sel = sel[~hole[py[sel], px[sel]]]
            acc[sel] += full[py[sel], px[sel]]
            cnt[sel] += 1
    rough = cv2.resize(img, (wf, hf), interpolation=cv2.INTER_CUBIC).reshape(
        hf, wf, ch)[hy, hx]
    got = cnt > 0
    rough[got] = acc[got] / cnt[got][:, None]
    shift = _tone_shift(img, hl)
    if shift is not None:
        rough += cv2.resize(shift, (wf, hf), interpolation=cv2.INTER_LINEAR
                            ).reshape(hf, wf, ch)[hy, hx]
    out = src.copy()
    out[hy, hx] = np.clip(rough + 0.5, 0, 255).astype(np.uint8)
    return out


def _smooth_fill(src, mask, diameter):
    """The simple fill: grow the surroundings inwards and add their grain.
    Used when there is too little picture around to copy from."""
    m = np.asarray(mask)
    reach = float(max(3, min(12, diameter / 6)))
    # Where the brush touched something else (a letter, a twig), that would
    # smear in too: leave out the bits of the rim that are unlike the rest.
    rim = (np.asarray(mask.filter(ImageFilter.MaxFilter(
        2 * max(4, min(15, diameter // 4)) + 1))) > 0) & (m == 0)
    source = m
    if rim.sum() > 200:
        planes = (src if src.ndim == 3 else src[..., None]).astype(np.float32)
        ring = planes[rim]
        middle = np.median(ring, axis=0)
        spread = np.median(np.abs(ring - middle), axis=0) * 1.4826
        odd = (np.abs(planes - middle) > np.maximum(30, 3.5 * spread)).any(
            axis=2) & rim
        if odd.sum() < 0.3 * rim.sum():    # else there is no "rest of it"
            odd = (np.asarray(Image.fromarray(odd.view(np.uint8) * 255, "L")
                              .filter(ImageFilter.MaxFilter(5))) > 0) & rim
            source = np.where(odd, 255, m).astype(np.uint8)
    out = cv2.inpaint(src, source, reach, cv2.INPAINT_TELEA)
    out[m == 0] = src[m == 0]              # change the painted pixels only
    ring = (np.asarray(mask.filter(ImageFilter.MaxFilter(
        2 * min(12, max(2, diameter // 3)) + 1))) > 0) & (m == 0)
    if ring.sum() > 50:
        gray = src.mean(axis=2) if src.ndim == 3 else src.astype(np.float32)
        fine = gray - cv2.GaussianBlur(gray.astype(np.float32), (0, 0), 1.5)
        sigma = min(8.0, float(np.median(np.abs(fine[ring]))))
        if sigma > 0.3:
            noise = np.random.default_rng().normal(0, sigma, m.shape)
            noise = cv2.GaussianBlur(noise.astype(np.float32), (0, 0), 0.6)
            noise *= sigma / max(1e-6, float(noise.std()))
            inside = m > 0
            f = out.astype(np.float32)
            if f.ndim == 3:
                f[inside] += noise[inside][:, None]
            else:
                f[inside] += noise[inside]
            out = np.clip(f + 0.5, 0, 255).astype(np.uint8)
    return out


def remove_object(img, stroke, diameter, progress=None, simple=False):
    """Remove what was painted over and fill the gap convincingly.

    `stroke` is the brush path, a list of (x, y) in image pixels; `diameter`
    the brush width in pixels. Returns ((x0, y0, x1, y1), patch): paste the
    patch at the box (only the painted pixels differ from the picture).
    None if the stroke missed the picture.

    The gap is rebuilt from matching pieces of the picture around it
    (_patch_fill), so texture, grain and edges carry on through it.
    `simple` uses the plain smooth fill instead."""
    if cv2 is None:
        raise RepairError(
            "Removing objects needs the OpenCV package.\n\n"
            "Run setup.bat, or: pip install opencv-python-headless")
    if img.mode not in ("RGB", "L"):
        raise RepairError("This page cannot be repaired.")
    diameter = max(2, int(round(diameter)))
    r = diameter / 2
    xs, ys = [p[0] for p in stroke], [p[1] for p in stroke]
    span = max(max(xs) - min(xs), max(ys) - min(ys)) + diameter
    # room around it to find matching pieces in
    margin = int(max(96, min(700, span)) + diameter)
    box = (max(0, int(min(xs) - r - margin)), max(0, int(min(ys) - r - margin)),
           min(img.width, int(max(xs) + r + margin) + 1),
           min(img.height, int(max(ys) + r + margin) + 1))
    if box[2] - box[0] < 3 or box[3] - box[1] < 3:
        return None
    mask = Image.new("L", (box[2] - box[0], box[3] - box[1]), 0)
    d = ImageDraw.Draw(mask)
    pts = [(x - box[0], y - box[1]) for x, y in stroke]
    if len(pts) > 1:
        d.line(pts, fill=255, width=diameter, joint="curve")
    for x, y in pts:
        d.ellipse((x - r, y - r, x + r, y + r), fill=255)
    if not np.asarray(mask).any():
        return None
    src = np.asarray(img.crop(box))
    out = None
    if not simple:
        planes = src if src.ndim == 3 else src[..., None]
        out = _patch_fill(planes, np.asarray(mask) > 0, progress)
        if out is not None:
            out = out.reshape(src.shape)
    if out is None:
        out = _smooth_fill(src, mask, diameter)
    if progress:
        progress(100)
    return box, Image.fromarray(out, img.mode)


# ------------------------------------------------------------- red eye ----

def red_eye(img, x, y, radius):
    """Take the red out of a pupil near (x, y): (box, patch) or None when
    there is nothing red there. `radius` is how far around to look."""
    if img.mode != "RGB":
        return None
    r = max(4, int(round(radius)))
    box = (max(0, int(x) - r), max(0, int(y) - r),
           min(img.width, int(x) + r + 1), min(img.height, int(y) + r + 1))
    if box[2] - box[0] < 3 or box[3] - box[1] < 3:
        return None
    a = np.asarray(img.crop(box), np.float32)
    red, rest = a[..., 0], (a[..., 1] + a[..., 2]) / 2
    yy, xx = np.indices(red.shape)
    inside = (xx - (x - box[0])) ** 2 + (yy - (y - box[1])) ** 2 <= r * r
    hot = (red > 70) & (red > 1.6 * rest + 10) & inside
    if cv2 is not None and hot.any():      # the red patch nearest the click
        n, labels, stats, centres = cv2.connectedComponentsWithStats(
            hot.view(np.uint8), connectivity=8)
        big = [i for i in range(1, n) if stats[i, cv2.CC_STAT_AREA] >= 4]
        if big:
            best = min(big, key=lambda i: (
                (centres[i][0] - (x - box[0])) ** 2
                + (centres[i][1] - (y - box[1])) ** 2) ** 0.5
                - stats[i, cv2.CC_STAT_AREA] ** 0.5)
            hot = labels == best
    if hot.sum() < 4:
        return None
    soft = np.asarray(Image.fromarray(hot.view(np.uint8) * 255, "L").filter(
        ImageFilter.MaxFilter(3)).filter(ImageFilter.GaussianBlur(1)),
        np.float32)[..., None] / 255
    dark = np.repeat((rest * 0.9)[..., None], 3, axis=2)   # a dark pupil
    out = a * (1 - soft) + dark * soft
    return box, Image.fromarray(np.clip(out + 0.5, 0, 255).astype(np.uint8),
                                "RGB")


# ------------------------------------------- print dots, noise, documents ----

SCREEN_SPIKE = 60     # how far a print screen stands out in the spectrum


def screen_period(img):
    """The spacing in pixels of a print screen (the dot pattern of
    magazines and boxes) in a picture, or None if there is none."""
    g = img.convert("L")
    n = min(512, g.width, g.height) // 2 * 2
    if n < 64:
        return None
    x0, y0 = (g.width - n) // 2, (g.height - n) // 2
    a = np.asarray(g.crop((x0, y0, x0 + n, y0 + n)), np.float32)
    a = (a - a.mean()) * np.outer(np.hanning(n), np.hanning(n))
    power = np.abs(np.fft.fftshift(np.fft.fft2(a)))
    fy, fx = np.indices(power.shape) - n // 2
    ring = np.hypot(fx, fy).astype(np.intp)          # distance from centre
    band = (ring > n / 16) & (ring < n / 1.9)
    # A print screen is a few sharp spikes; ordinary detail is spread
    # evenly round its ring. Compare each point with its ring's median.
    order = np.argsort(ring.ravel(), kind="stable")
    counts = np.bincount(ring.ravel())
    typical = np.zeros(len(counts), np.float32)
    start = 0
    values = power.ravel()[order]
    for i, c in enumerate(counts):
        if c:
            typical[i] = np.median(values[start:start + c])
        start += c
    spike = np.where(band, power / (typical[ring] + 1e-6), 0)
    peak = int(np.argmax(spike))
    if spike.flat[peak] < SCREEN_SPIKE:
        return None
    return float(n / max(1, ring.flat[peak]))


def descreen(img, period=None, progress=None):
    """Smooth away a print screen: (image, period) or (None, None) when the
    picture has no such pattern. Blurs just enough to merge the dots, then
    sharpens what is larger than them."""
    if img.mode not in ("RGB", "L"):
        img = img.convert("L" if img.mode == "1" else "RGB")
    period = period or screen_period(img)
    if not period:
        return None, None
    if progress:
        progress(10)
    out = img.filter(ImageFilter.GaussianBlur(0.55 * period))
    if progress:
        progress(60)
    out = out.filter(ImageFilter.UnsharpMask(radius=1.5 * period, percent=90,
                                             threshold=2))
    if progress:
        progress(100)
    return out, period


def denoise(img, strength=50, progress=None):
    """Take out grain and sensor noise but keep edges."""
    if img.mode not in ("RGB", "L"):
        img = img.convert("L" if img.mode == "1" else "RGB")
    strength = max(0, min(100, strength))
    if cv2 is None:                        # a plain smoothing instead
        soft = img.filter(ImageFilter.MedianFilter(3))
        return Image.blend(img, soft, min(1.0, 0.3 + strength / 100))
    h = 2 + strength / 100 * 12
    out = img.copy()
    band, pad = 768, 16
    for top in range(0, img.height, band):
        y0, y1 = max(0, top - pad), min(img.height, top + band + pad)
        src = np.asarray(img.crop((0, y0, img.width, y1)))
        if src.ndim == 3:
            clean = cv2.fastNlMeansDenoisingColored(src, None, h, h, 5, 11)
        else:
            clean = cv2.fastNlMeansDenoising(src, None, h, 5, 11)
        out.paste(Image.fromarray(clean[top - y0:top - y0 + band], img.mode),
                  (0, top))
        if progress:
            progress(100 * min(img.height, top + band) / img.height)
    return out


def _paper(img, dpi):
    """The colour of the bare paper at every pixel of a document: the
    brightest thing around, smoothed (text and lines are darker and small)."""
    f = max(1, int(round(dpi / 40)))
    small = img.resize((max(8, img.width // f), max(8, img.height // f)),
                       Image.BOX)
    small = small.filter(ImageFilter.MaxFilter(7)).filter(
        ImageFilter.GaussianBlur(5))
    return small.resize(img.size, Image.BILINEAR)


def clean_document(img, strength=50, dpi=300, progress=None):
    """Make the paper of a document white and even: takes out a gray or
    yellow background, shadows near the edges and print showing through
    from the other side. `strength` 0..100: how light something must be to
    count as paper."""
    if img.mode not in ("RGB", "L"):
        img = img.convert("L" if img.mode == "1" else "RGB")
    strength = max(0, min(100, strength))
    high = 1 - 0.003 * strength            # this share of paper white = white
    low = 0.0008 * strength
    out = img.copy()
    paper = _paper(img, dpi)
    band = 1024
    for top in range(0, img.height, band):
        box = (0, top, img.width, min(img.height, top + band))
        a = np.asarray(img.crop(box), np.float32)
        p = np.maximum(np.asarray(paper.crop(box), np.float32), 16)
        v = (a / p - low) / (high - low)
        out.paste(Image.fromarray(np.clip(v * 255 + 0.5, 0, 255).astype(
            np.uint8), img.mode), (0, top))
        if progress:
            progress(100 * box[3] / img.height)
    return out


def is_blank(img, dpi=300):
    """True for a page with nothing on it (a blank back side)."""
    g = img.convert("L")
    g.thumbnail((1000, 1000))
    f = max(g.size) / max(img.size)
    mx, my = int(g.width * 0.04), int(g.height * 0.04)   # edges cast shadows
    g = g.crop((mx, my, g.width - mx, g.height - my))
    a = np.asarray(g, np.float32) / np.maximum(
        np.asarray(_paper(g, max(40, dpi * f)), np.float32), 16)
    return float((a < 0.72).mean()) < 0.0012


def remove_punch_holes(img, dpi=300):
    """Paint over punch holes near the page edges: (image, how many).

    Looks for round dark spots 4 to 8.5 mm across within 30 mm of an edge
    (holes show the dark under the lid). Needs OpenCV."""
    if cv2 is None:
        raise RepairError(
            "Removing punch holes needs the OpenCV package.\n\n"
            "Run setup.bat, or: pip install opencv-python-headless")
    if img.mode not in ("RGB", "L"):
        img = img.convert("L" if img.mode == "1" else "RGB")
    gray = np.asarray(img.convert("L"))
    level = float(np.median(gray))
    if level < 150:                        # a photo, not a sheet of paper
        return img, 0
    dark = (gray < level - 45).astype(np.uint8)
    dark = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n, labels, stats, centres = cv2.connectedComponentsWithStats(dark, 8)
    lo, hi = 4.0 / 25.4 * dpi, 8.5 / 25.4 * dpi
    edge = 30 / 25.4 * dpi
    out = img.copy()
    draw = ImageDraw.Draw(out)
    count = 0
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if not (lo <= w <= hi and lo <= h <= hi and 0.75 <= w / h <= 1.33):
            continue
        if area < 0.72 * math.pi / 4 * w * h:
            continue                       # not a filled round spot
        cx, cy = centres[i]
        if min(cx, cy, img.width - cx, img.height - cy) > edge:
            continue
        grow = 0.18 * max(w, h) + 2
        ring = (max(0, int(x - 2 * grow)), max(0, int(y - 2 * grow)),
                min(img.width, int(x + w + 2 * grow)),
                min(img.height, int(y + h + 2 * grow)))
        around = np.asarray(img.crop(ring)).reshape(
            -1, len(img.getbands())).astype(np.float32)
        light = around[around.mean(axis=1) > level - 25]
        if len(light) < 20:
            continue
        fill = tuple(int(v) for v in np.median(light, axis=0))
        draw.ellipse((x - grow, y - grow, x + w + grow, y + h + grow),
                     fill=fill if len(fill) > 1 else fill[0])
        count += 1
    return out, count


def to_image_point(x, y, size, angle):
    """Where a point of the page as shown (turned by the Angle adjustment)
    lies in the stored image. `size` is the image size."""
    if not angle:
        return x, y
    cx, cy = size[0] / 2, size[1] / 2
    a = math.radians(angle)
    dx, dy = x - cx, y - cy
    return (cx + math.cos(a) * dx - math.sin(a) * dy,
            cy + math.sin(a) * dx + math.cos(a) * dy)
