"""Join overlapping scans of something bigger than the glass into one picture.

    picture = stitch([part1, part2, ...])        # PIL images, same dpi

The parts may be scanned in any order and the original may have been turned
(any way up, and a few degrees crooked) between scans, but every part has to
overlap the rest by a strip of a few centimetres with something in it to
recognise: plain sky or blank paper cannot be matched.

How it works, per part:
1. coarse: small copies, every quarter turn and every degree from -5 to +5;
   phase correlation proposes where the part sits, and the candidates are
   scored by how well the fine detail in the overlap agrees;
2. refine: the same score at a larger size over angles around the winner,
   then the position once more at full size;
3. blend: each pixel is a mix weighted by how far it is from its own scan's
   edge, so the join runs down the middle of the overlap and the edges of a
   scan (where a big original lifts off the glass and blurs) count least.
"""
import math

import numpy as np
from PIL import Image, ImageFilter

COARSE = 384          # longest side of a part in the coarse search, px
MID = 1400            # and in the refining step
MIN_SCORE = 0.15      # detail agreement (0..1) below which a match is refused
MIN_OVERLAP = 0.04    # of the part's area
SHARPNESS = 3         # higher = narrower blend across the join


class StitchError(RuntimeError):
    pass


def _pow2(n):
    return 1 << max(4, math.ceil(math.log2(max(2, n))))


def _shrink(img, f):
    if f >= 1:
        return img
    return img.resize((max(8, round(img.width * f)),
                       max(8, round(img.height * f))), Image.BOX)


def _detail(gray):
    """Fine detail of an L image as a float array (the picture minus a
    blurred copy): what is left lines up sharply, or not at all."""
    return (np.asarray(gray, np.float32) -
            np.asarray(gray.filter(ImageFilter.GaussianBlur(3)), np.float32))


def _turn(detail, angle):
    """`detail` turned by `angle` degrees with room for its corners, and the
    mask of where it has data."""
    img = Image.fromarray(detail, "F").rotate(angle, Image.BILINEAR,
                                              expand=True)
    mask = Image.new("L", (detail.shape[1], detail.shape[0]), 255).rotate(
        angle, Image.BILINEAR, expand=True)
    m = np.asarray(mask.filter(ImageFilter.MinFilter(3))) > 250
    return np.asarray(img) * m, m


def _surface(fa, b, shape):
    """Phase correlation of a picture (given as its transform `fa`) with `b`:
    a peak at (dy, dx) says b's corner lies there in the picture."""
    r = fa * np.conj(np.fft.rfft2(b, shape))
    r /= np.abs(r) + 1e-6
    return np.fft.irfft2(r, shape)


def _peaks(r, a_shape, b_shape, count):
    """The strongest `count` shifts (dx, dy) on a correlation surface."""
    H, W = r.shape
    flat = r.ravel()
    n = min(flat.size - 1, count * 12)
    idx = np.argpartition(flat, -n)[-n:]
    out = []
    for i in idx[np.argsort(flat[idx])[::-1]]:
        dy, dx = divmod(int(i), W)
        if dy >= a_shape[0]:
            dy -= H
        if dx >= a_shape[1]:
            dx -= W
        if dy <= -b_shape[0] or dx <= -b_shape[1]:
            continue                       # the padding, not a real shift
        if any(abs(dy - y) < 4 and abs(dx - x) < 4 for x, y in out):
            continue
        out.append((dx, dy))
        if len(out) == count:
            break
    return out


