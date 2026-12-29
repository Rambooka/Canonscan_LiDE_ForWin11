"""CanoScan LiDE scanning app for Windows (LiDE 20, LiDE 70 and relatives).

Drives the scanner through SANE's `scanimage` that lives in the `sane` folder
next to this file, and saves pages as PNG or PDF. scanner_models.py lists the
supported scanners and the SANE driver ("backend") each one uses.

GUI:   double-click CanoScan.pyw   (or: python canoscan.py)
CLI:   python canoscan.py --out scan.pdf --dpi 300 --mode color
Demo:  python canoscan.py --demo   (simulated scanner, no hardware needed)
"""
import argparse
import ctypes
import io
import json
import math
import msvcrt
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from PIL import (Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter,
                 ImageOps)

import escl
import scanner_models
import winusb_setup
from app_paths import (APP_DIR, ASSETS, HOME_DIR, LOG_DIR,  # noqa: F401
                       MODEL_DIR, SANE_ROOT)

SCANIMAGE = SANE_ROOT / "bin" / "scanimage.exe"
DEBUG = bool(os.environ.get("CANOSCAN_DEBUG"))   # or pass --debug

CAPS_FILE = HOME_DIR / "caps.json"   # what each driver reported
TIMES_FILE = HOME_DIR / "timings.json"   # how long scans took
KILL = SANE_ROOT / "bin" / "kill.exe"          # Cygwin kill: sends SIGINT

BED_W, BED_H = 215.0, 297.0          # LiDE 20 glass, mm; the default size
MIN_MM = 5.0                         # smallest selectable area
MODES = {"Color": "Color", "Gray": "Gray", "Black & white": "Lineart"}
# Resolutions offered. Some scanners go to 2400 or 4800 dpi, but a full page
# at 2400 dpi is 1.7 GB in memory, so the app stops at 1200.
DPIS = [75, 100, 150, 200, 300, 600, 1200, 2400, 4800]
NORMAL_DPI = 1200                    # above this only when asked for
HIGH_DPI = {"on": False}             # see allow_high_dpi()
MAX_SCAN_BYTES = 700e6               # a larger picture is refused
PAPER = {                            # name -> (width mm, height mm)
    "Full bed": (BED_W, BED_H),
    "A4": (210, 297),
    "Letter": (215, 279),
    "A5": (148, 210),
    "A6": (105, 148),
    "Photo 10 x 15": (102, 152),
}
NO_WINDOW = 0x08000000               # CREATE_NO_WINDOW
Image.MAX_IMAGE_PIXELS = None        # 1200 dpi full bed is 142 megapixels
BW_THRESHOLD = 128                   # gray level that splits black from white
REATTACH_TRIES, REATTACH_WAIT = 10, 1.5   # scanner re-attaching to USB
LIVE_SIDE = 900                      # longest side of the live picture, px
# Drivers that do the whole scan into a file in sane/tmp first and hand the
# picture to scanimage only afterwards. Their progress and live picture are
# read from that file.
SPOOLING = ("canon_lide70",)
SPOOL_DIR = SANE_ROOT / "tmp"


class ScanError(RuntimeError):
    pass


class ScanCancelled(ScanError):
    """The scan was stopped on request (the Stop button)."""


# ------------------------------------------------------------- models ----

class Scanner:
    """One supported scanner model and what its driver can do."""

    def __init__(self, key, product_id, name, backend, also=""):
        self.key, self.name, self.backend, self.also = key, name, backend, also
        self.hwid = scanner_models.hwid(product_id) if product_id else ""
        self.network = backend == scanner_models.NETWORK[2]   # not on USB
        self.url = ""          # network: its eSCL address
        self.device = ""       # network: what the scanner calls itself
        self.host = ""         # network: the box that shares it
        self.formats = ()      # network: the file types it sends
        self.modes = ()        # network: its eSCL colour modes
        self.problem = ""      # network: why it was not found (connect_network)
        self.tested = key in scanner_models.TESTED
        self.bed = (BED_W, BED_H)            # glass size, mm
        self.all_dpis = [75, 150, 300, 600, 1200]
        self.known = False     # True once bed and dpis are the driver's own
        self.errors = ()       # driver messages that mean "scanner was lost"
        self.options = None    # what the driver offers (parse_options)
        self.glass = None      # the bed of the normal source (use_source)
        self.areas = {}        # {other scan source: (width, height) in mm}

    @property
    def dpis(self):
        """The resolutions on offer: above 1200 dpi only when allowed."""
        return [d for d in self.all_dpis
                if d <= NORMAL_DPI or HIGH_DPI["on"]]

    @dpis.setter
    def dpis(self, values):
        self.all_dpis = list(values)

    def nearest_dpi(self, dpi):
        return min((d for d in self.dpis if d >= dpi), default=self.dpis[-1])


NETWORK = scanner_models.NETWORK[0]   # key of the scanner in the network
# the network scanner first: it is the first entry of the window's list
MODELS = {NETWORK: Scanner(NETWORK, "", scanner_models.NETWORK[1],
                           scanner_models.NETWORK[2])}
MODELS.update((row[0], Scanner(*row)) for row in scanner_models.SCANNERS)
DEFAULT_MODEL = MODELS["lide20"]


def _known(key, bed, dpis, errors):
    m = MODELS[key]
    m.bed, m.dpis, m.errors, m.known = bed, dpis, errors, True


# Checked on the real scanners. A scan that loses the scanner half-way still
# exits with 0 and pads the picture with black; these driver messages
# (debug level 1) are the only sign of it.
_known("lide20", (215.0, 297.0), [75, 100, 150, 200, 300, 600, 1200],
       ("usb_ScanReadImage() failed", "UIO error", "Nothing to read"))
_known("lide70", (216.0, 297.0), [75, 150, 300, 600, 1200],
       ("sanei_usb_write_bulk error", "sanei_usb_read_bulk error",
        "wait_for_data: timed out", "Can't talk on USB"))


