"""Draws the app icon: assets/canoscan.ico (window and taskbar) and
assets/canoscan.png. Run again after changing the drawing:

    python assets/make_icon.py
"""
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

HERE = Path(__file__).resolve().parent
S = 1024                                  # drawn large, shrunk for smoothness


def gradient(size, top, bottom):
    """Top-left to bottom-right blend of two colours."""
    ramp = Image.linear_gradient("L").resize((size * 2, size * 2)).rotate(
        -35, resample=Image.BICUBIC).crop((size // 2, size // 2,
                                           size // 2 + size, size // 2 + size))
    return Image.composite(Image.new("RGB", (size, size), bottom),
                           Image.new("RGB", (size, size), top), ramp)


def draw():
    icon = Image.new("RGBA", (S, S), (0, 0, 0, 0))

    # rounded tile
    tile = Image.new("L", (S, S), 0)
    ImageDraw.Draw(tile).rounded_rectangle((36, 36, S - 36, S - 36), 220,
                                           fill=255)
    icon.paste(gradient(S, (56, 132, 255), (22, 40, 120)), (0, 0), tile)

    # the page on the glass, with a soft shadow
    page = (286, 170, 738, 854)
    shadow = Image.new("L", (S, S), 0)
    ImageDraw.Draw(shadow).rounded_rectangle(
        (page[0] + 10, page[1] + 26, page[2] + 10, page[3] + 26), 44, fill=150)
    shadow = shadow.filter(ImageFilter.GaussianBlur(26))
    icon.paste((8, 16, 60), (0, 0), ImageChops.multiply(shadow, tile))
    d = ImageDraw.Draw(icon)
    d.rounded_rectangle(page, 44, fill=(250, 252, 255))

    beam_y = 540
    # scanned part of the page: a small picture and text in colour
    d.rounded_rectangle((336, 226, 688, 420), 22, fill=(96, 165, 250))
    d.ellipse((580, 252, 648, 320), fill=(253, 224, 110))
    d.polygon([(336, 420), (450, 296), (560, 420)], fill=(30, 64, 150))
    d.polygon([(470, 420), (584, 336), (688, 420)], fill=(37, 99, 215))
    d.rounded_rectangle((336, 456, 688, 484), 14, fill=(71, 96, 150))
    # part still to come: faint lines
    for i, right in enumerate((688, 640, 688, 560)):
        y = 600 + i * 58
        d.rounded_rectangle((336, y, right, y + 28), 14, fill=(206, 216, 234))

    # the lamp: a glowing bar across the tile
    glow = Image.new("L", (S, S), 0)
    ImageDraw.Draw(glow).rounded_rectangle((120, beam_y - 30, S - 120,
                                            beam_y + 30), 30, fill=255)
    wide = glow.filter(ImageFilter.GaussianBlur(46))
    icon.paste((90, 240, 255), (0, 0), ImageChops.multiply(
        wide.point(lambda v: min(255, int(v * 1.25))), tile))
    d = ImageDraw.Draw(icon)
    d.rounded_rectangle((132, beam_y - 20, S - 132, beam_y + 20), 20,
                        fill=(150, 250, 255))
    d.rounded_rectangle((150, beam_y - 8, S - 150, beam_y + 8), 8,
                        fill=(255, 255, 255))
    return icon


if __name__ == "__main__":
    big = draw()
    big.resize((256, 256), Image.LANCZOS).save(HERE / "canoscan.png")
    big.resize((256, 256), Image.LANCZOS).save(
        HERE / "canoscan.ico",
        sizes=[(n, n) for n in (16, 20, 24, 32, 40, 48, 64, 128, 256)])
    print("wrote", HERE / "canoscan.ico")