def _overlap(a_shape, b_shape, dx, dy):
    x0, y0 = max(0, dx), max(0, dy)
    x1, y1 = min(a_shape[1], dx + b_shape[1]), min(a_shape[0], dy + b_shape[0])
    return (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None


def _score(a, ma, b, mb, dx, dy):
    """How well the detail of `b`, placed at (dx, dy), agrees with `a` where
    both have data: (agreement -1..1, pixels compared)."""
    box = _overlap(a.shape, b.shape, dx, dy)
    if not box:
        return -1.0, 0
    x0, y0, x1, y1 = box
    m = ma[y0:y1, x0:x1] & mb[y0 - dy:y1 - dy, x0 - dx:x1 - dx]
    n = int(m.sum())
    if n < 64:
        return -1.0, n
    p = a[y0:y1, x0:x1][m]
    q = b[y0 - dy:y1 - dy, x0 - dx:x1 - dx][m]
    den = math.sqrt(float(np.dot(p, p)) * float(np.dot(q, q)))
    return (float(np.dot(p, q)) / den if den else -1.0), n


def _nudge(a, ma, b, mb, dx, dy, reach):
    """The best position within `reach` pixels of (dx, dy):
    (agreement, dx, dy)."""
    box = _overlap(a.shape, b.shape, dx, dy)
    if not box:
        return -1.0, dx, dy
    x0, y0, x1, y1 = box
    pa = a[y0:y1, x0:x1] * ma[y0:y1, x0:x1]
    pb = (b[y0 - dy:y1 - dy, x0 - dx:x1 - dx] *
          mb[y0 - dy:y1 - dy, x0 - dx:x1 - dx])
    shape = (_pow2(pa.shape[0] + 2 * reach), _pow2(pa.shape[1] + 2 * reach))
    r = _surface(np.fft.rfft2(pa, shape), pb, shape)
    win = np.roll(r, (reach, reach), (0, 1))[:2 * reach + 1, :2 * reach + 1]
    best = (-2.0, dx, dy)
    # the few strongest shifts in reach, judged by the real agreement
    for i in np.argsort(win.ravel())[-4:]:
        sy, sx = divmod(int(i), win.shape[1])
        cand = (dx + sx - reach, dy + sy - reach)
        s = _score(a, ma, b, mb, *cand)[0]
        if s > best[0]:
            best = (s,) + cand
    return best


def _gray(img):
    return img if img.mode == "L" else img.convert("L")


def _mask_of(weight, f):
    """Where the picture so far has data, at scale f, kept clear of the
    ragged edge."""
    m = _shrink(weight, f).point(lambda v: 255 if v else 0)
    return np.asarray(m.filter(ImageFilter.MinFilter(9))) > 0


def _edge_mask(shape):
    m = np.zeros(shape, bool)
    m[2:-2, 2:-2] = True
    return m


def _coarse(base, weight, part):
    """Roughly where `part` sits on `base`:
    (agreement, angle, centre x, centre y) in full-size pixels of base."""
    f = min(1.0, COARSE / max(part.size))
    a = _detail(_shrink(_gray(base), f))
    ma = _mask_of(weight, f)
    a = a * ma
    b0 = _detail(_shrink(_gray(part), f))
    reach = int(math.hypot(*b0.shape)) + 8
    shape = (_pow2(a.shape[0] + reach), _pow2(a.shape[1] + reach))
    fa = np.fft.rfft2(a, shape)
    need = MIN_OVERLAP * b0.size
    best = (-2.0, 0.0, 0.0, 0.0)
    for quarter in (0, 90, 180, 270):
        for fine in range(-5, 6):
            b, mb = _turn(b0, quarter + fine)
            r = _surface(fa, b, shape)
            for dx, dy in _peaks(r, a.shape, b.shape, 3):
                s, n = _score(a, ma, b, mb, dx, dy)
                if n >= need and s > best[0]:
                    best = (s, float(quarter + fine),
                            (dx + b.shape[1] / 2) / f,
                            (dy + b.shape[0] / 2) / f)
    return best


def _refine(base, weight, part, angle, cx, cy):
    """Sharpen a coarse answer: (agreement, angle, corner x, corner y), the
    corner being where the turned part's top left goes on base."""
    f = min(1.0, MID / max(part.size))
    a = _detail(_shrink(_gray(base), f))
    ma = _mask_of(weight, f)
    b0 = _detail(_shrink(_gray(part), f))
    reach = math.ceil(4 * f * max(part.size) / COARSE) + 4
    best = (-2.0, angle, 0, 0)
    for step in (0.25, 0.05):
        centre = best[1]
        for i in range(-3, 4):
            ang = centre + i * step
            b, mb = _turn(b0, ang)
            s, dx, dy = _nudge(a, ma, b, mb, round(cx * f - b.shape[1] / 2),
                               round(cy * f - b.shape[0] / 2), reach)
            if s > best[0]:
                best = (s, ang, dx, dy)
                keep = (dx + b.shape[1] / 2) / f, (dy + b.shape[0] / 2) / f
        cx, cy = keep
        reach = 4
    score, angle = best[0], best[1]

    # position once more at full size, on a window in the overlap
    turned = _gray(part).rotate(angle, Image.BICUBIC, expand=True)
    tmask = Image.new("L", part.size, 255).rotate(angle, Image.BILINEAR,
                                                  expand=True)
    x, y = round(cx - turned.width / 2), round(cy - turned.height / 2)
    box = _overlap((base.height, base.width), (turned.height, turned.width),
                   x, y)
    if f < 1 and box:
        mx, my = (box[0] + box[2]) // 2, (box[1] + box[3]) // 2
        half = 768
        win = (max(box[0], mx - half), max(box[1], my - half),
               min(box[2], mx + half), min(box[3], my + half))
        a = _detail(_gray(base).crop(win))
        ma = np.asarray(weight.crop(win).point(lambda v: 255 if v else 0)
                        .filter(ImageFilter.MinFilter(9))) > 0
        shifted = (win[0] - x, win[1] - y, win[2] - x, win[3] - y)
        b = _detail(turned.crop(shifted))
        mb = np.asarray(tmask.crop(shifted)) > 250
        s, dx, dy = _nudge(a, ma, b, mb, 0, 0, math.ceil(2 / f) + 3)
        if s > -1:
            x, y, score = x + dx, y + dy, s
    return score, angle, x, y


def _weight(size):
    """L image: 1 at the edge of a scan rising to 255 in its middle."""
    w, h = size
    k = 256 / max(w, h)
    sw, sh = max(2, round(w * k)), max(2, round(h * k))
    xs = np.minimum(np.arange(sw) + 0.5, sw - np.arange(sw) - 0.5) / sw * w
    ys = np.minimum(np.arange(sh) + 0.5, sh - np.arange(sh) - 0.5) / sh * h
    d = np.minimum.outer(ys, xs) / (min(w, h) / 2)
    small = Image.fromarray((1 + 254 * np.clip(d, 0, 1)).astype(np.uint8), "L")
    return small.resize(size, Image.BILINEAR).point(lambda v: max(1, v))


def _blend(base, weight, part, angle, x, y):
    """Lay `part` onto `base`; returns the new (base, weight)."""
    fill = 255 if base.mode == "L" else (255, 255, 255)
    turned = part.rotate(angle, Image.BICUBIC, expand=True)
    tw = _weight(part.size).rotate(angle, Image.BILINEAR, expand=True)
    x0, y0 = min(0, x), min(0, y)
    x1, y1 = max(base.width, x + turned.width), max(base.height,
                                                    y + turned.height)
    if (x0, y0, x1, y1) != (0, 0, base.width, base.height):
        grown = Image.new(base.mode, (x1 - x0, y1 - y0), fill)
        grown.paste(base, (-x0, -y0))
        gw = Image.new("L", grown.size, 0)
        gw.paste(weight, (-x0, -y0))
        base, weight = grown, gw
    x, y = x - x0, y - y0
    for top in range(0, turned.height, 256):          # in bands: less memory
        src = (0, top, turned.width, min(turned.height, top + 256))
        dst = (x, y + top, x + turned.width, y + src[3])
        wb = np.asarray(tw.crop(src), np.float32)
        wa = np.asarray(weight.crop(dst), np.float32)
        alpha = wb ** SHARPNESS / (wa ** SHARPNESS + wb ** SHARPNESS + 1e-6)
        if base.mode != "L":
            alpha = alpha[..., None]
        old = np.asarray(base.crop(dst), np.float32)
        new = np.asarray(turned.crop(src), np.float32)
        mixed = old + (new - old) * alpha
        base.paste(Image.fromarray(np.clip(mixed + 0.5, 0, 255)
                                   .astype(np.uint8), base.mode), dst)
        weight.paste(Image.fromarray(np.maximum(wa, wb).astype(np.uint8),
                                     "L"), dst)
    return base, weight


def stitch(parts, progress=None, report=None):
    """Join PIL images that overlap into one. `progress(percent)` and
    `report(text)` are optional callbacks. Raises StitchError when a part
    cannot be placed."""
    if len(parts) < 2:
        raise StitchError("Stitching needs at least two scans.")
    mode = "RGB" if any(p.mode == "RGB" for p in parts) else "L"
    parts = [p if p.mode == mode else p.convert(mode) for p in parts]
    base = parts[0].copy()
    weight = _weight(base.size)
    waiting = dict(enumerate(parts[1:], start=2))     # scan number -> image
    steps, done = len(waiting), 0
    while waiting:
        found = {}
        for n, part in waiting.items():
            found[n] = _coarse(base, weight, part)
            if progress:
                progress(100 * (done + 0.6 * len(found) / len(waiting))
                         / steps)
        n = max(found, key=lambda k: found[k][0])
        score, angle, cx, cy = found[n]
        if score < MIN_SCORE:
            names = ", ".join(str(k) for k in sorted(waiting))
            raise StitchError(
                f"Could not find where scan {names} joins the rest.\n\n"
                "Each scan has to overlap its neighbour by a strip of a few "
                "centimetres, with some detail in the strip (not plain "
                "background), and all scans need the same resolution.")
        part = waiting.pop(n)
        score, angle, x, y = _refine(base, weight, part, angle, cx, cy)
        if report:
            report(f"scan {n}: turned {angle:.2f} degrees, "
                   f"agreement {score:.2f}")
        base, weight = _blend(base, weight, part, angle, x, y)
        done += 1
        if progress:
            progress(100 * done / steps)
    return base
