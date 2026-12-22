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


def colour(img, restore=False, warmth=0, tint=0):
    """Colour corrections for an RGB image; anything else comes back as is.

    restore: undo a colour cast (see _cast_curves).
    warmth:  -100 (bluer) .. 100 (more yellow-red).
    tint:    -100 (greener) .. 100 (more magenta)."""
    if img.mode != "RGB" or not (restore or warmth or tint):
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

def remove_object(img, stroke, diameter):
    """Fill what was painted over from its surroundings.

    `stroke` is the brush path, a list of (x, y) in image pixels; `diameter`
    the brush width in pixels. Returns ((x0, y0, x1, y1), patch): paste the
    patch at the box (only the painted pixels differ from the picture).
    None if the stroke missed the picture."""
    if cv2 is None:
        raise RepairError(
            "Removing objects needs the OpenCV package.\n\n"
            "Run setup.bat, or: pip install opencv-python-headless")
    if img.mode not in ("RGB", "L"):
        raise RepairError("This page cannot be repaired.")
    diameter = max(2, int(round(diameter)))
    r = diameter / 2
    margin = max(24, int(diameter * 1.5))
    xs, ys = [p[0] for p in stroke], [p[1] for p in stroke]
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
    m = np.asarray(mask)
    if not m.any():
        return None
    src = np.asarray(img.crop(box))
    reach = float(max(3, min(12, diameter / 6)))
    # The fill grows inwards from the rim of the painted area. Where the
    # brush touched something else (a letter, a twig), that would smear in
    # too: leave out the bits of the rim that are unlike the rest of it.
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

    # The fill is smooth; a scan is not. Give it the grain of the ring
    # around it so it does not stand out as a plastic patch.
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
    return box, Image.fromarray(out, img.mode)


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
