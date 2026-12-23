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
DPIS = [75, 100, 150, 200, 300, 600, 1200]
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
        self.hwid = scanner_models.hwid(product_id)
        self.tested = key in scanner_models.TESTED
        self.bed = (BED_W, BED_H)            # glass size, mm
        self.dpis = [75, 150, 300, 600, 1200]
        self.known = False     # True once bed and dpis are the driver's own
        self.errors = ()       # driver messages that mean "scanner was lost"

    def nearest_dpi(self, dpi):
        return min((d for d in self.dpis if d >= dpi), default=self.dpis[-1])


MODELS = {row[0]: Scanner(*row) for row in scanner_models.SCANNERS}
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
            if m and not m.known and c["dpis"]:
                m.bed = (float(c["bed"][0]), float(c["bed"][1]))
                m.dpis, m.known = [int(d) for d in c["dpis"]], True
        except (KeyError, TypeError, ValueError, IndexError):
            pass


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
    raise ScanError(NOT_FOUND)


def read_caps(model) -> bool:
    """Ask the driver for this scanner's glass size and resolutions, and
    remember them (sane/home/caps.json). The scanner must be connected.
    Returns False, leaving the defaults, if the driver's answer is unclear."""
    if not driver_installed():
        return False
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    _wait_home()               # the scanner is busy until then
    r = subprocess.run([str(SCANIMAGE), "-d", model.backend, "-A"], env=_env(),
                       capture_output=True, text=True, cwd=str(LOG_DIR),
                       creationflags=NO_WINDOW, timeout=180)
    out = r.stdout + r.stderr
    res = re.search(r"--resolution\s+(\S+?)dpi", out)
    wide = re.search(r"^\s*-x\s+[\d.]+\.\.([\d.]+)mm", out, re.M)
    high = re.search(r"^\s*-y\s+[\d.]+\.\.([\d.]+)mm", out, re.M)
    if not (res and wide and high):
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
    # round down to 0.1 mm so the app never asks for more than the glass
    model.bed = tuple(int(float(m.group(1)) * 10) / 10 for m in (wide, high))
    model.dpis, model.known = dpis, True
    _log(f"{model.name}: glass {model.bed[0]} x {model.bed[1]} mm, "
         f"{dpis} dpi (from the driver)")
    try:
        saved = json.loads(CAPS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    saved[model.key] = {"bed": list(model.bed), "dpis": dpis}
    try:
        CAPS_FILE.write_text(json.dumps(saved, indent=1), encoding="utf-8")
    except OSError:
        pass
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

    def begin(self, width, height, channels):
        self.width, self.height, self.rowbytes = width, height, width * channels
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
        strip = Image.frombuffer(self.mode, (self.width, n),
                                 bytes(self.pending[:n * self.rowbytes]),
                                 "raw", self.mode, 0, 1)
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
                    m = _PNM_HEAD.match(f.read(512))
                if m:
                    if m.group(4) != b"255":
                        return
                    need = m.end() + int(m.group(2)) * int(m.group(3)) * (
                        3 if m.group(1) == b"6" else 1)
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
                m = _PNM_HEAD.match(head)
                if not m:
                    if len(head) > 4096:
                        return                  # not a picture we can follow
                    data = b""
                elif m.group(4) != b"255":
                    return
                else:
                    view.begin(int(m.group(2)), int(m.group(3)),
                               3 if m.group(1) == b"6" else 1)
                    data = head[m.end():]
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


def scan(mode="Color", dpi=300, area=None, progress=None,
         model=None, cancel=None, live=None, wait_home=False) -> Image.Image:
    """Scan `area` = (left, top, width, height) in mm; returns a PIL image.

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
    if not driver_installed():
        raise ScanError(f"Scanner driver not found:\n{SCANIMAGE}")
    model = model or pick_scanner()
    try:                       # connected, but no WinUSB driver on this port?
        if dict(find_scanners()).get(model) is False:
            raise ScanError(NO_DRIVER.format(name=model.name))
    except OSError:
        pass
    if not model.known:
        read_caps(model)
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
        sane_mode = "Gray"
    (l, t, w, h), crop = _scan_area(area or (0, 0) + model.bed, dpi,
                                    3 if sane_mode == "Color" else 1,
                                    model.bed)
    _wait_home(cancel)
    fd, tmp = tempfile.mkstemp(prefix="canoscan-", suffix=".pnm")
    os.close(fd)
    # "-d plustek" = the first scanner that driver finds. The full device
    # name would go stale: its USB address changes when the scanner re-attaches.
    cmd = [str(SCANIMAGE), "-d", model.backend, "--format=pnm", "-p",
           "--mode", sane_mode, "--resolution", str(dpi),
           "-l", f"{l:.1f}", "-t", f"{t:.1f}", "-x", f"{w:.1f}", "-y", f"{h:.1f}"]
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
    if model.backend in SPOOLING:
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
        with open(tmp, "rb") as f:
            img = Image.open(f)
            img.load()                  # reads everything into memory
        if spool and img.size != spool[:2]:
            _log(f"note: expected {spool[0]}x{spool[1]} px from the spool "
                 f"file, the scan is {img.width}x{img.height}")
        if crop:
            img = img.crop(crop)
        if bw:
            img = img.convert("L").point(
                lambda v: 255 if v >= BW_THRESHOLD else 0, "1")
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


def demo_scan(mode="Color", dpi=300, area=None, progress=None,
              model=None, cancel=None, live=None) -> Image.Image:
    """Simulated scanner: a photo lying on the glass. For trying the GUI."""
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
    if mode == "Gray":
        return img.convert("L")
    if mode in ("Lineart", "Black & white"):
        return img.convert("L").point(lambda v: 255 if v > 128 else 0, "1")
    return img


def save_pages(pages, path):
    """pages: list of (image, dpi). PDF and TIFF hold every page in one file;
    PNG and JPEG get one file per page (name_1, name_2, ...)."""
    path = Path(path)
    ext = path.suffix.lower()
    if ext == ".pdf":
        # One page at a time, so each keeps its own dpi and compression:
        # black & white pages are stored losslessly (JPEG quality does not
        # apply to them), colour and gray pages as high-quality JPEG.
        for n, (im, d) in enumerate(pages):
            if im.mode not in ("1", "L", "RGB"):
                im = im.convert("RGB")
            opts = {} if im.mode == "1" else {"quality": 90}
            im.save(path, "PDF", resolution=float(d), append=n > 0, **opts)
        return [path]
    if ext in (".tif", ".tiff"):
        # copies: Pillow trips over save options left on an image by an
        # earlier save in another format
        ims = [im.copy() for im, _ in pages]
        d = pages[0][1]
        comp = "group4" if all(im.mode == "1" for im in ims) else "tiff_lzw"
        ims[0].save(path, "TIFF", save_all=True, append_images=ims[1:],
                    dpi=(d, d), compression=comp)
        return [path]
    if ext not in (".png", ".jpg", ".jpeg"):
        path, ext = path.with_suffix(".png"), ".png"
    written = []
    for i, (im, d) in enumerate(pages, 1):
        out = path if len(pages) == 1 else path.with_name(
            f"{path.stem}_{i}{path.suffix}")
        if ext == ".png":
            im.save(out, "PNG", dpi=(d, d))
        else:
            if im.mode not in ("L", "RGB"):
                im = im.convert("L" if im.mode == "1" else "RGB")
            im.save(out, "JPEG", quality=92, dpi=(d, d))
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
    if x1 - x0 < MIN_MM or y1 - y0 < MIN_MM:
        return None
    return (x0, y0, x1 - x0, y1 - y0)


def find_items(img, min_frac=0.004):
    """Pixel boxes (x0, y0, x1, y1) of the separate items in a scan."""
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
    keep = [b for b in found if not any(
        o is not b and o[0] <= b[0] and o[1] <= b[1] and o[2] >= b[2]
        and o[3] >= b[3] for o in found)]
    band = max(1, img.height // 6)        # reading order: rows, then columns
    keep.sort(key=lambda b: (b[1] // band, b[0]))
    return keep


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


def split_items(img, straighten=True):
    """Cut a scan into its separate items, each levelled and trimmed."""
    out = []
    for box in find_items(img):
        item = img.crop(box)
        if straighten:
            angle = deskew_angle(item)
            if angle:
                item = crop_to_content(rotate_fine(item, angle, expand=True))
        out.append(item)
    return out or [img]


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
    ap.add_argument("--find", action="store_true",
                    help="show the supported scanners plugged in now")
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
    if (a.split or a.autocrop or a.straighten or a.stitch) \
            and mode == "Lineart":
        ap.error("--split, --autocrop, --straighten and --stitch need "
                 "--mode color or gray")
    if a.stitch and a.pages < 2:
        ap.error("--stitch needs --pages 2 or more: one scan per part")
    model = DEFAULT_MODEL if a.demo and a.scanner == "auto" \
        else pick_scanner(a.scanner)
    pages = []
    for n in range(1, a.pages + 1):
        if n > 1:
            input(f"Place page {n} on the scanner and press Enter...")
        img = backend(mode, a.dpi, area, lambda v: print(
            f"\rpage {n}: {v:5.1f}%", end="", flush=True), model=model)
        print()
        if a.split:
            items = split_items(img, a.straighten)
        else:
            if a.straighten:
                img = straighten(img)[0]
            items = [crop_to_content(img) if a.autocrop else img]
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
    for f in save_pages(pages, a.out):
        print("saved", f)


if __name__ == "__main__":
    try:
        main()
    except ScanError as e:
        sys.exit(f"error: {e}")