def _load_caps():
    """Glass size and resolutions the drivers reported on earlier runs."""
    try:
        saved = json.loads(CAPS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    for key, c in saved.items():
        m = MODELS.get(key)
        try:
            if m and c["dpis"] and (not m.known or "options" in c):
                m.bed = (float(c["bed"][0]), float(c["bed"][1]))
                m.dpis, m.known = [int(d) for d in c["dpis"]], True
            if m and isinstance(c.get("options"), dict):
                m.options = c["options"]
                m.areas = {k: (float(v[0]), float(v[1]))
                           for k, v in c.get("areas", {}).items()}
            if m and m.network:
                m.url, m.device = str(c["url"]), str(c.get("device", ""))
                m.host = str(c.get("host", ""))
                m.formats = tuple(c.get("formats", ()))
                m.modes = tuple(c.get("modes", ()))
        except (KeyError, TypeError, ValueError, IndexError):
            pass


def allow_high_dpi(on):
    """Offer 2400 and 4800 dpi where the driver has them. A whole page at
    2400 dpi is 1.7 GB, so they are for small areas only."""
    HIGH_DPI["on"] = bool(on)


def parse_options(text) -> dict:
    """What a driver offers, read from `scanimage -A`:
    {option: {"kind": "list" | "range" | "bool" | "other", "values": [...],
    "lo": .., "hi": .., "vector": bool, "now": current value or "inactive"}}"""
    found = {}
    if "specific to device" in text:       # skip scanimage's own options
        text = text.split("specific to device", 1)[1]
    for line in text.splitlines():
        m = re.match(r"^\s+--([a-z0-9][a-z0-9-]*)(.*)$", line)
        if not m:
            continue
        spec = m.group(2).rstrip()
        flag = re.search(r"\s\[(inactive|hardware|read-only|advanced)\]$", spec)
        if flag:
            spec = spec[:flag.start()]
        now = re.search(r"\s\[([^\[\]]*)\]$", spec)
        if now:
            spec = spec[:now.start()]
        spec = spec.strip()
        opt = {"kind": "other", "now": now.group(1) if now else None,
               "flag": flag.group(1) if flag else ""}
        rng = re.match(r"^(-?\d+(?:\.\d+)?)\.\.(-?\d+(?:\.\d+)?)", spec)
        if spec.startswith("[=("):
            opt["kind"] = "bool"
        elif rng:
            opt.update(kind="range", lo=float(rng.group(1)),
                       hi=float(rng.group(2)), vector=",..." in spec)
        elif spec and not spec.startswith("<"):
            values = []
            for v in spec.split("|"):
                num = re.match(r"^(-?\d+(?:\.\d+)?)[A-Za-z%]*$", v.strip())
                values.append(num.group(1) if num else v.strip())
            opt.update(kind="list", values=values)
        found[m.group(1)] = opt
    return found


def _ask(model, *args):
    """What scanimage prints for `-A` (all the driver's options), with the
    given options set first. The scanner must be connected."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    _wait_home()               # the scanner is busy until then
    r = subprocess.run([str(SCANIMAGE), "-d", model.backend, *args, "-A"],
                       env=_env(), capture_output=True, text=True,
                       cwd=str(LOG_DIR), creationflags=NO_WINDOW, timeout=180)
    return r.stdout + r.stderr


def _area_of(text):
    """(width, height) in mm of the area a driver offers, or None; rounded
    down to 0.1 mm so the app never asks for more than there is."""
    wide = re.search(r"^\s*-x\s+[\d.]+\.\.([\d.]+)mm", text, re.M)
    high = re.search(r"^\s*-y\s+[\d.]+\.\.([\d.]+)mm", text, re.M)
    if not (wide and high):
        return None
    return tuple(int(float(m.group(1)) * 10) / 10 for m in (wide, high))


def _save_caps(model):
    try:
        saved = json.loads(CAPS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    saved[model.key] = {"bed": list(model.glass or model.bed),
                        "dpis": model.all_dpis, "options": model.options,
                        "areas": {k: list(v) for k, v in model.areas.items()}}
    if model.network:
        saved[model.key].update(url=model.url, device=model.device,
                                host=model.host, formats=list(model.formats),
                                modes=list(model.modes))
    try:
        CAPS_FILE.write_text(json.dumps(saved, indent=1), encoding="utf-8")
    except OSError:
        pass


def sources(model):
    """The places this scanner can scan from, the normal one first; a list
    of one or none for a scanner with only its glass."""
    o = (model.options or {}).get("source", {})
    values = list(o.get("values", ()))
    if o.get("now") in values:
        values.remove(o["now"])
        values.insert(0, o["now"])
    return values


def use_source(model, source="", demo=False) -> bool:
    """Make model.bed the area that `source` covers: the glass, or the
    smaller window of a film unit, which the driver is asked for once.
    False if the driver gave no clear answer; the glass then stays."""
    if model.glass is None:
        model.glass = model.bed
    if not source or source == (sources(model) or [source])[0]:
        model.bed = model.glass
        return True
    if source not in model.areas:
        area = DEMO_FILM if demo else None
        if not demo and driver_installed():
            out = _ask(model, "--source", source)
            area = _area_of(out)
            if not area:
                _log(f"could not read the area of '{source}': "
                     + " | ".join(out.strip().splitlines()[-3:]))
        if not area:
            model.bed = model.glass
            return False
        model.areas[source] = area
        _log(f"{model.name}, {source}: {area[0]} x {area[1]} mm")
        if not demo:
            _save_caps(model)
    model.bed = tuple(model.areas[source])
    return True


_load_caps()


# ------------------------------------------------------------ backend ----

def cygpath(p: Path) -> str:
    """D:\\a\\b -> /cygdrive/d/a/b (SANE splits its config path on ':')."""
    p = p.resolve()
    return "/cygdrive/" + p.drive[0].lower() + p.as_posix()[2:]


def _env():
    env = dict(os.environ)
    env["PATH"] = str(SANE_ROOT / "bin") + os.pathsep + env.get("PATH", "")
    env["SANE_CONFIG_DIR"] = cygpath(SANE_ROOT / "etc" / "sane.d")
    # plustek keeps its calibration cache in $HOME/.sane; keep it in the app
    HOME_DIR.mkdir(parents=True, exist_ok=True)
    env["HOME"] = cygpath(HOME_DIR)
    # the bundled Cygwin sees sane/ as "/": canon_lide70 spools scans in /tmp
    (SANE_ROOT / "tmp").mkdir(exist_ok=True)
    return env


def _log(text):
    """Append a timestamped line to Log/canoscan.log."""
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_DIR / "canoscan.log", "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {text}\n")
    except OSError:
        pass


def driver_installed() -> bool:
    return SCANIMAGE.exists()


def find_scanners():
    """Supported scanners plugged in right now: [(Scanner, has_driver)].

    Asks Windows, not the scanners, so it is instant and also sees a scanner
    that has no WinUSB driver yet (has_driver False)."""
    by_name = {m.name: m for m in MODELS.values()}
    return [(by_name[name], winusb_setup.has_winusb(service))
            for _inst, name, service in winusb_setup.scanners()]


def pick_scanner(key="auto"):
    """The Scanner for a key, or with "auto" the one that is plugged in."""
    if key != "auto":
        return MODELS[key]
    found = find_scanners()
    ready = [m for m, ok in found if ok]
    if ready:
        return ready[0]
    if found:
        raise ScanError(NO_DRIVER.format(name=found[0][0].name))
    if connect_network(MODELS[NETWORK]):       # nothing on USB: the network
        return MODELS[NETWORK]
    raise ScanError(NOT_FOUND)


def connect_network(model, url=None) -> bool:
    """Find the scanner in the network and ask it what it can do: glass
    size, resolutions, file types. With `url` only that address is asked;
    otherwise the address used last, then whatever announces itself in the
    network (the first that answers). The answer is remembered
    (sane/home/caps.json). False if no scanner answered."""
    model.problem = ""         # why the last address tried gave nothing
    if url:
        places = [{"url": escl.normal_url(url)}]
        # AirSane speaks plain HTTP: an address typed with https gets both
        if places[0]["url"].startswith("https://"):
            places.append({"url": "http://" + places[0]["url"][8:]})
    else:
        places = [{"url": model.url, "host": model.host}] if model.url else []
    for found in (places, None):
        if found is None:                      # nobody there: look around
            if url:
                break
            found = escl.discover()
            if any(f["url"] == model.url for f in found) and model.problem:
                # the one just tried: it is announced, but did not answer
                model.problem += (
                    " It is still announced in the network, so the program "
                    "that shares it (AirSane) has probably stopped on that "
                    "box: restart it there.")
            found = [f for f in found if f["url"] != model.url]
        for place in found:
            try:
                caps = escl.capabilities(place["url"], timeout=8)
            except escl.EsclError as e:
                _log(f"network scanner: {e}")
                # a scanner that announces itself but does not answer: say so
                model.problem = str(e) + (
                    f" It is still announced in the network"
                    + (f" by {place['host']}" if place.get("host") else "")
                    + ", so the program that shares it (AirSane) has "
                    "probably stopped there: restart it on that box."
                    if place.get("name") else "")
                continue
            model.problem = ""
            model.url, model.device = place["url"], caps["name"]
            model.host = place.get("host") or place.get("note") or ""
            model.bed = model.glass = caps["bed"]
            model.dpis = [d for d in caps["dpis"] if d <= DPIS[-1]]
            model.formats = tuple(caps["formats"])
            model.modes = tuple(caps["modes"])
            # the one option the app asks about: black & white by the scanner
            model.options = {"mode": {"kind": "list", "now": None, "flag": "",
                                      "values": [k for k, v in
                                                 escl.MODES.items()
                                                 if v in model.modes]}}
            model.areas, model.known = {}, True
            _log(f"{model.name}: {model.device} at {model.url}, glass "
                 f"{model.bed[0]} x {model.bed[1]} mm, {model.dpis} dpi, "
                 f"sends {', '.join(model.formats)}")
            _save_caps(model)
            return True
    return False


def read_caps(model) -> bool:
    """Ask the driver for this scanner's glass size and resolutions, and
    remember them (sane/home/caps.json). The scanner must be connected.
    Returns False, leaving the defaults, if the driver's answer is unclear."""
    if model.network:
        return connect_network(model)
    if not driver_installed():
        return False
    out = _ask(model)
    options = parse_options(out)
    res = re.search(r"--resolution\s+(\S+?)dpi", out)
    bed = _area_of(out)
    if not (res and bed):
        _log(f"could not read what the {model.name} can do: "
             + " | ".join(out.strip().splitlines()[-3:]))
        return False
    spec = res.group(1)
    if ".." in spec:                              # a range: 50..2400
        lo, hi = (float(v) for v in spec.split("..")[:2])
        dpis = [d for d in DPIS if lo <= d <= hi]
    else:                                         # a list: 75|150|300
        dpis = sorted({int(v) for v in re.findall(r"\d+", spec)
                       if int(v) <= DPIS[-1]})
    if not dpis:
        return False
    model.bed = model.glass = bed
    model.dpis, model.known, model.options = dpis, True, options
    _log(f"{model.name}: glass {bed[0]} x {bed[1]} mm, {dpis} dpi, "
         f"options {sorted(options)} (from the driver)")
    _save_caps(model)
    return True


# How long whole-glass colour scans took on the real scanners, in seconds:
# {model: {dpi: (seconds until the picture is complete, seconds before the
# first data arrived)}}, whole glass. The LiDE 20's scan bar then needs up to
# 17 s more to get home, which scan() no longer waits for. Used for the
# time-left display until the scanner's own history (timings.json) has the
# setting.
SEED_TIMES = {
    "lide20": {75: (32, 14), 100: (45, 14), 150: (45, 14), 200: (60, 14),
               300: (86, 14), 600: (141, 14), 1200: (270, 14)},
    "lide70": {75: (14, 2), 150: (21, 5), 300: (41, 13), 600: (42, 5),
               1200: (513, 10)},
}


def _times():
    try:
        return json.loads(TIMES_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _remember_time(model, mode, dpi, height, took, lead):
    """Keep the last few (height mm, seconds, seconds before data) per
    scanner, mode and resolution."""
    data = _times()
    key = f"{model.key}|{mode}|{dpi}"
    data[key] = (data.get(key, []) + [[round(height, 1), round(took, 1),
                                       round(lead, 1)]])[-6:]
    try:
        TIMES_FILE.write_text(json.dumps(data), encoding="utf-8")
    except OSError:
        pass


def estimate_time(model, mode, dpi, area=None):
    """Roughly how many seconds this scan will take, or None if nothing
    similar was scanned yet. Scan time is a fixed part (warm-up, calibration,
    carriage return) plus a part that grows with the height scanned."""
    mode = "Gray" if MODES.get(mode, mode) == "Lineart" else MODES.get(mode, mode)
    height = _scan_area(area or (0, 0) + model.bed, dpi,
                        3 if mode == "Color" else 1, model.bed)[0][3]
    data = _times()
    obs = data.get(f"{model.key}|{mode}|{dpi}")
    if not obs:                              # the other mode is a fair guess
        other = "Gray" if mode == "Color" else "Color"
        obs = data.get(f"{model.key}|{other}|{dpi}")
    if not obs:
        seed = SEED_TIMES.get(model.key, {}).get(dpi)
        if not seed:
            return None
        obs = [[model.bed[1], seed[0], seed[1]]]
    # the latest scan of the smallest and of the largest height seen
    lo = [o for o in obs if o[0] == min(o[0] for o in obs)][-1]
    hi = [o for o in obs if o[0] == max(o[0] for o in obs)][-1]
    if hi[0] - lo[0] > 0.2 * hi[0]:          # two heights: a line through them
        per_mm = max(0.0, (hi[1] - lo[1]) / (hi[0] - lo[0]))
        fixed = max(0.0, hi[1] - per_mm * hi[0])
    else:
        h0, total, lead = obs[-1]
        # a driver that delivers everything at the end has lead == total
        fixed = lead if lead < 0.9 * total else min(8.0, 0.3 * total)
        per_mm = (total - fixed) / max(h0, 1.0)
    return fixed + per_mm * height


def _interrupt(proc):
    """Ask a running scanimage to stop: one SIGINT, on which the driver
    cancels and sends the carriage home. Then just wait for it to exit.

    Never end scanimage by force, and never send a second SIGINT (scanimage
    then quits on the spot): a LiDE 70 abandoned in the middle of a 1200 dpi
    scan stopped answering on USB until its cable was replugged."""
    try:
        subprocess.run([str(KILL), "-INT", "-W", str(proc.pid)], env=_env(),
                       capture_output=True, creationflags=NO_WINDOW,
                       timeout=15)
    except (OSError, subprocess.SubprocessError) as e:
        _log(f"stop: could not signal scanimage ({e}); the scan runs on")


class _Live:
    """Builds a small picture of a scan from its raw rows while it runs.

    `show(picture, fraction)` gets the part scanned so far (full width, top
    to wherever the carriage is) a few times a second, on the scan's thread.
    `crop` is the box scan() cuts out of the result; the picture is cut the
    same way. Without `show` only the rows are counted."""

    def __init__(self, show=None, crop=None):
        self.show, self.crop = show, crop
        self.height = self.rows = 0

    def begin(self, width, height, channels, bits=8):
        self.width, self.height, self.bits = width, height, bits
        self.rowbytes = (width + 7) // 8 if bits == 1 else \
            width * channels * bits // 8
        self.mode = "RGB" if channels == 3 else "L"
        k = min(1.0, LIVE_SIDE / max(width, height))
        self.pw, self.ph = max(1, round(width * k)), max(1, round(height * k))
        self.img = Image.new(self.mode, (self.pw, self.ph)) if self.show else None
        self.rows = self.drawn = 0
        self.pending = bytearray()
        self.shown = 0.0

    @property
    def fraction(self):
        return self.rows / self.height if self.height else 0.0

    def feed(self, data):
        if not self.height:
            return
        self.pending += data
        n = min(len(self.pending) // self.rowbytes, self.height - self.rows)
        if not n:
            return
        if self.img is None:
            del self.pending[:n * self.rowbytes]
            self.rows += n
            return
        y1 = min(self.ph, (self.rows + n) * self.ph // self.height)
        if y1 <= self.drawn:           # not enough rows for one line yet
            return
        raw = bytes(self.pending[:n * self.rowbytes])
        if self.bits == 1:             # a bitmap: a set bit is black
            strip = Image.frombuffer("1", (self.width, n), raw, "raw",
                                     "1;I", 0, 1).convert("L")
        else:                          # of 16 bits, the upper eight
            strip = Image.frombuffer(
                self.mode, (self.width, n),
                raw[0::2] if self.bits == 16 else raw, "raw", self.mode, 0, 1)
        self.img.paste(strip.resize((self.pw, y1 - self.drawn), Image.BOX),
                       (0, self.drawn))
        del self.pending[:n * self.rowbytes]
        self.rows, self.drawn = self.rows + n, y1
        now = time.time()
        if now - self.shown >= 0.25 or self.rows >= self.height:
            self.shown = now
            self._emit()

    def _emit(self):
        x0, y0, x1, y1 = 0, 0, self.pw, self.ph
        if self.crop:
            kx, ky = self.pw / self.width, self.ph / self.height
            x0, y0 = int(self.crop[0] * kx), int(self.crop[1] * ky)
            x1 = min(self.pw, max(x0 + 1, math.ceil(self.crop[2] * kx)))
            y1 = min(self.ph, max(y0 + 1, math.ceil(self.crop[3] * ky)))
        bottom = min(y1, self.drawn)
        if bottom <= y0:
            return
        try:
            self.show(self.img.crop((x0, y0, x1, bottom)),
                      (bottom - y0) / (y1 - y0))
        except Exception as e:         # a display problem must not end a scan
            _log(f"live picture: {e!r}")
            self.show = self.img = None


def _spool_size(backend, l, t, w, h, dpi):
    """Pixel size of the picture a spooling driver is writing, worked out the
    way scanimage and the driver do it (the file itself has no header)."""
    if backend != "canon_lide70":
        return None

    def fixed(mm):                     # scanimage: text -> SANE fixed point
        return math.floor(float(f"{mm:.1f}") * 65536 + 0.5)

    def px(start, size):               # canon_lide70.c, sane_get_parameters
        return int(((fixed(start) + fixed(size)) - fixed(start))
                   / 65536 / 25.4 * dpi)
    return px(l, w), px(t, h)


def _open_shared(path):
    """Open a file another program is still writing, without getting in the
    way of that program deleting it."""
    k32 = ctypes.windll.kernel32
    k32.CreateFileW.restype = ctypes.c_void_p
    k32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32,
                                ctypes.c_uint32, ctypes.c_void_p,
                                ctypes.c_uint32, ctypes.c_uint32,
                                ctypes.c_void_p]
    # GENERIC_READ, share read + write + delete, OPEN_EXISTING
    h = k32.CreateFileW(str(path), 0x80000000, 7, None, 3, 0x80, None)
    if h in (None, ctypes.c_void_p(-1).value):
        raise OSError(f"cannot open {path}")
    return os.fdopen(msvcrt.open_osfhandle(h, os.O_RDONLY), "rb", buffering=0)


_PNM_HEAD = re.compile(rb"P([56])\s+(?:#[^\n]*\n\s*)*(\d+)\s+(\d+)\s+(\d+)\s")
_PBM_HEAD = re.compile(rb"P4\s+(?:#[^\n]*\n\s*)*(\d+)\s+(\d+)\s")


def _pnm_layout(head):
    """Of a PNM file's first bytes: (where the pixels start, width, height,
    channels, bits per sample). None while the header is not all there yet,
    False if it is no picture this app can follow."""
    if head[:2] == b"P4":
        m = _PBM_HEAD.match(head)
        return m and (m.end(), int(m.group(1)), int(m.group(2)), 1, 1)
    m = _PNM_HEAD.match(head)
    if not m:
        return False if len(head) > 4096 else None
    bits = {b"255": 8, b"65535": 16}.get(m.group(4))
    if not bits:
        return False
    return (m.end(), int(m.group(2)), int(m.group(3)),
            3 if m.group(1) == b"6" else 1, bits)


def _read_deep(path):
    """A 16-bit PNM file as a numpy array (height, width, channels)."""
    import numpy as np
    with open(path, "rb") as f:
        data = f.read()
    lay = _pnm_layout(data[:4096])
    if not lay or lay[4] != 16:
        raise ScanError("The scanner did not deliver 16-bit data.")
    off, w, h, ch, _ = lay
    return np.frombuffer(data, ">u2", w * h * ch, off).reshape(
        h, w, ch).astype(np.uint16)
_parking = []      # threads of scans whose scan bar is still on its way home


def parking():
    """True while the scan bar is still driving home from a scan whose
    picture was already handed over (see scan(), wait_home)."""
    _parking[:] = [t for t in _parking if t.is_alive()]
    return bool(_parking)


HOME_SPEED = 18.0  # mm/s the LiDE 20's scan bar drives home at, until measured
_park = {}         # the scan bar now driving home: bottom (mm), since, expect


def _home_time(model, bottom):
    """Seconds the scan bar should need to get home from `bottom` mm down
    the glass, from how long it took after earlier scans."""
    obs = _times().get(f"{model.key}|home") or []
    speeds = sorted(b / s for b, s in obs if s > 0.5)
    speed = speeds[len(speeds) // 2] if speeds else HOME_SPEED
    return max(1.0, bottom / speed)


def _remember_home(model, bottom, seconds):
    data = _times()
    key = f"{model.key}|home"
    data[key] = (data.get(key, []) + [[round(bottom, 1),
                                       round(seconds, 1)]])[-6:]
    try:
        TIMES_FILE.write_text(json.dumps(data), encoding="utf-8")
    except OSError:
        pass


def parking_bar():
    """Where the returning scan bar probably is: (mm from the top of the
    glass, seconds left), or None when it is home. The scanner does not
    report this; it is worked out from where the scan ended and how long
    the way home took before."""
    if not parking() or not _park:
        return None
    gone = time.time() - _park["since"]
    left = max(0.0, 1 - gone / _park["expect"])
    return _park["bottom"] * left, _park["expect"] * left


def _wait_home(cancel=None):
    """Block until no earlier scan is still parking."""
    if parking():
        _log("waiting for the scan bar to get home from the last scan")
    while parking():
        if cancel is not None and cancel.is_set():
            raise ScanCancelled("The scan was stopped.")
        time.sleep(0.1)


def _watch_size(proc, pnm, complete):
    """Set `complete` once scanimage's output file holds the whole picture."""
    need = None
    while proc.poll() is None:
        try:
            if need is None:
                with open(pnm, "rb") as f:
                    lay = _pnm_layout(f.read(512))
                if lay is False:
                    return
                if lay:
                    off, w, h, ch, bits = lay
                    need = off + h * ((w + 7) // 8 if bits == 1
                                      else w * ch * bits // 8)
            elif os.path.getsize(pnm) >= need:
                complete.set()
                return
        except OSError:
            pass
        time.sleep(0.1)


def _follow(view, proc, pnm, spool_size, started, on_rows, complete=None):
    """Feed `view` from the file the picture is growing in, until scanimage
    exits: its own output file `pnm`, or the driver's spool file when
    `spool_size` = (width, height, channels) is given.
    `on_rows(fraction)` is called as rows arrive; `complete` is set when the
    last row is in."""
    f, head = None, b""
    try:
        while True:
            ended = proc.poll() is not None
            data = b""
            if f is None:
                if spool_size:
                    new = [p for p in SPOOL_DIR.glob("scan.*")
                           if p.stat().st_mtime >= started - 2]
                    if new:
                        f = _open_shared(max(new, key=lambda p: p.stat().st_mtime))
                        view.begin(*spool_size)
                else:
                    f = open(pnm, "rb", buffering=0)
            if f is not None:
                data = f.read(4 << 20) or b""
            if data and not view.height:       # still in the PNM header
                head += data
                lay = _pnm_layout(head)
                if lay is False:
                    return                      # not a picture we can follow
                if not lay:
                    data = b""
                else:
                    view.begin(*lay[1:])
                    data = head[lay[0]:]
            if data and view.height:
                view.feed(data)
                if on_rows:
                    on_rows(view.fraction)
                if complete is not None and view.rows >= view.height:
                    complete.set()
            if ended and not data:
                return
            if not data:
                time.sleep(0.15)
    except OSError as e:
        _log(f"live picture: {e}")
    finally:
        if f is not None:
            f.close()


def list_devices() -> str:
    if not driver_installed():
        raise ScanError(f"Scanner driver not found: {SCANIMAGE}")
    _wait_home()
    r = subprocess.run([str(SCANIMAGE), "-L"], env=_env(), capture_output=True,
                       text=True, creationflags=NO_WINDOW, timeout=60)
    return (r.stdout + r.stderr).strip()


MIN_SCAN_BYTES = 16 * 1024           # the driver never starts on tiny scans
USB_NOTE = ("USB: plug the scanner straight into a port on the motherboard "
            "(back of the PC), not a hub or front-panel socket.")
USB_TIPS = (
    "Plug the scanner straight into a USB port on the motherboard - the "
    "sockets on the back of the PC - not into a hub, a monitor, a keyboard "
    "or a front-panel socket.\n\n"
    "The scanner gets all its power through that cable. On a weak port it "
    "drops off USB in the middle of a scan, and the rest of the picture "
    "comes out black. Colour scans of dark originals are hit first.\n\n"
    "If that still happens on a back port, try a different back port: on "
    "this PC one port failed and another works every time.\n\n"
    "After moving the cable to a different port, Windows needs the WinUSB "
    "driver again for that port: press Install driver. Until then the "
    "scanner is not found.")
LOST_USB = (
    "The scanner dropped off USB during the scan.\n\n"
    "Unplug its USB cable, wait a few seconds and plug it back in. If this "
    "keeps happening, plug the scanner straight into a different port on the "
    "motherboard (back of the PC, no hub or front-panel socket) or try "
    "another cable: it is powered through that cable, and colour scans of "
    "dark originals strain it the most. A different port needs the WinUSB "
    "driver again (Install driver button).")
NO_DRIVER = (
    "The {name} is connected, but Windows has no driver for it on this USB "
    "port yet.\n\nPress Install driver in the window (or run "
    "winusb_setup.py --install), then try again.")
NOT_FOUND = (
    "The scanner was not found.\n\n"
    "Unplug its USB cable, wait a few seconds and plug it back in, then try "
    "again.\n\nIf you moved it to a different USB port, Windows needs the "
    "WinUSB driver again for that port: press Install driver in the window "
    "(or run winusb_setup.py --install). In Device Manager the scanner must "
    "end up under 'Universal Serial Bus devices', not 'Other devices' (see "
    "CLAUDE.md).")


def _scan_area(area, dpi, channels, bed=(BED_W, BED_H)):
    """Area to really scan, and the box to crop out of the result.

    The driver waits for a first couple of kB before it starts reading, so a
    scan smaller than that never begins. Scan a bigger area and crop instead.
    """
    bed_w, bed_h = bed
    l = min(max(0.0, area[0]), bed_w - 1)
    t = min(max(0.0, area[1]), bed_h - 1)
    w, h = min(area[2], bed_w - l), min(area[3], bed_h - t)
    area = (l, t, w, h)

    def px(mm):
        return max(1, round(mm / 25.4 * dpi))

    if px(w) * px(h) * channels >= MIN_SCAN_BYTES:
        return area, None
    w2 = min(bed_w, max(w, 40.0))
    h2 = min(bed_h, max(h, MIN_SCAN_BYTES * 25.4 * 25.4 /
                        (dpi * dpi * channels * w2) + 1))
    l2 = min(max(0.0, l - (w2 - w) / 2), bed_w - w2)
    t2 = min(t, bed_h - h2)
    x0, y0 = round((l - l2) / 25.4 * dpi), round((t - t2) / 25.4 * dpi)
    return (l2, t2, w2, h2), (x0, y0, x0 + px(w), y0 + px(h))


EXTRA_DEFAULT = {"depth": 8, "source": "", "filter": "", "brightness": 0,
                 "contrast": 0, "gamma": 1.0, "native_bw": False,
                 "threshold": 50}
GAMMA_TABLE = {"plustek": 4096, "genesys": 256}    # entries, per driver

# What the simulated scanner offers: everything, in scanimage's own words.
DEMO_FILM = (36.0, 220.0)
DEMO_OPTIONS = parse_options("""
    --mode Color|Gray|Lineart [Color]
    --source Flatbed|Transparency Adapter [Flatbed]
    --depth 8|16bit [8]
    --resolution 4800|2400|1200|600|300|150|75dpi [75]
    --custom-gamma[=(yes|no)] [no] [advanced]
    --gamma-table 0..65535,... [inactive]
    --red-gamma-table 0..65535,... [inactive]
    --green-gamma-table 0..65535,... [inactive]
    --blue-gamma-table 0..65535,... [inactive]
    --brightness -100..100 (in steps of 1) [0]
    --contrast -100..100 (in steps of 1) [0]
    --color-filter Red|Green|Blue|None [None]
    --threshold 0..100% [inactive]
""")


def can(model, what) -> bool:
    """Does this scanner's driver offer `what`: "depth" (more than 8 bits),
    "source" (film as well as the glass), "filter" (its own drop-out
    colour), "brightness", "contrast", "gamma", "native_bw" (black & white
    by the scanner), "threshold" (with an adjustable level), "high_dpi"."""
    o = model.options or {}
    if what == "depth":
        return any(v.isdigit() and int(v) > 8
                   for v in o.get("depth", {}).get("values", ()))
    if what == "source":
        return len(o.get("source", {}).get("values", ())) > 1
    if what == "filter":
        return "Red" in o.get("color-filter", {}).get("values", ())
    if what in ("brightness", "contrast", "threshold"):
        return o.get(what, {}).get("kind") == "range"
    if what == "gamma":
        return "custom-gamma" in o and "gamma-table" in o and (
            model.backend in GAMMA_TABLE or o is DEMO_OPTIONS)
    if what == "native_bw":
        return "Lineart" in o.get("mode", {}).get("values", ())
    if what == "high_dpi":
        return any(d > NORMAL_DPI for d in model.all_dpis)
    return False


def driver_args(model, sane_mode, extra):
    """Turn the extra scan settings (see EXTRA_DEFAULT) into scanimage
    options, as far as this scanner's driver offers them:
    (options before the mode, options after it, what was left out).
    The order matters: scanimage sets them one by one, and what a driver
    offers changes with the source and the mode."""
    opts = model.options or {}
    first, rest, skipped = [], [], []

    def ranged(name, value):
        o = opts[name]
        return str(int(max(o.get("lo", -100), min(o.get("hi", 100), value))))

    if extra.get("source") and extra["source"] != (sources(model) or [""])[0]:
        if extra["source"] in sources(model):
            first += ["--source", extra["source"]]
        else:
            skipped.append("source")
    if extra.get("depth", 8) > 8 and sane_mode != "Lineart":
        deep = [int(v) for v in opts.get("depth", {}).get("values", ())
                if v.isdigit() and int(v) > 8]
        if deep:
            rest += ["--depth", str(max(deep))]
        else:
            skipped.append("depth")
    for name in ("brightness", "contrast"):
        if extra.get(name):
            if can(model, name):
                rest += ["--" + name, ranged(name, extra[name])]
            else:
                skipped.append(name)
    gamma = float(extra.get("gamma") or 1.0)
    if abs(gamma - 1.0) > 0.01:
        # in colour the drivers take three tables, in gray the fourth; the
        # ones not in use are switched off and must not be set
        tables = [n for n in (["red-gamma-table", "green-gamma-table",
                               "blue-gamma-table"] if sane_mode == "Color"
                              else ["gamma-table"]) if n in opts]
        if can(model, "gamma") and tables and sane_mode != "Lineart":
            size = GAMMA_TABLE[model.backend]
            rest.append("--custom-gamma=yes")
            for name in tables:        # 33 points; scanimage fills between
                top = opts[name].get("hi", 255)
                rest += ["--" + name, "-".join(
                    f"[{round(i * (size - 1) / 32)}]"
                    f"{round(top * (i / 32) ** (1 / gamma))}"
                    for i in range(33))]
        else:
            skipped.append("gamma")
    if sane_mode == "Lineart" and can(model, "threshold"):
        rest += ["--threshold", ranged("threshold", extra.get("threshold", 50))]
    if extra.get("filter") and sane_mode != "Color":
        rest += ["--color-filter", extra["filter"]]    # checked by scan()
    return first, rest, skipped


def scan(mode="Color", dpi=300, area=None, progress=None,
         model=None, cancel=None, live=None, wait_home=False,
         extra=None) -> Image.Image:
    """Scan `area` = (left, top, width, height) in mm; returns a PIL image.

    `extra` holds the settings beyond mode, resolution and area (see
    EXTRA_DEFAULT). What the driver does not offer is left out, except the
    drop-out colour, which the app then does itself from a colour scan.
    A 16-bit scan returns its 8-bit picture with the full data as a numpy
    array (height, width, channels; uint16) in its `deep` attribute.

    `model` is the Scanner to use; None takes the one that is plugged in.
    `cancel` is a threading.Event; setting it stops the scan, which then
    raises ScanCancelled.
    `live(picture, fraction)` is called a few times a second, on this
    thread's helper, with a small picture of the part scanned so far and how
    much of the area that is (0..1).
    The picture is returned as soon as its last line has arrived, while the
    scan bar is still driving home (on the LiDE 20 that takes up to 17 s);
    scanimage finishes that in the background, the next scan waits for it
    (see parking()), and Python does not exit before it is done.
    wait_home=True returns only when the scanner is ready again."""
    model = model or pick_scanner()
    if model.network:          # no scanimage: the scanner is asked over HTTP
        return _scan_network(model, mode, dpi, area, progress, cancel, extra)
    if not driver_installed():
        raise ScanError(f"Scanner driver not found:\n{SCANIMAGE}")
    try:                       # connected, but no WinUSB driver on this port?
        if dict(find_scanners()).get(model) is False:
            raise ScanError(NO_DRIVER.format(name=model.name))
    except OSError:
        pass
    extra = dict(EXTRA_DEFAULT, **(extra or {}))
    if not model.known or (model.options is None and extra != EXTRA_DEFAULT):
        read_caps(model)       # also: which of the extras the driver has
    if dpi not in model.dpis:
        raise ScanError(f"The {model.name} scans at "
                        f"{', '.join(str(d) for d in model.dpis)} dpi, "
                        f"not at {dpi}.")
    # Black & white is scanned in gray and thresholded here (the window does
    # the same, with an adjustable level): the scanner's own 1-bit mode is the
    # least reliable one on this setup.
    sane_mode = MODES.get(mode, mode)
    bw = sane_mode == "Lineart"
    if bw:
        extra["depth"] = 8     # two levels come out either way
    # black & white by the scanner itself, or cut from a gray scan here
    native_bw = bw and extra["native_bw"] and can(model, "native_bw")
    channel = None             # drop-out colour done here: keep this channel
    if extra["filter"] and sane_mode != "Color":
        if not can(model, "filter"):
            channel = "RGB".index(extra["filter"][0].upper())
            extra["filter"], sane_mode, native_bw = "", "Color", False
    else:
        extra["filter"] = ""
    if sane_mode == "Lineart" and not native_bw:
        sane_mode = "Gray"
    first, rest, skipped = driver_args(model, sane_mode, extra)
    deep = "--depth" in rest
    (l, t, w, h), crop = _scan_area(area or (0, 0) + model.bed, dpi,
                                    3 if sane_mode == "Color" else 1,
                                    model.bed)
    size = (w / 25.4 * dpi) * (h / 25.4 * dpi) * (
        3 if sane_mode == "Color" else 1) * (2 if deep else 1)
    if size > MAX_SCAN_BYTES:
        raise ScanError(
            f"That scan would be {size / 1e6:.0f} MB of picture, more than "
            f"this app handles ({MAX_SCAN_BYTES / 1e6:.0f} MB). Choose a "
            "smaller area or a lower resolution"
            + (", or 8-bit depth." if deep else "."))
    _wait_home(cancel)
    fd, tmp = tempfile.mkstemp(prefix="canoscan-", suffix=".pnm")
    os.close(fd)
    # "-d plustek" = the first scanner that driver finds. The full device
    # name would go stale: its USB address changes when the scanner re-attaches.
    cmd = [str(SCANIMAGE), "-d", model.backend, "--format=pnm", "-p"] + first \
        + ["--mode", sane_mode] + rest + [
            "--resolution", str(dpi), "-l", f"{l:.1f}", "-t", f"{t:.1f}",
            "-x", f"{w:.1f}", "-y", f"{h:.1f}"]
    if skipped:
        _log(f"not offered by the {model.name}'s driver, left out: "
             + ", ".join(skipped))
    env = _env()
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    # Level 1 = errors only. They are the only sign of a scan that lost the
    # scanner half-way: the driver then pads the image with black and
    # scanimage still exits with 0.
    if DEBUG or model.errors:
        env["SANE_DEBUG_" + model.backend.upper()] = "20" if DEBUG else "1"
    driver_log = None
    if DEBUG:                 # full driver trace, one file per scan
        driver_log = open(LOG_DIR / time.strftime("driver-%Y%m%d-%H%M%S.log"),
                          "w", encoding="utf-8")
    started = time.time()
    lead = []                 # seconds until the first image data arrived
    _log(f"scan start ({model.name}): " + " ".join(cmd[1:]))
    channels = 3 if sane_mode == "Color" else 1
    spool = None              # size of the picture in the driver's spool file
    if model.backend in SPOOLING and sane_mode != "Lineart" and not deep:
        size = _spool_size(model.backend, l, t, w, h, dpi)
        spool = size and size + (channels,)
        for old in SPOOL_DIR.glob("scan.*"):   # left by a scan that crashed
            try:
                if time.time() - old.stat().st_mtime > 86400:
                    old.unlink()
            except OSError:
                pass

    def rows_arrived(fraction):   # spooling driver: the file is the progress
        if not lead:
            lead.append(time.time() - started)
        if progress:
            progress(100.0 * fraction)

    def cleanup():
        if driver_log:
            driver_log.close()
        try:
            os.remove(tmp)
        except OSError:
            pass

    class Run:                # one scanimage process and what it said
        pass

    def run_once():
        run = Run()
        run.log, run.errors = [], 0
        run.complete = threading.Event()   # the whole picture is in tmp
        run.ended = threading.Event()      # scanimage has exited
        run.lock = threading.Lock()
        run.detached = False               # scan() has returned already
        with open(tmp, "wb") as out:
            # cwd=Log: anything the driver dumps lands there, not in the root
            proc = subprocess.Popen(cmd, env=env, stdout=out, cwd=str(LOG_DIR),
                                    stderr=subprocess.PIPE,
                                    creationflags=NO_WINDOW)
        run.proc = proc
        if cancel is not None:
            def watch():
                while proc.poll() is None:
                    if cancel.wait(0.2):
                        if not run.detached:
                            _log("stop requested")
                            _interrupt(proc)
                        return
            threading.Thread(target=watch, daemon=True).start()
        follower = None
        if spool or live:
            follower = threading.Thread(target=_follow, daemon=True, args=(
                _Live(live, crop), proc, tmp, spool, time.time(),
                rows_arrived if spool else None,
                None if spool else run.complete))
        elif not wait_home:
            follower = threading.Thread(target=_watch_size, daemon=True,
                                        args=(proc, tmp, run.complete))
        if follower:
            follower.start()

        def drain():          # reads what scanimage says until it exits
            buf = b""
            while True:
                chunk = proc.stderr.read(64)
                if not chunk:
                    break
                buf += chunk
                parts = re.split(rb"[\r\n]", buf)
                buf = parts.pop()
                for line in parts:
                    text = line.decode("utf-8", "replace").strip()
                    m = re.match(r"Progress:\s*([\d.]+)%", text)
                    if m:
                        if spool or run.detached:
                            continue   # spool: the picture handed over, fast
                        if not lead:
                            lead.append(time.time() - started)
                        if progress:
                            progress(float(m.group(1)))
                    elif text:
                        if driver_log:
                            driver_log.write(text + "\n")
                        if any(e in text for e in model.errors):
                            run.errors += 1
                        if not text.startswith("["):   # skip debug trace
                            run.log.append(text)
            proc.wait()
            if follower:
                follower.join(10)
            with run.lock:
                run.ended.set()
                detached = run.detached
            if detached:      # nobody is waiting for us: tidy up here
                cleanup()
                took_home = time.time() - run.done_at
                note = f"scan bar home {took_home:.0f}s after the picture"
                if run.errors or proc.returncode:
                    note += (f", with {run.errors} driver errors and exit "
                             f"{proc.returncode} on the way")
                else:
                    _remember_home(model, t + h, took_home)
                _log(note)

        # Not a daemon thread: Python stays alive until the scan bar is home.
        # Ending scanimage early would leave the bar out on the glass.
        run.thread = threading.Thread(target=drain)
        run.thread.start()
        while not run.ended.wait(0.1):
            if run.complete.is_set() and not wait_home and not run.errors \
                    and not (cancel is not None and cancel.is_set()):
                run.done_at = time.time()  # the bar turns round about now
                time.sleep(0.4)            # room for a late driver error
                if not run.errors:
                    break                  # picture is in: do not wait
        return run

    run = None
    try:
        # The scanner drops off the USB bus for a moment after a failed scan
        # (and sometimes after a good one), so the next scan may find no
        # device at first. Wait it out.
        for attempt in range(REATTACH_TRIES):
            run = run_once()
            proc, log, errors = run.proc, run.log, run.errors
            early = not run.ended.is_set()   # the scan bar is still out
            if cancel is not None and cancel.is_set() and not early:
                _log("scan stopped on request")
                raise ScanCancelled("The scan was stopped.")
            if early or not any(
                    "no SANE devices found" in t or "open of device" in t
                    for t in log):
                break
            _log(f"scanner not on USB yet, retrying ({attempt + 1})")
            del lead[:]
            started = time.time()
            time.sleep(REATTACH_WAIT)
        else:
            _log("scan FAILED: scanner not found")
            raise ScanError(NOT_FOUND)
        took = time.time() - started
        if errors:
            _log(f"scan FAILED after {took:.0f}s: scanner lost during the "
                 f"scan ({errors} driver errors, exit {proc.returncode})")
            raise ScanError(LOST_USB)
        if not early and (proc.returncode != 0 or os.path.getsize(tmp) == 0):
            msg = ("\n".join(log[-8:]) or
                   f"scanimage failed (exit {proc.returncode})")
            _log(f"scan FAILED after {took:.0f}s "
                 f"(exit {proc.returncode}): " + " | ".join(log[-8:]))
            raise ScanError(msg)
        _remember_time(model, sane_mode, dpi, h, took,
                       lead[0] if lead else took)
        # Open it ourselves: given a file name, Pillow memory-maps gray
        # pictures, and the temp file could then never be deleted.
        data = None
        if deep:                        # 16 bits: Pillow would cut them to 8
            data = _read_deep(tmp)
            if crop:
                data = data[crop[1]:crop[3], crop[0]:crop[2]]
            if channel is not None:
                data = data[:, :, channel:channel + 1]
            small = (data >> 8).astype("uint8")
            img = Image.fromarray(small[:, :, 0] if small.shape[2] == 1
                                  else small)
        else:
            with open(tmp, "rb") as f:
                img = Image.open(f)
                img.load()              # reads everything into memory
            if spool and img.size != spool[:2]:
                _log(f"note: expected {spool[0]}x{spool[1]} px from the "
                     f"spool file, the scan is {img.width}x{img.height}")
            if crop:
                img = img.crop(crop)
            if channel is not None and img.mode == "RGB":
                img = img.getchannel(channel)
        if bw and img.mode != "1":
            # the scanner was to decide but could not (no such mode, or the
            # drop-out colour needed a colour scan): cut at its level here
            cut = round(extra["threshold"] * 2.55) if extra["native_bw"] \
                else BW_THRESHOLD
            img = img.convert("L").point(
                lambda v: 255 if v >= cut else 0, "1")
        elif data is not None:
            img.deep = data
        _log(f"scan ok in {took:.0f}s (first data after "
             f"{lead[0] if lead else took:.0f}s): "
             f"{img.width}x{img.height} {img.mode}"
             + (", scan bar still on its way home" if early else ""))
        return img
    finally:
        # If scanimage is still running (the bar driving home, or an error
        # on the way here), its reader thread tidies up when it exits.
        handed = False
        if run is not None:
            with run.lock:
                if not run.ended.is_set():
                    run.detached = handed = True
                    since = getattr(run, "done_at", time.time())
                    run.done_at = since
                    _park.update(bottom=t + h, since=since,
                                 expect=_home_time(model, t + h))
                    _parking.append(run.thread)
        if not handed:
            cleanup()


NO_NETWORK = (
    "No scanner was found in the network.\n\n"
    "The scanner must be switched on and shared by AirSane (or speak eSCL "
    "itself), and this PC must be in the same network. Press Find to look "
    "again or to type its address, for example 192.168.1.50:8090.")


def _scan_network(model, mode, dpi, area, progress, cancel, extra):
    """scan() for a scanner in the network (eSCL, AirSane). The scanner
    sends the finished picture as a PNG file, or as a JPEG if it has no
    PNG; it arrives in one go, so there is no live picture. Of the extra
    settings only the drop-out colour (done here, from a colour scan) and
    black & white by the scanner apply; the rest is left out."""
    extra = dict(EXTRA_DEFAULT, **(extra or {}))
    if not (model.url and model.known) and not connect_network(model):
        raise ScanError(NO_NETWORK)
    if dpi not in model.dpis:
        raise ScanError(f"The {model.device or model.name} scans at "
                        f"{', '.join(str(d) for d in model.dpis)} dpi, "
                        f"not at {dpi}.")
    sane_mode = MODES.get(mode, mode)
    bw = sane_mode == "Lineart"
    native_bw = bw and extra["native_bw"] and can(model, "native_bw")
    channel = None             # drop-out colour: keep this channel
    if extra["filter"] and sane_mode != "Color":
        channel = "RGB".index(extra["filter"][0].upper())
        sane_mode, native_bw = "Color", False
    if sane_mode == "Lineart" and not native_bw:
        sane_mode = "Gray"
    to_gray = False            # a scanner without a gray mode: from colour
    if sane_mode == "Gray" and model.modes \
            and escl.MODES["Gray"] not in model.modes:
        sane_mode, to_gray = "Color", True
    bed_w, bed_h = model.bed
    l, t, w, h = area or (0, 0) + model.bed
    l, t = min(max(0.0, l), bed_w - 1), min(max(0.0, t), bed_h - 1)
    w, h = min(w, bed_w - l), min(h, bed_h - t)
    size = (w / 25.4 * dpi) * (h / 25.4 * dpi) * (
        3 if sane_mode == "Color" else 1)
    if size > MAX_SCAN_BYTES:
        raise ScanError(
            f"That scan would be {size / 1e6:.0f} MB of picture, more than "
            f"this app handles ({MAX_SCAN_BYTES / 1e6:.0f} MB). Choose a "
            "smaller area or a lower resolution.")
    skipped = [k for k in ("depth", "source", "brightness", "contrast",
                           "gamma") if extra[k] != EXTRA_DEFAULT[k]]
    if skipped:
        _log(f"not offered by a network scanner, left out: "
             + ", ".join(skipped))
    kind = "image/png" if "image/png" in model.formats or not model.formats \
        else "image/jpeg"      # PNG: every pixel as the scanner read it
    started, lead = time.time(), []
    _log(f"scan start ({model.device or model.name} at {model.url}): "
         f"{sane_mode} {dpi} dpi, {l:.1f},{t:.1f} {w:.1f}x{h:.1f} mm, {kind}")

    def run():
        return escl.scan(
            model.url, sane_mode, dpi, (l, t, w, h), kind,
            progress=(lambda part: progress(100.0 * part)) if progress
            else None, cancel=cancel,
            started=lambda: lead.append(time.time() - started))

    try:
        try:
            data = run()
        except escl.Unreachable:
            # its address may have changed (DHCP): look for it once more
            old, model.url = model.url, ""
            if not connect_network(model):
                model.url = old
                raise
            _log(f"network scanner moved from {old} to {model.url}")
            data = run()
        img = Image.open(io.BytesIO(data))
        img.load()
    except escl.Cancelled:
        _log("scan stopped on request")
        raise ScanCancelled("The scan was stopped.") from None
    except (escl.EsclError, OSError, ValueError) as e:
        _log(f"scan FAILED after {time.time() - started:.0f}s: {e}")
        raise ScanError(str(e)) from e
    took = time.time() - started
    _remember_time(model, sane_mode, dpi, h, took, lead[0] if lead else took)
    if img.mode not in ("RGB", "L", "1"):
        img = img.convert("L" if sane_mode == "Gray" else "RGB")
    if channel is not None and img.mode == "RGB":
        img = img.getchannel(channel)
    elif to_gray:
        img = img.convert("L")
    if bw and img.mode != "1":
        cut = round(extra["threshold"] * 2.55) if extra["native_bw"] \
            else BW_THRESHOLD
        img = img.convert("L").point(lambda v: 255 if v >= cut else 0, "1")
    _log(f"scan ok in {took:.0f}s (first data after "
         f"{lead[0] if lead else took:.0f}s): {img.width}x{img.height} "
         f"{img.mode}, {len(data) / 1e6:.1f} MB over the network")
    return img


def demo_scan(mode="Color", dpi=300, area=None, progress=None,
              model=None, cancel=None, live=None, extra=None) -> Image.Image:
    """Simulated scanner: a photo lying on the glass. For trying the GUI.
    It offers every extra setting (DEMO_OPTIONS) and imitates the ones
    that change the picture: depth, drop-out colour, black & white by the
    scanner with its level, brightness, contrast and gamma."""
    extra = dict(EXTRA_DEFAULT, **(extra or {}))
    l, t, w, h = area or (0, 0, BED_W, BED_H)
    dpi = min(dpi, 300)
    s = dpi / 25.4
    img = Image.new("RGB", (max(1, round(w * s)), max(1, round(h * s))),
                    (250, 250, 248))
    d = ImageDraw.Draw(img)

    def box(x0, y0, x1, y1):
        return [(x0 - l) * s, (y0 - t) * s, (x1 - l) * s, (y1 - t) * s]

    d.rectangle(box(12, 15, 162, 118), fill=(226, 222, 210))
    d.rectangle(box(18, 21, 156, 96), fill=(86, 140, 190))
    d.ellipse(box(118, 30, 142, 54), fill=(246, 208, 96))
    d.polygon([((18 - l) * s, (96 - t) * s), ((62 - l) * s, (48 - t) * s),
               ((98 - l) * s, (96 - t) * s)], fill=(70, 96, 84))
    d.polygon([((70 - l) * s, (96 - t) * s), ((112 - l) * s, (60 - t) * s),
               ((156 - l) * s, (96 - t) * s)], fill=(54, 78, 70))
    for i in range(3):
        d.rectangle(box(18, 102 + i * 4.5, 120 - i * 22, 103.6 + i * 4.5),
                    fill=(84, 84, 88))
    # a second, slightly tilted card further down the glass
    cw, ch = max(1, round(70 * s)), max(1, round(45 * s))
    card = Image.new("RGB", (cw, ch), (232, 120, 90))
    cd = ImageDraw.Draw(card)
    cd.rectangle([cw * 0.08, ch * 0.12, cw * 0.92, ch * 0.3], fill=(250, 240, 225))
    for i in range(3):
        cd.rectangle([cw * 0.08, ch * (0.45 + i * 0.15), cw * (0.8 - i * 0.2),
                      ch * (0.5 + i * 0.15)], fill=(120, 50, 40))
    mask = Image.new("L", (cw, ch), 255).rotate(6, expand=True)
    card = card.rotate(6, expand=True, resample=Image.BICUBIC)
    img.paste(card, (round((110 - l) * s), round((170 - t) * s)), mask)
    view = _Live(live)
    view.begin(img.width, img.height, 3)
    raw, step = img.tobytes(), -(-img.height // 10) * img.width * 3
    for i in range(1, 11):
        time.sleep(0.06)
        if live:
            view.feed(raw[(i - 1) * step:i * step])
        if progress:
            progress(i * 10.0)
    if extra["source"].startswith("Transparency"):    # a slide: darker
        img = ImageEnhance.Brightness(img).enhance(0.8)
    if extra["brightness"] or extra["contrast"] or extra["gamma"] != 1.0:
        g, b, c = extra["gamma"], extra["brightness"], extra["contrast"]
        img = img.point([max(0, min(255, round(
            (255 * (v / 255) ** (1 / g) - 128) * (1 + c / 100) + 128
            + b * 1.27))) for v in range(256)] * 3)
    lineart = mode in ("Lineart", "Black & white")
    if mode == "Gray" or lineart:
        img = img.getchannel("RGB".index(extra["filter"][0].upper())) \
            if extra["filter"] else img.convert("L")
    if lineart:
        cut = round(extra["threshold"] * 2.55) if extra["native_bw"] \
            else BW_THRESHOLD
        return img.point(lambda v: 255 if v >= cut else 0, "1")
    if extra["depth"] > 8:
        try:
            import numpy as np
            a = np.asarray(img, np.uint16)
            img.deep = (a * 257).reshape(img.height, img.width, -1)
        except ImportError:
            pass
    return img


_icc = {"bytes": None, "name": "", "convert": False}


def _srgb_profile():
    """The sRGB profile as bytes. Made once: it carries the time it was
    made, so two of them would not be equal."""
    if "srgb" not in _icc:
        from PIL import ImageCms
        _icc["srgb"] = ImageCms.ImageCmsProfile(
            ImageCms.createProfile("sRGB")).tobytes()
    return _icc["srgb"]


def set_icc(choice="", convert=False):
    """Choose the colour profile that colour pictures are saved with: ""
    for none, "srgb", or the path of an .icc / .icm file (say, one made
    for this scanner from a calibration target). With `convert` the
    colours are translated from that file's profile to sRGB, and the files
    carry sRGB. Returns what went wrong, or "" when it worked.
    PNG, JPEG and TIFF files carry the profile; PDFs do not."""
    _icc.update(bytes=None, name="", convert=False)
    if not choice:
        return ""
    try:
        if choice == "srgb":
            data = _srgb_profile()
        else:
            data = Path(choice).read_bytes()
            if len(data) < 132 or data[36:40] != b"acsp":
                return "That file is not a colour profile."
            if data[16:20] != b"RGB ":
                return "That profile is not for RGB pictures."
    except (OSError, ImportError) as e:
        return f"The colour profile could not be read: {e}"
    _icc.update(bytes=data, name=choice,
                convert=bool(convert) and choice != "srgb")
    return ""


def managed(im):
    """A picture as it goes into a file: (picture, profile to embed or
    None). Only colour pictures get one."""
    if not _icc["bytes"] or im.mode != "RGB":
        return im, None
    if _icc["convert"]:
        try:
            import io
            from PIL import ImageCms
            return ImageCms.profileToProfile(
                im, ImageCms.ImageCmsProfile(io.BytesIO(_icc["bytes"])),
                ImageCms.createProfile("sRGB"),
                outputMode="RGB"), _srgb_profile()
        except Exception as e:     # a profile that cannot be used this way
            _log(f"colours not translated to sRGB: {e!r}")
    return im, _icc["bytes"]


def save_deep(data, dpi, path):
    """Write 16-bit scan data (numpy, height x width x channels) as it came
    from the scanner: a 48-bit colour or 16-bit gray TIFF, or PNG if the
    name ends in .png. Colour files carry the profile from set_icc() -
    as it is; the data is never translated."""
    import struct
    import zlib
    import numpy as np
    path = Path(path)
    h, w, ch = data.shape
    icc = _icc["bytes"] if ch == 3 else None
    if path.suffix.lower() == ".png":
        rows = np.zeros((h, 1 + w * ch * 2), np.uint8)     # filter byte 0
        rows[:, 1:] = np.ascontiguousarray(data, ">u2").reshape(
            h, -1).view(np.uint8)

        def chunk(kind, body):
            return (struct.pack(">I", len(body)) + kind + body
                    + struct.pack(">I", zlib.crc32(kind + body)))

        per_m = round(dpi / 0.0254)
        with open(path, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(
                ">IIBBBBB", w, h, 16, 2 if ch == 3 else 0, 0, 0, 0)))
            if icc:
                f.write(chunk(b"iCCP", b"ICC profile\0\0"
                              + zlib.compress(icc)))
            f.write(chunk(b"pHYs", struct.pack(">IIB", per_m, per_m, 1)))
            f.write(chunk(b"IDAT", zlib.compress(rows.tobytes(), 6)))
            f.write(chunk(b"IEND", b""))
        return path
    path = path.with_suffix(".tif") if path.suffix.lower() not in (
        ".tif", ".tiff") else path
    body = zlib.compress(np.ascontiguousarray(data, "<u2").tobytes(), 6)
    more, tags = [b""], []
    start = 8 + len(body)

    def blob(raw):                 # what does not fit into a tag itself
        where = start + len(more[0])
        more[0] += raw + b"\0" * (len(raw) % 2)
        return where

    def tag(code, kind, count, value):
        tags.append(struct.pack("<HHII", code, kind, count, value))

    tag(256, 4, 1, w)
    tag(257, 4, 1, h)
    if ch == 1:
        tag(258, 3, 1, 16)
    else:
        tag(258, 3, ch, blob(struct.pack("<%dH" % ch, *[16] * ch)))
    tag(259, 3, 1, 8)              # compressed without loss (deflate)
    tag(262, 3, 1, 2 if ch == 3 else 1)
    tag(273, 4, 1, 8)
    tag(277, 3, 1, ch)
    tag(278, 4, 1, h)
    tag(279, 4, 1, len(body))
    res = blob(struct.pack("<II", int(dpi), 1))
    tag(282, 5, 1, res)
    tag(283, 5, 1, res)
    tag(284, 3, 1, 1)
    tag(296, 3, 1, 2)              # per inch
    if icc:
        tag(34675, 7, len(icc), blob(icc))
    with open(path, "wb") as f:
        f.write(struct.pack("<2sHI", b"II", 42, start + len(more[0]))
                + body + more[0])
        f.write(struct.pack("<H", len(tags)) + b"".join(tags)
                + struct.pack("<I", 0))
    return path


def save_pages(pages, path):
    """pages: list of (image, dpi). PDF and TIFF hold every page in one file;
    PNG and JPEG get one file per page (name_1, name_2, ...). Colour pages
    get the profile chosen with set_icc()."""
    path = Path(path)

    def tagged(im):                # the picture and its save options
        im, profile = managed(im)
        return im, ({"icc_profile": profile} if profile else {})
    ext = path.suffix.lower()
    if ext == ".pdf":
        # One page at a time, so each keeps its own dpi and compression:
        # black & white pages are stored losslessly (JPEG quality does not
        # apply to them), colour and gray pages as high-quality JPEG.
        for n, (im, d) in enumerate(pages):
            if im.mode not in ("1", "L", "RGB"):
                im = im.convert("RGB")
            im = managed(im)[0]
            opts = {} if im.mode == "1" else {"quality": 90}
            im.save(path, "PDF", resolution=float(d), append=n > 0, **opts)
        return [path]
    if ext in (".tif", ".tiff"):
        # copies: Pillow trips over save options left on an image by an
        # earlier save in another format
        ims = [im.copy() for im, _ in pages]
        d = pages[0][1]
        comp = "group4" if all(im.mode == "1" for im in ims) else "tiff_lzw"
        opts = {}                  # one profile for the file: colour only
        if all(im.mode == "RGB" for im in ims):
            done = [tagged(im) for im in ims]
            ims, opts = [im for im, _ in done], done[0][1]
        ims[0].save(path, "TIFF", save_all=True, append_images=ims[1:],
                    dpi=(d, d), compression=comp, **opts)
        return [path]
    if ext not in (".png", ".jpg", ".jpeg"):
        path, ext = path.with_suffix(".png"), ".png"
    written = []
    for i, (im, d) in enumerate(pages, 1):
        out = path if len(pages) == 1 else path.with_name(
            f"{path.stem}_{i}{path.suffix}")
        if ext == ".png":
            im, opts = tagged(im)
            im.save(out, "PNG", dpi=(d, d), **opts)
        else:
            if im.mode not in ("L", "RGB"):
                im = im.convert("L" if im.mode == "1" else "RGB")
            im, opts = tagged(im)
            im.save(out, "JPEG", quality=92, dpi=(d, d), **opts)
        written.append(out)
    return written


# ------------------------------------------------------ image helpers ----

ADJ_DEFAULT = {"brightness": 0, "contrast": 0, "saturation": 0, "sharpen": 0,
               "angle": 0.0, "auto": False, "invert": False,
               "restore": False, "warmth": 0, "tint": 0, "balance": None,
               "threshold": BW_THRESHOLD}


PLAIN_EDGE = 90      # an edge strip is empty glass if its three channels
#                      together vary by no more than this (5th to 95th centile)


def _bg_model(im):
    """Per-channel (low, high, typical) values of the empty glass in RGB `im`.

    The empty glass scans white with the lid closed, black with the lid open
    in a dark room, and as gray bands with the lid open in a lit room. So do
    not assume a colour: take it from whichever edge of the image is the most
    uniform, since an item rarely covers all four edges.

    The glass is not always one colour: the LiDE 70 gives white at the top
    and a pink tint towards the bottom. So the low and high values span all
    the edges that are plain (free of the item), and whatever lies between
    them counts as glass.
    """
    w, h = im.size
    bw, bh = max(2, round(w * 0.05)), max(2, round(h * 0.05))
    best, plain = None, []
    for box in ((0, h - bh, w, h), (w - bw, 0, w, h),
                (0, 0, w, bh), (0, 0, bw, h)):
        model, spread = [], 0
        for hist in (lambda x: [x[0:256], x[256:512], x[512:768]])(
                im.crop(box).histogram()):
            total, acc, lo, mid, hi = sum(hist), 0, None, None, 255
            for v, n in enumerate(hist):
                acc += n
                if lo is None and acc >= total * 0.05:
                    lo = v
                if mid is None and acc >= total * 0.5:
                    mid = v
                if acc >= total * 0.95:
                    hi = v
                    break
            model.append((lo, hi, mid))
            spread += hi - lo
        if best is None or spread < best[0]:
            best = (spread, model)
        if spread <= PLAIN_EDGE:
            plain.append(model)
    if len(plain) < 2:
        return best[1]
    return [(min(m[c][0] for m in plain), max(m[c][1] for m in plain),
             best[1][c][2]) for c in range(3)]


def _content_mask(img, max_side=240):
    """Small mask (255 = something lying on the glass) for `img`."""
    im = img.convert("RGB")
    im.thumbnail((max_side, max_side))
    im = im.filter(ImageFilter.MedianFilter(3))
    margin = 14
    mask = None
    for band, (lo, hi, _) in zip(im.split(), _bg_model(im)):
        m = band.point(lambda v, lo=lo, hi=hi:
                       0 if lo - margin <= v <= hi + margin else 255)
        mask = m if mask is None else ImageChops.lighter(mask, m)
    return mask.filter(ImageFilter.MedianFilter(5))      # drop specks


def _background(img):
    """Fill colour for the empty corners that rotating leaves behind."""
    im = img.convert("RGB")
    im.thumbnail((64, 64))
    r, g, b = (mid for _, _, mid in _bg_model(im))
    if img.mode == "RGB":
        return (r, g, b)
    return (r * 299 + g * 587 + b * 114) // 1000


def detect_content(img, bed=(BED_W, BED_H)):
    """Bounding box (l, t, w, h in mm) of whatever lies on a full-bed preview."""
    mask = _content_mask(img)
    sx, sy = mask.width / bed[0], mask.height / bed[1]
    mx, my = round(2 * sx), round(2 * sy)  # ignore shadows at the bed edges
    bb = mask.crop((mx, my, mask.width - mx, mask.height - my)).getbbox()
    if not bb:
        return None
    x0 = max(0.0, (bb[0] + mx) / sx - 1)
    y0 = max(0.0, (bb[1] + my) / sy - 1)
    x1 = min(bed[0], (bb[2] + mx) / sx + 1)
    y1 = min(bed[1], (bb[3] + my) / sy + 1)
    # pale items reach as far as their paper, not just their dark parts
    for box, sheet in _items(img, dpi=img.width / bed[0] * 25.4):
        if sheet:
            x0 = min(x0, max(0.0, box[0] * bed[0] / img.width - 1))
            y0 = min(y0, max(0.0, box[1] * bed[1] / img.height - 1))
            x1 = max(x1, min(bed[0], box[2] * bed[0] / img.width + 1))
            y1 = max(y1, min(bed[1], box[3] * bed[1] / img.height + 1))
    if x1 - x0 < MIN_MM or y1 - y0 < MIN_MM:
        return None
    return (x0, y0, x1 - x0, y1 - y0)


def find_items(img, min_frac=0.004, dpi=None):
    """Pixel boxes (x0, y0, x1, y1) of the separate items in a scan."""
    return [box for box, _ in _items(img, min_frac, dpi)]


def _items(img, min_frac=0.004, dpi=None):
    """The items in a scan as (box, sheet) pairs. `sheet` is None for an
    item that stands out from the glass by itself, and the paper's outline
    (see _sheets) for a pale one found by the edge of its paper."""
    boxes = _dark_items(img, min_frac)
    found = []
    for sheet in _sheets(img, dpi):
        mine = [b for b in boxes if sheet["holds"]((b[0] + b[2]) / 2,
                                                   (b[1] + b[3]) / 2)]
        if not mine:
            continue                # an edge with nothing on the paper
        boxes = [b for b in boxes if b not in mine]
        xs = [x for x, _ in sheet["corners"]]
        ys = [y for _, y in sheet["corners"]]
        found.append(((max(0, int(min(xs))), max(0, int(min(ys))),
                       min(img.width, int(max(xs)) + 1),
                       min(img.height, int(max(ys)) + 1)), sheet))
    found += [(b, None) for b in boxes]
    band = max(1, img.height // 6)        # reading order: rows, then columns
    found.sort(key=lambda it: (it[0][1] // band, it[0][0]))
    return found


SHEET_PX_MM = 4      # the paper-edge search works at about 100 dpi
SHEET_MARGIN = 12    # mm: how far from its paper's edge an item's print starts
SHEET_CORNER = 30    # mm: the same, when two edges meet at a corner
SHEET_FULL = 0.85    # an item this full of print needs no paper edge
SHEET_DARKEST = 80   # a paper's shadow is faint; a darker line is printed


def _sheets(img, dpi=None):
    """Pale items, found by the edge of their paper.

    A white card or a photo with a pale border on a white lid shows only
    its dark parts: the paper itself looks like the empty glass. What
    gives it away is the thin shadow along the paper's edges. So: look for
    long, thin, straight dark lines that run over empty glass and have
    everything near them on one side. Such a line is an edge of the paper;
    the paper is the rectangle, lying along that line, around the line and
    what lies beside it.

    Returns a list of {"angle": degrees the long edge is turned by,
    "corners": the paper's four corners in pixels of `img`,
    "holds": holds(x, y), is this point on the paper}. Needs OpenCV;
    without it there are no sheets and pale items are found by their dark
    parts only, as before."""
    try:
        import numpy as np
        import cv2
    except ImportError:
        return []
    long_side = max(img.size)
    side = round(long_side * SHEET_PX_MM * 25.4 / dpi) if dpi else 1200
    side = min(long_side, max(400, min(2000, side)))
    im = img.convert("RGB")
    im.thumbnail((side, side))
    a = np.asarray(im)
    h, w = a.shape[:2]
    f = img.width / w
    mm = dpi / 25.4 / f if dpi else max(h, w) / 297.0   # pixels per mm here
    if min(h, w) < 30 * mm:
        return []
    # thin dark lines: darker than what lies on both sides of them
    g = np.ascontiguousarray(a.min(axis=2))
    k = max(5, int(round(1.8 * mm)) | 1)
    hat = cv2.morphologyEx(g, cv2.MORPH_BLACKHAT, cv2.getStructuringElement(
        cv2.MORPH_RECT, (k, k)))
    thin = (hat >= 10).astype(np.uint8) * 255
    edge = max(2, int(round(2.5 * mm)))    # not the shadow of the glass's rim
    thin[:edge] = thin[-edge:] = 0
    thin[:, :edge] = thin[:, -edge:] = 0
    cv2.setRNGSeed(7)                      # the same lines every time
    segs = cv2.HoughLinesP(thin, 1, np.pi / 720, threshold=int(8 * mm),
                           minLineLength=int(25 * mm), maxLineGap=int(3 * mm))
    if segs is None:
        return []
    segs = np.asarray(segs, np.float32).reshape(-1, 4)
    small = _content_mask(img)
    solid = np.asarray(small.resize((w, h), Image.NEAREST)) > 0
    # what stands out from the glass, in pieces as _dark_items sees them
    _, labels = cv2.connectedComponents((np.asarray(small.filter(
        ImageFilter.MaxFilter(5)).resize((w, h), Image.NEAREST)) > 0)
        .astype(np.uint8))
    ys, xs = np.nonzero(solid[::2, ::2])   # every fourth pixel will do
    if not len(xs):
        return []
    xs, ys = xs * 2, ys * 2
    piece = labels[ys, xs]
    xs, ys = xs.astype(np.float32), ys.astype(np.float32)

    lines = []                             # those that run over empty glass
    for x0, y0, x1, y1 in segs:
        length = float(np.hypot(x1 - x0, y1 - y0))
        if (abs(x1 - x0) < length * 0.02 and length > 0.6 * h) or \
                (abs(y1 - y0) < length * 0.02 and length > 0.8 * w):
            continue       # a streak of the sensor, the rim of the glass
        n = max(2, int(length))
        lx = np.clip(np.linspace(x0, x1, n).round().astype(int), 0, w - 1)
        ly = np.clip(np.linspace(y0, y1, n).round().astype(int), 0, h - 1)
        if solid[ly, lx].mean() > 0.3:
            continue                       # a line in a picture or of text
        # the exact line, from the dark pixels along it
        near = np.zeros((h, w), np.uint8)
        cv2.line(near, (int(x0), int(y0)), (int(x1), int(y1)), 255, 5)
        py, px = np.nonzero(near & thin)
        if len(px) < 0.5 * length or hat[py, px].mean() > SHEET_DARKEST:
            continue                       # broken, or printed: too dark
        vx, vy, cx, cy = (float(v) for v in np.ravel(cv2.fitLine(
            np.stack([px, py], 1).astype(np.float32), cv2.DIST_L2, 0, .01,
            .01)))
        lines.append({"len": length, "d": (vx, vy), "at": (cx, cy),
                      "ends": ((float(x0), float(y0)),
                               (float(x1), float(y1)))})
    lines.sort(key=lambda ln: -ln["len"])
    del lines[40:]
    tol, reach, sheets = 1.5 * mm, SHEET_MARGIN * mm, []
    onward_mm = 8 * mm
    for ln in lines:
        (x0, y0), (x1, y1) = ln["ends"]
        if any(s["holds"]((x0 + x1) / 2 * f, (y0 + y1) / 2 * f, 2 * tol * f)
               for s in sheets):
            continue                       # an edge of a paper already found
        (dx, dy), (cx, cy) = ln["d"], ln["at"]

        def frame(x, y, dx=dx, dy=dy, cx=cx, cy=cy):
            # along the line, and away from it
            return ((x - cx) * dx + (y - cy) * dy,
                    -(x - cx) * dy + (y - cy) * dx)
        u, v = frame(xs, ys)
        ua, ub = sorted((frame(x0, y0)[0], frame(x1, y1)[0]))
        beside = (u >= ua - 2 * mm) & (u <= ub + 2 * mm)
        # the paper is on the side where something lies close to the edge
        gaps = [float(side[side > tol].min()) if (side > tol).any()
                else float("inf") for side in (v[beside], -v[beside])]
        # a second edge square to this one, meeting it at a corner, shows
        # which side the paper is on, and that it is a paper: its print
        # may then start further in
        far, corner = None, 3 * mm
        for other in lines:
            ox, oy = other["d"]
            if other is ln or abs(ox * dx + oy * dy) > 0.0523:
                continue
            for i, end in enumerate(other["ends"]):
                eu, ev = frame(*end)
                if abs(ev) <= corner and min(abs(eu - ua),
                                             abs(eu - ub)) <= corner:
                    far = frame(*other["ends"][1 - i])[1]
            if far is not None:
                break
        if far is not None and abs(far) > corner:
            near_by = SHEET_CORNER * mm
            side = 0 if far > 0 else 1
            if gaps[side] > near_by:
                continue
        else:
            near_by = reach
            if min(gaps) > reach or (max(gaps) <= reach
                                     and max(gaps) < 1.5 * min(gaps)):
                continue                   # nothing beside it, or both sides
            side = 0 if gaps[0] <= gaps[1] else 1
        if side:
            dx, dy = -dx, -dy
            u, v, ua, ub = -u, -v, -ub, -ua
            frame = (lambda x, y, dx=dx, dy=dy, cx=cx, cy=cy:
                     ((x - cx) * dx + (y - cy) * dy,
                      -(x - cx) * dy + (y - cy) * dx))
        on = np.isin(piece, np.unique(piece[beside & (v >= -tol)
                                            & (v <= near_by)]))
        if on.sum() * 4 < (5 * mm) ** 2 or v[on].min() < -tol:
            continue                 # it runs through a thing: not an edge
        box = [min(ua, float(u[on].min())), 0.0,
               max(ub, float(u[on].max())), float(v[on].max())]
        # the other edges that go with it: same direction or square to it
        edges = [(True, (ua + ub) / 2, 0.0)]
        for other in lines:
            if other is ln:
                continue
            ox, oy = other["d"]
            cos = abs(ox * dx + oy * dy)
            if 0.0523 < cos < 0.9986:      # more than 3 degrees off either
                continue
            (au, av), (bu, bv) = (frame(*end) for end in other["ends"])
            if min(av, bv) < -tol or not any(
                    box[0] - reach <= pu <= box[2] + reach
                    and pv <= box[3] + reach
                    for pu, pv in ((au, av), (bu, bv))):
                continue                   # not on this paper
            box = [min(box[0], au, bu), 0.0, max(box[2], au, bu),
                   max(box[3], av, bv)]
            edges.append((cos >= 0.9986, (au + bu) / 2, (av + bv) / 2))
        # what else lies on the paper: inside it, or, where the far edge
        # did not show, a little further on between the same two sides
        rest = {int(lab): (piece == lab) for lab in np.unique(piece[~on])}
        far_edge = any(along and vm > tol for along, um, vm in edges)
        more = True
        while more:
            more = False
            for lab, mine in list(rest.items()):
                lo, hi = float(u[mine].min()), float(u[mine].max())
                top, low = float(v[mine].min()), float(v[mine].max())
                inside = box[0] <= u[mine].mean() <= box[2] \
                    and 0 <= v[mine].mean() <= box[3]
                onward = not far_edge and lo >= box[0] - tol \
                    and hi <= box[2] + tol and -tol <= top <= box[3] + onward_mm
                if inside or onward:
                    box = [min(box[0], lo), box[1], max(box[2], hi),
                           max(box[3], low)]
                    del rest[lab]
                    more = True
        # a side with an edge on it is cut just inside the shadow; one
        # without (the edge did not show there) gets a little room
        room = [1.5 * mm] * 4
        for along, um, vm in edges:
            for i, (value, limit) in enumerate(
                    ((um, box[0]), (vm, box[1]), (um, box[2]), (vm, box[3]))):
                if along == (i % 2 == 1) and abs(value - limit) <= tol:
                    room[i] = -0.4 * mm
        box = [box[0] - room[0], box[1] - room[1],
               box[2] + room[2], box[3] + room[3]]
        if box[2] - box[0] < 10 * mm or box[3] - box[1] < 10 * mm:
            continue
        dark = ((u >= box[0]) & (u <= box[2]) & (v >= box[1])
                & (v <= box[3])).sum() * 4
        size = (box[2] - box[0]) * (box[3] - box[1])
        if dark >= SHEET_FULL * size or size > 0.9 * w * h:
            continue           # it stands out by itself: found as before

        def place(uu, vv, dx=dx, dy=dy, cx=cx, cy=cy):
            return ((cx + uu * dx - vv * dy) * f, (cy + uu * dy + vv * dx) * f)

        def holds(x, y, grow=0.0, box=tuple(box), frame=frame):
            uu, vv = frame(x / f, y / f)
            g_ = grow / f
            return box[0] - g_ <= uu <= box[2] + g_ \
                and box[1] - g_ <= vv <= box[3] + g_
        sheets.append({
            "angle": math.degrees(math.atan2(dy, dx)),
            "corners": [place(box[0], box[1]), place(box[2], box[1]),
                        place(box[2], box[3]), place(box[0], box[3])],
            "holds": holds})
    return sheets


def _cut_sheet(img, sheet):
    """The paper of a sheet (see _sheets), cut out and made level."""
    turn = (sheet["angle"] + 45) % 90 - 45       # the smaller turn
    xs = [x for x, _ in sheet["corners"]]
    ys = [y for _, y in sheet["corners"]]
    x0, y0 = max(0, int(min(xs)) - 2), max(0, int(min(ys)) - 2)
    part = img.crop((x0, y0, min(img.width, int(max(xs)) + 3),
                     min(img.height, int(max(ys)) + 3)))
    if abs(turn) < 0.05:
        level, pts = part, [(x - x0, y - y0) for x, y in sheet["corners"]]
    else:
        level = rotate_fine(part, turn, expand=True)
        c, s = math.cos(math.radians(turn)), math.sin(math.radians(turn))
        pts = [(level.width / 2 + (x - x0 - part.width / 2) * c
                + (y - y0 - part.height / 2) * s,
                level.height / 2 - (x - x0 - part.width / 2) * s
                + (y - y0 - part.height / 2) * c) for x, y in sheet["corners"]]
    box = (max(0, round(min(x for x, _ in pts))),
           max(0, round(min(y for _, y in pts))),
           min(level.width, round(max(x for x, _ in pts))),
           min(level.height, round(max(y for _, y in pts))))
    if box[2] - box[0] < 16 or box[3] - box[1] < 16:
        return part
    return level.crop(box)


def _dark_items(img, min_frac=0.004):
    """Boxes of the items that stand out from the empty glass."""
    mask = _content_mask(img).filter(ImageFilter.MaxFilter(5))  # close gaps
    w, h = mask.size
    px = mask.load()
    parent = [0]

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    labels = [[0] * w for _ in range(h)]
    for y in range(h):                    # two-pass connected components
        row, up = labels[y], labels[y - 1] if y else None
        for x in range(w):
            if not px[x, y]:
                continue
            l = row[x - 1] if x else 0
            u = up[x] if up else 0
            if l and u:
                a, b = find(l), find(u)
                if a != b:
                    parent[max(a, b)] = min(a, b)
                row[x] = min(a, b)
            elif l or u:
                row[x] = l or u
            else:
                parent.append(len(parent))
                row[x] = len(parent) - 1
    boxes = {}
    for y in range(h):
        for x, lab in enumerate(labels[y]):
            if lab:
                r = find(lab)
                b = boxes.get(r)
                if b is None:
                    boxes[r] = [x, y, x, y]
                else:
                    if x < b[0]:
                        b[0] = x
                    if x > b[2]:
                        b[2] = x
                    b[3] = y
    fx, fy = img.width / w, img.height / h
    found = []
    for x0, y0, x1, y1 in boxes.values():
        bw, bh = x1 - x0 + 1, y1 - y0 + 1
        if bw * bh < w * h * min_frac or min(bw, bh) < 8:
            continue                      # specks and dust
        found.append((max(0, round((x0 + 1) * fx)), max(0, round((y0 + 1) * fy)),
                      min(img.width, round(x1 * fx)),
                      min(img.height, round(y1 * fy))))
    return [b for b in found if not any(
        o is not b and o[0] <= b[0] and o[1] <= b[1] and o[2] >= b[2]
        and o[3] >= b[3] for o in found)]


SMALL_TILT = 8.0     # up to here the picture's own lines give the angle


def _levelness(e):
    """score(angle) for an edge picture: high when, turned by that angle,
    its lines run along the rows and columns."""
    def score(angle):
        r = e.rotate(angle, resample=Image.BILINEAR) if angle else e
        total = 0.0
        for size in ((1, r.height), (r.width, 1)):   # row and column profile
            prof = list(r.resize(size, Image.BOX).tobytes())   # mode L
            total += sum((a - b) ** 2 for a, b in zip(prof, prof[1:]))
        return total
    return score


def deskew_angle(img, limit=45.0):
    """Angle in degrees that makes the item's edges or text lines level
    (img.rotate(angle) is then straight); 0 when it already is.

    A small tilt is read from the lines in the picture itself (text lines,
    the item's edges). A large one, such as a photo laid down askew, is
    read from the item's outline against the empty glass only: what is
    inside a photo has lines at any angle and would mislead."""
    g = img.convert("L")
    g.thumbnail((420, 420))
    e = g.filter(ImageFilter.FIND_EDGES)
    e = e.crop((3, 3, e.width - 3, e.height - 3))
    score = _levelness(e)

    def finest(centre, reach, best, best_s):
        for i in range(-reach, reach + 1):
            a = round(centre + i / 10, 1)
            sc = score(a)
            if sc > best_s:
                best, best_s = a, sc
        return best, best_s

    if limit > SMALL_TILT:                 # the outline of the item
        mask = _content_mask(img, 420)
        share = mask.histogram()[255] / (mask.width * mask.height)
        if 0.03 < share < 0.9:
            me = mask.filter(ImageFilter.FIND_EDGES)
            outline = _levelness(me.crop((3, 3, me.width - 3, me.height - 3)))
            flat = outline(0)
            top, top_s = 0, flat
            for a in range(-int(limit), int(limit) + 1):
                sc = outline(a) if a else flat
                if sc > top_s:
                    top, top_s = a, sc
            if abs(top) > SMALL_TILT and top_s >= flat * 1.3:
                return finest(top, 15, float(top), score(top))[0]

    base = score(0)
    best, best_s = 0.0, base
    steps = int(min(limit, SMALL_TILT))
    for a in [i for i in range(-steps, steps + 1) if i]:
        sc = score(a)
        if sc > best_s:
            best, best_s = float(a), sc
    best, best_s = finest(best, 9, best, best_s)
    if best_s < base * 1.08:              # not clearly better: leave alone
        return 0.0
    return best


def rotate_fine(img, angle, expand=False):
    """Turn a picture by a few degrees. The picture keeps its size and
    loses its corners, unless `expand`: then it grows to keep everything."""
    if not angle:
        return img
    if img.mode not in ("L", "RGB"):
        img = img.convert("L" if img.mode == "1" else "RGB")
    return img.rotate(angle, resample=Image.BICUBIC, expand=expand,
                      fillcolor=_background(img))


def straighten(img):
    """The picture made level: (picture, angle it was turned by). A small
    tilt keeps the page size; a large one (an item laid down askew) keeps
    the whole item instead and the picture grows."""
    angle = deskew_angle(img)
    return rotate_fine(img, angle, expand=abs(angle) > SMALL_TILT), angle


def crop_to_content(img):
    """Trim the empty glass around an item."""
    mask = _content_mask(img)
    bb = mask.crop((1, 1, mask.width - 1, mask.height - 1)).getbbox()
    if not bb:
        return img
    fx, fy = img.width / mask.width, img.height / mask.height
    box = (max(0, round((bb[0] + 1) * fx)), max(0, round((bb[1] + 1) * fy)),
           min(img.width, round((bb[2] + 1) * fx)),
           min(img.height, round((bb[3] + 1) * fy)))
    if box[2] - box[0] < 16 or box[3] - box[1] < 16:
        return img
    return img.crop(box)


def split_items(img, straighten=True, dpi=None):
    """Cut a scan into its separate items, each levelled and trimmed.
    `dpi` (the scan's resolution) makes the search for pale items exact."""
    out = []
    for box, sheet in _items(img, dpi=dpi):
        if sheet and straighten:           # a pale item: its paper, level
            out.append(_cut_sheet(img, sheet))
            continue
        item = img.crop(box)
        if straighten and not sheet:
            angle = deskew_angle(item)
            if angle:
                item = crop_to_content(rotate_fine(item, angle, expand=True))
        out.append(item)
    return out or [img]


FRAME_PX_MM = 8      # the search for frames works at about 200 dpi
FRAME_GAP = 1.0      # mm of bare paper that parts two frames
FRAME_MIN = 12.0     # mm: anything narrower is a caption, not a frame
FRAME_JOIN = 5.0     # mm: a caption this close to a drawing stays with it
FRAME_BARE = 0.012   # share of a gap that dust and specks may cover
FRAME_ROOM = 0.5     # mm of paper kept around each frame
FRAME_TINT = 32      # gray levels the bare paper may vary by (a colour cast)
FRAME_MAX = 40       # more pieces than this is a page of text, not frames


def find_frames(img, dpi=None):
    """Pixel boxes (x0, y0, x1, y1) of the separate pictures printed on one
    item, such as the photos on a photo-booth strip or a sheet of passport
    photos; [] when the item is not made of two or more.

    Frames are parted by bands of bare paper that run right across: the
    item is cut at its widest band, and each piece again, until a piece
    has no band left. A narrow piece (a caption) stays with a drawing next
    to it, and is left out beside a solid picture such as a photo. The
    item should lie level: see split_items()."""
    px_mm = (dpi or 300) / 25.4
    side = max(64, round(max(img.size) * min(1.0, FRAME_PX_MM / px_mm)))
    im = img.convert("RGB")
    im.thumbnail((side, side))
    im = im.filter(ImageFilter.MedianFilter(3))
    px = im.width / img.width * px_mm            # mask pixels per mm
    edge = max(1, round(px))                     # the paper's own edge
    if min(im.size) < 6 * edge:
        return []
    # The paper's colour: what most of the item's rim has. The pictures may
    # reach close to the rim, so the most uniform edge will not do here.
    w, h = im.size
    rim = [0] * 768
    for box in ((0, 0, w, 2 * edge), (0, h - 2 * edge, w, h),
                (0, 2 * edge, 2 * edge, h - 2 * edge),
                (w - 2 * edge, 2 * edge, w, h - 2 * edge)):
        rim = [a + b for a, b in zip(rim, im.crop(box).histogram())]
    mask = None
    for c, band in enumerate(im.split()):
        hist, acc, paper = rim[c * 256:c * 256 + 256], 0, 255
        for paper, n in enumerate(hist):
            acc += n
            if acc * 2 >= sum(hist):
                break
        m = band.point(lambda v, p=paper: 0 if abs(v - p) <= FRAME_TINT
                       else 255)
        mask = m if mask is None else ImageChops.lighter(mask, m)
    mask = mask.filter(ImageFilter.MedianFilter(5))          # drop specks
    clear = Image.new("L", mask.size, 0)
    clear.paste(mask.crop((edge, edge, mask.width - edge,
                           mask.height - edge)), (edge, edge))
    mask = clear
    gap, small, join = max(2, round(FRAME_GAP * px)), FRAME_MIN * px, \
        FRAME_JOIN * px

    def runs(part, axis):
        """Stretches of print along an axis, parted by bare bands."""
        size = (part.width, 1) if axis == 0 else (1, part.height)
        prof = part.resize(size, Image.BOX).tobytes()
        found, start, bare = [], None, 0
        for i, v in enumerate(prof):
            if v > 255 * FRAME_BARE:
                if start is None:
                    start = i
                elif bare >= gap:
                    found.append((start, i - bare))
                    start = i
                bare = 0
            elif start is not None:
                bare += 1
        if start is not None:
            found.append((start, len(prof) - bare))
        return found

    def trimmed(box):
        bb = mask.crop(box).getbbox()
        return bb and (box[0] + bb[0], box[1] + bb[1],
                       box[0] + bb[2], box[1] + bb[3])

    def solid(box):
        part = mask.crop(box)
        return part.histogram()[255] >= SHEET_FULL * part.width * part.height

    def cut(box, depth):
        box = trimmed(box)
        if not box:
            return []
        if depth > 5:
            return [box]
        best = None
        for axis in (0, 1):
            r = runs(mask.crop(box), axis)
            if len(r) > 1:
                widest = max(b[0] - a[1] for a, b in zip(r, r[1:]))
                if best is None or widest > best[0]:
                    best = (widest, axis, r)
        if best is None:
            return [box]
        _, axis, r = best

        def of(a, b):
            return trimmed((box[0] + a, box[1], box[0] + b, box[3]) if axis == 0
                           else (box[0], box[1] + a, box[2], box[1] + b))
        pieces = [[a, b, solid(of(a, b))] for a, b in r]
        while True:                    # captions join the nearest drawing
            best = None
            for i, (a, b, _) in enumerate(pieces):
                if b - a >= small:
                    continue
                for j in (i - 1, i + 1):
                    if 0 <= j < len(pieces) and not pieces[j][2]:
                        d = a - pieces[j][1] if j < i else pieces[j][0] - b
                        if d <= join and (best is None or d < best[0]):
                            best = (d, min(i, j))
            if best is None:
                break
            i = best[1]
            pieces[i:i + 2] = [[pieces[i][0], pieces[i + 1][1], False]]
        pieces = [p for p in pieces if p[1] - p[0] >= small]
        out = []
        for a, b, _ in pieces:
            out += cut(of(a, b), depth + 1)
        return out

    boxes = cut((0, 0) + mask.size, 0)
    if not 2 <= len(boxes) <= FRAME_MAX:
        return []
    fx, fy = img.width / mask.width, img.height / mask.height
    room = FRAME_ROOM * px
    return [(max(0, round((x0 - room) * fx)), max(0, round((y0 - room) * fy)),
             min(img.width, round((x1 + room) * fx)),
             min(img.height, round((y1 + room) * fy)))
            for x0, y0, x1, y1 in boxes]


def split_frames(img, dpi=None):
    """Cut one item into the separate pictures printed on it (see
    find_frames); [img] when it is one picture."""
    return [img.crop(box) for box in find_frames(img, dpi)] or [img]


def apply_adjust(img, adj, bw=False):
    """Apply the per-page adjustments (see ADJ_DEFAULT) to a gray/RGB image."""
    if img.mode not in ("L", "RGB"):
        img = img.convert("L" if img.mode == "1" else "RGB")
    img = rotate_fine(img, adj.get("angle", 0))
    if adj.get("invert"):                  # negative colours
        img = ImageOps.invert(img)
    if img.mode == "RGB" and (adj.get("restore") or adj.get("warmth")
                              or adj.get("tint") or adj.get("balance")):
        try:                               # needs numpy
            import repair
            img = repair.colour(img, adj.get("restore"), adj.get("warmth", 0),
                                adj.get("tint", 0), adj.get("balance"))
        except ImportError:
            pass
    if adj.get("auto"):
        img = ImageOps.autocontrast(img, cutoff=(0.5, 0.5), preserve_tone=True)
    v = adj.get("brightness", 0)
    if v:
        img = ImageEnhance.Brightness(img).enhance(1 + v / 100 * 0.6)
    v = adj.get("contrast", 0)
    if v:
        img = ImageEnhance.Contrast(img).enhance(1 + v / 100 * 0.8)
    v = adj.get("saturation", 0)
    if v and img.mode == "RGB":
        img = ImageEnhance.Color(img).enhance(1 + v / 100)
    v = adj.get("sharpen", 0)
    if v:
        img = img.filter(ImageFilter.UnsharpMask(radius=2, percent=int(v * 2.5),
                                                 threshold=2))
    if bw:
        t = adj.get("threshold", BW_THRESHOLD)
        img = img.convert("L").point(lambda p: 255 if p >= t else 0, "1")
    return img


def run_gui(demo=False):
    import canoscan_gui
    canoscan_gui.run(demo=demo)


# ---------------------------------------------------------------- CLI ----

def about() -> str:
    """What this copy of the app is made of, and whether each part works."""
    import app_paths
    lines = [f"CanoScan, {'packaged (CanoScan.exe)' if app_paths.FROZEN else 'run from source'}",
             f"  program files: {app_paths.BUNDLE}",
             f"  settings, logs, AI model: {app_paths.DATA_DIR}",
             f"  Python {sys.version.split()[0]}, Pillow {Image.__version__}"]
    try:
        import numpy
        lines.append(f"  numpy {numpy.__version__}")
    except ImportError:
        lines.append("  numpy: missing (no stitching, no repairs)")
    try:
        import cv2
        lines.append(f"  OpenCV {cv2.__version__}")
    except ImportError:
        cv2 = None
        lines.append("  OpenCV: missing (no object removal, no punch holes)")
    lines.append("  scanner driver (scanimage): "
                 + ("found" if driver_installed() else f"missing, {SCANIMAGE}"))
    if cv2 is not None:
        import repair
        if not repair.ai_ready():
            lines.append("  AI model: not downloaded (tick \"Fill the gap with "
                         "AI\" on the Repair tab)")
        else:
            try:
                t0 = time.time()
                box, patch = repair.remove_object(
                    demo_scan(dpi=75), [(300, 200), (330, 220)], 30, ai=True)
                lines.append(f"  AI model: works (loaded and tried in "
                             f"{time.time() - t0:.0f} s)")
            except Exception as e:
                lines.append(f"  AI model: FAILED, {e}")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description="Scan with a CanoScan LiDE.")
    ap.add_argument("--out", help="output file (.png or .pdf); omit for GUI")
    ap.add_argument("--scanner", default="auto",
                    choices=["auto"] + list(MODELS),
                    help="which scanner (default: the one plugged in)")
    ap.add_argument("--address", default="", metavar="HOST:PORT",
                    help="the scanner in the network (AirSane, eSCL) at this "
                         "address, e.g. 192.168.1.50:8090; without it "
                         "--scanner airsane takes the one that announces "
                         "itself")
    ap.add_argument("--find", action="store_true",
                    help="show the supported scanners plugged in now, and "
                         "the scanners shared in the network")
    ap.add_argument("--dpi", type=int, default=300, choices=DPIS)
    ap.add_argument("--mode", default="color",
                    choices=["color", "gray", "lineart"])
    ap.add_argument("--paper", default="A4", choices=list(PAPER))
    ap.add_argument("--area", metavar="L,T,W,H",
                    help="scan area in mm (overrides --paper)")
    ap.add_argument("--autocrop", action="store_true",
                    help="crop each page to what lies on the glass")
    ap.add_argument("--split", action="store_true",
                    help="save each item found on the glass as its own page")
    ap.add_argument("--straighten", action="store_true",
                    help="level pages that were laid down crooked")
    ap.add_argument("--frames", action="store_true",
                    help="each item is a strip or sheet of pictures (a "
                         "photo-booth strip, passport photos): save each "
                         "picture as its own page")
    ap.add_argument("--book", action="store_true",
                    help="each scan is an open book: cut it at the binding "
                         "into two pages (use --pages for more spreads)")
    ap.add_argument("--id-card", action="store_true",
                    help="scan a card's two sides (prompts in between) and "
                         "put both on one page; the card goes near the top "
                         "of the glass")
    ap.add_argument("--pages", type=int, default=1,
                    help="number of pages (prompts between pages)")
    ap.add_argument("--stitch", action="store_true",
                    help="join the pages, overlapping scans of one large "
                         "original, into a single picture (use with --pages)")
    ap.add_argument("--negative", action="store_true",
                    help="invert the colours")
    ap.add_argument("--fix-colour", action="store_true",
                    help="restore a faded or red-tinted photo")
    ap.add_argument("--dust", type=int, nargs="?", const=50, default=None,
                    metavar="0-100",
                    help="remove dust specks and scratches (strength, "
                         "50 if not given)")
    ap.add_argument("--depth", type=int, default=8, choices=[8, 16],
                    help="16: keep the scanner's full depth; each page is "
                         "then saved as it came, as a 16-bit TIFF (or PNG, "
                         "if --out ends in .png)")
    ap.add_argument("--source", default="",
                    help="what to scan from, as the driver names it, e.g. "
                         "\"Transparency Adapter\" for film")
    ap.add_argument("--filter", default="", choices=["", "red", "green",
                                                    "blue"],
                    help="drop-out colour for gray and lineart scans: ink "
                         "of this colour disappears")
    ap.add_argument("--brightness", type=int, default=0, metavar="-100..100",
                    help="brightness, done by the scanner's driver")
    ap.add_argument("--contrast", type=int, default=0, metavar="-100..100",
                    help="contrast, done by the scanner's driver")
    ap.add_argument("--gamma", type=float, default=1.0,
                    help="gamma, done by the scanner's driver (over 1 "
                         "brightens the midtones)")
    ap.add_argument("--bw-threshold", type=int, default=None, metavar="0..100",
                    help="lineart: let the scanner itself decide black or "
                         "white, at this level in percent")
    ap.add_argument("--icc", default="",
                    help="colour profile to put into the files: srgb, or an "
                         ".icc file")
    ap.add_argument("--icc-convert", action="store_true",
                    help="with --icc FILE: translate the colours from that "
                         "profile to sRGB")
    ap.add_argument("--high-dpi", action="store_true",
                    help="allow 2400 and 4800 dpi where the scanner has "
                         "them (small areas only)")
    ap.add_argument("--list", action="store_true", help="list scanners")
    ap.add_argument("--about", action="store_true",
                    help="show what this copy of the app is made of and "
                         "whether each part works")
    ap.add_argument("--demo", action="store_true",
                    help="use a simulated scanner")
    ap.add_argument("--debug", action="store_true",
                    help="write a full driver trace per scan into Log/")
    a = ap.parse_args()
    if a.about:
        print(about())
        return
    if a.debug:
        global DEBUG
        DEBUG = True
        os.environ["CANOSCAN_DEBUG"] = "1"

    if a.find:
        found = find_scanners()
        for m, ok in found:
            print(f"{m.name}: " + ("ready" if ok else
                                   "no driver on this USB port yet"))
        if not found:
            print("No supported scanner is connected.")
        shared = escl.discover()
        for f in shared:
            print(f"In the network: {f['name']}"
                  + (f" on {f['host']}" if f["host"] else "")
                  + f", {f['url']}")
        if not shared:
            print("No scanner announces itself in the network.")
        return
    if a.list:
        print(list_devices())
        return
    if not a.out:
        run_gui(demo=a.demo)
        return
    if a.area:
        area = tuple(float(v) for v in a.area.split(","))
        if len(area) != 4:
            ap.error("--area needs four numbers: L,T,W,H")
    else:
        area = (0, 0) + PAPER[a.paper]
    mode = {"color": "Color", "gray": "Gray", "lineart": "Lineart"}[a.mode]
    backend = demo_scan if a.demo else scan
    allow_high_dpi(a.high_dpi)
    problem = set_icc(a.icc, a.icc_convert)
    if problem:
        ap.error(problem)
    extra = {"depth": a.depth, "source": a.source,
             "filter": a.filter.capitalize(), "brightness": a.brightness,
             "contrast": a.contrast, "gamma": a.gamma,
             "native_bw": a.bw_threshold is not None,
             "threshold": 50 if a.bw_threshold is None else a.bw_threshold}
    if (a.split or a.autocrop or a.straighten or a.stitch or a.book
            or a.id_card or a.frames) and mode == "Lineart":
        ap.error("--split, --frames, --autocrop, --straighten, --stitch, "
                 "--book and --id-card need --mode color or gray")
    if a.book and (a.split or a.stitch or a.id_card or a.frames):
        ap.error("--book does not go with --split, --frames, --stitch or "
                 "--id-card")
    if a.id_card and (a.split or a.stitch or a.pages > 1 or a.depth == 16
                      or a.frames):
        ap.error("--id-card is one page of its own: it does not go with "
                 "--split, --frames, --stitch, --pages or --depth 16")
    if a.frames and a.stitch:
        ap.error("--frames does not go with --stitch")
    if a.stitch and a.pages < 2:
        ap.error("--stitch needs --pages 2 or more: one scan per part")
    if a.address and a.scanner not in ("auto", NETWORK):
        ap.error(f"--address goes with --scanner {NETWORK}")
    if a.address and not a.demo:
        model = MODELS[NETWORK]
        if not connect_network(model, a.address):
            raise ScanError(f"No scanner answered at "
                            f"{escl.normal_url(a.address)}.")
    else:
        model = DEFAULT_MODEL if a.demo and a.scanner == "auto" \
            else pick_scanner(a.scanner)
    if a.demo:
        model.options = DEMO_OPTIONS
    if a.depth == 16 and (a.split or a.autocrop or a.straighten or a.stitch
                          or a.frames or a.negative or a.dust is not None
                          or a.fix_colour):
        ap.error("--depth 16 saves the scan as it came; it does not go "
                 "with the options that change the picture")
    if a.source:
        if not a.demo and model.options is None:
            read_caps(model)
        if a.source not in sources(model):
            ap.error(f"the {model.name} scans from: "
                     + (", ".join(sources(model)) or "its glass only"))
        if not use_source(model, a.source, a.demo):
            raise ScanError(f"The driver did not say which area "
                            f"'{a.source}' covers.")
        if not a.area:                 # the whole film window, not a paper
            area = (0, 0) + model.bed
    pages = []
    if a.id_card:
        import book
        strip = (0.0, 0.0, model.bed[0], min(130.0, model.bed[1]))
        sides = []
        for n in (1, 2):
            if n == 2:
                input("Turn the card over, put it back in the same place "
                      "and press Enter...")
            img = backend(mode, a.dpi, strip, lambda v: print(
                f"\rside {n}: {v:5.1f}%", end="", flush=True), model=model,
                extra=extra)
            print()
            sides.append(book.card_item(img, a.dpi))
        pages.append((book.id_page(sides[0], sides[1], a.dpi,
                                   (min(210.0, model.bed[0]), 297.0)), a.dpi))
    for n in range(1, 0 if a.id_card else a.pages + 1):
        if n > 1:
            input(f"Place page {n} on the scanner and press Enter...")
        img = backend(mode, a.dpi, area, lambda v: print(
            f"\rpage {n}: {v:5.1f}%", end="", flush=True), model=model,
            extra=extra)
        print()
        if a.depth == 16:              # the full data, as it came
            if getattr(img, "deep", None) is None:
                sys.exit(f"error: the {model.name}'s driver has no 16-bit "
                         "depth")
            out = Path(a.out)
            if a.pages > 1:
                out = out.with_name(f"{out.stem}_{n}{out.suffix}")
            print("saved", save_deep(img.deep, a.dpi, out))
            continue
        if a.book:
            import book
            if a.straighten:
                img = straighten(img)[0]
            halves, sideways, found = book.split_book(img)
            turn = book.upright(halves, sideways)
            print("binding " + ("found" if found else
                                "not found: cut in the middle")
                  + ("" if turn is not None else
                     "; no text says which way is up"))
            items = book.arrange(
                halves, (90 if sideways else 0) if turn is None else turn)
        elif a.split:
            items = split_items(img, a.straighten, a.dpi)
        else:
            if a.straighten:
                img = straighten(img)[0]
            items = [crop_to_content(img) if a.autocrop else img]
        if a.frames:
            whole = len(items)
            items = [f for i in items for f in split_frames(i, a.dpi)]
            print(f"pictures: {len(items)}" if len(items) > whole else
                  "no separate pictures showed: kept whole")
        pages.extend((item, a.dpi) for item in items)
    if a.stitch:
        import stitch
        try:
            print("stitching...")
            pages = [(stitch.stitch([p for p, _ in pages], report=print),
                      a.dpi)]
        except stitch.StitchError as e:
            raise ScanError(str(e))
    if a.negative:
        pages = [(ImageOps.invert(p.convert("L" if p.mode == "1" else p.mode)),
                  d) for p, d in pages]
    if a.dust is not None or a.fix_colour:
        import repair
        fixed = []
        for p, d in pages:
            if p.mode not in ("L", "RGB"):
                p = p.convert("L" if p.mode == "1" else "RGB")
            if a.dust is not None:
                p, n = repair.remove_dust(p, a.dust, d)
                print(f"dust and scratches: {n} pixels repaired")
            if a.fix_colour:
                p = repair.colour(p, restore=True)
            fixed.append((p, d))
        pages = fixed
    if a.depth == 16:
        return
    for f in save_pages(pages, a.out):
        print("saved", f)


if __name__ == "__main__":
    try:
        main()
    except ScanError as e:
        sys.exit(f"error: {e}")
