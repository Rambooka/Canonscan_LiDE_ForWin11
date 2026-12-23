"""The scanner options (16-bit depth, drop-out colour, driver tone, black &
white by the scanner, film source, high resolutions) and the 16-bit and
colour-profile files, without a scanner: tests/fake_scanimage.py stands in
for scanimage and enforces a driver's rules (order of options, switched-off
options, table sizes).

    .venv\\Scripts\\python tests\\driver_options_test.py [folder for its files]

Needs numpy and OpenCV (to read the 16-bit files back). Prints one line per
check and "FAILED: none" at the end.
"""
import sys, os, json, struct, subprocess, tempfile
sys.dont_write_bytecode = True
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import numpy as np
from PIL import Image, ImageCms
import cv2
import canoscan as cs
HERE = Path(__file__).resolve().parent
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="canoscan-test-"))
OUT.mkdir(exist_ok=True)
LOG = OUT / "argv.log"
os.environ["FAKE_LOG"] = str(LOG)
real = subprocess
class Shim:                       # run the stand-in in place of scanimage
    def __getattr__(s, n): return getattr(real, n)
    def Popen(s, cmd, **k): return real.Popen([sys.executable, "-B", str(HERE / "fake_scanimage.py")] + cmd[1:], **k)
    def run(s, cmd, **k): return real.run([sys.executable, "-B", str(HERE / "fake_scanimage.py")] + cmd[1:], **k)
cs.subprocess = Shim()
cs.find_scanners = lambda: []
cs.CAPS_FILE = OUT / "caps.json"
cs.TIMES_FILE = OUT / "timings.json"
logged = []
cs._log = lambda text: logged.append(text)
bad = []
def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""), flush=True)
    if not ok: bad.append(name)
def last():
    return json.loads(LOG.read_text(encoding="utf-8").splitlines()[-1])
def order(argv, *names):
    pos = [argv.index(n) for n in names]
    return pos == sorted(pos)
def arr(im): return np.asarray(im, np.int32)

# ---------------- the newer LiDE driver (genesys), LiDE 700F
m = cs.MODELS["lide700f"]
m.known, m.options = False, None
check("read_caps", cs.read_caps(m), f"glass {m.bed}, all dpi {m.all_dpis}")
check("dpi above 1200 hidden by default", m.dpis == [75, 100, 150, 300, 600, 1200], str(m.dpis))
check("offers", all(cs.can(m, w) for w in ("depth", "source", "filter", "brightness", "contrast", "gamma", "high_dpi")) and not cs.can(m, "native_bw") and not cs.can(m, "threshold"))
check("sources", cs.sources(m) == ["Flatbed", "Transparency Adapter"], str(cs.sources(m)))
area = (10, 10, 80, 40)
plain = cs.scan("Color", 150, area, model=m, wait_home=True)
check("plain colour scan", plain.mode == "RGB" and not hasattr(plain, "deep"), f"{plain.size}, {' '.join(last()[5:9])}")
lives = []
deep = cs.scan("Color", 150, area, model=m, wait_home=True, extra={"depth": 16}, live=lambda p, f: lives.append((p.mode, p.size)))
d = deep.deep
check("16-bit colour scan", d.dtype == np.uint16 and d.shape == (deep.height, deep.width, 3), f"{d.shape} {d.dtype}, {len(np.unique(d[..., 1]))} levels in green")
check("more than 256 levels kept", len(np.unique(d[..., 1])) > 256)
check("its 8-bit picture is the top half", np.array_equal(np.asarray(deep), (d >> 8).astype(np.uint8)))
check("depth is set after the mode", order(last(), "--mode", "--depth", "--resolution"), " ".join(last()[4:10]))
check("live picture during a 16-bit scan", bool(lives) and lives[-1][0] == "RGB", str(lives[-1:]))
dg = cs.scan("Gray", 150, area, model=m, wait_home=True, extra={"depth": 16})
check("16-bit gray scan", dg.mode == "L" and dg.deep.shape[2] == 1)
g = cs.scan("Color", 150, area, model=m, wait_home=True, extra={"gamma": 2.0})
a = last()
check("gamma in colour: three tables, not the gray one", "--custom-gamma=yes" in a and all(f"--{c}-gamma-table" in a for c in ("red", "green", "blue")) and "--gamma-table" not in a)
check("table reaches the last entry and the top value", a[a.index("--green-gamma-table") + 1].endswith("[255]65535"), a[a.index("--green-gamma-table") + 1][-24:])
mid = plain.width // 4
check("gamma 2 brightens the midtones", arr(g)[5, mid, 1] > arr(plain)[5, mid, 1] + 30, f"{arr(plain)[5, mid, 1]} -> {arr(g)[5, mid, 1]}")
gg = cs.scan("Gray", 150, area, model=m, wait_home=True, extra={"gamma": 0.6, "brightness": -20, "contrast": 30})
a = last()
check("gamma in gray: the gray table only", "--gamma-table" in a and "--red-gamma-table" not in a and order(a, "--mode", "--brightness", "--contrast", "--custom-gamma=yes", "--gamma-table"))
check("brightness and contrast passed", a[a.index("--brightness") + 1] == "-20" and a[a.index("--contrast") + 1] == "30")
gray = cs.scan("Gray", 150, area, model=m, wait_home=True)
red = cs.scan("Gray", 150, area, model=m, wait_home=True, extra={"filter": "Red"})
a = last()
check("drop-out by the driver", order(a, "--mode", "--color-filter") and a[a.index("--color-filter") + 1] == "Red" and a[a.index("--mode") + 1] == "Gray")
check("... gives the red light only", np.abs(arr(red) - arr(plain)[..., 0]).max() <= 1 and np.abs(arr(red) - arr(gray)).mean() > 20, f"differs from plain gray by {np.abs(arr(red) - arr(gray)).mean():.0f}")
col = cs.scan("Color", 150, area, model=m, wait_home=True, extra={"filter": "Red"})
check("drop-out ignored for colour scans", "--color-filter" not in last() and col.mode == "RGB")
bw = cs.scan("Lineart", 150, area, model=m, wait_home=True, extra={"native_bw": True, "threshold": 30})
check("no black & white in this driver: gray, cut by the app", bw.mode == "1" and last()[last().index("--mode") + 1] == "Gray" and "--threshold" not in last())
bwr = cs.scan("Lineart", 150, area, model=m, wait_home=True, extra={"filter": "Red"})
check("black & white with a drop-out colour", bwr.mode == "1" and "--color-filter" in last() and arr(bwr.convert("L")).mean() != arr(bw.convert("L")).mean())
# film
check("film area read from the driver", cs.use_source(m, "Transparency Adapter") and m.bed == (36.0, 220.0), f"{m.bed}, glass kept {m.glass}")
film = cs.scan("Color", 300, None, model=m, wait_home=True, extra={"source": "Transparency Adapter"})
a = last()
check("film scan", order(a, "--source", "--mode") and a[a.index("--source") + 1] == "Transparency Adapter" and film.size == (425, 2598), f"{film.size} px, -x {a[a.index('-x') + 1]} -y {a[a.index('-y') + 1]}")
saved = json.loads(cs.CAPS_FILE.read_text())["lide700f"]
check("kept for next time", saved["areas"] == {"Transparency Adapter": [36.0, 220.0]} and saved["bed"] == [216.0, 299.0] and "options" in saved, str(saved["bed"]))
check("back to the glass", cs.use_source(m, "Flatbed") and m.bed == (216.0, 299.0))
cs.scan("Color", 150, area, model=m, wait_home=True, extra={"source": "Flatbed"})
check("the normal source is not passed", "--source" not in last())
# high resolutions
try:
    cs.scan("Color", 2400, (0, 0, 20, 20), model=m, wait_home=True); check("2400 dpi refused while switched off", False)
except cs.ScanError as e: check("2400 dpi refused while switched off", "not at 2400" in str(e), str(e)[:60])
cs.allow_high_dpi(True)
check("2400 and 4800 offered when allowed", m.dpis[-2:] == [2400, 4800], str(m.dpis))
hi = cs.scan("Color", 2400, (0, 0, 20, 20), model=m, wait_home=True)
check("2400 dpi scan of a small area", hi.size == (1890, 1890), str(hi.size))
try:
    cs.scan("Color", 2400, None, model=m, wait_home=True); check("whole glass at 2400 dpi refused", False)
except cs.ScanError as e: check("whole glass at 2400 dpi refused", "more than" in str(e), str(e)[:86])
try:
    cs.scan("Color", 1200, None, model=m, wait_home=True, extra={"depth": 16}); check("whole glass, 16-bit at 1200 dpi refused", False)
except cs.ScanError as e: check("whole glass, 16-bit at 1200 dpi refused", "8-bit" in str(e), str(e)[-60:])
cs.allow_high_dpi(False)
cs.MODELS["lide700f"].known = False
cs._load_caps()
check("caps file read back", m.options is not None and m.areas.get("Transparency Adapter") == (36.0, 220.0) and m.known)

# ---------------- the LiDE 20's driver (plustek)
p = cs.MODELS["lide20"]
p.options = None
check("LiDE 20: read_caps", cs.read_caps(p), f"glass {p.bed}, dpi {p.dpis}")
check("LiDE 20: offers", cs.can(p, "depth") and cs.can(p, "gamma") and cs.can(p, "brightness") and cs.can(p, "native_bw") and not cs.can(p, "threshold") and not cs.can(p, "filter") and not cs.can(p, "source") and not cs.can(p, "high_dpi"), f"sources {cs.sources(p)}, errors kept {len(p.errors)}")
pd = cs.scan("Color", 100, area, model=p, wait_home=True, extra={"depth": 16, "gamma": 1.5})
a = last()
check("LiDE 20: its deepest setting is 14 bits", a[a.index("--depth") + 1] == "14" and pd.deep.dtype == np.uint16)
check("LiDE 20: 4096-entry tables up to 255", a[a.index("--red-gamma-table") + 1].endswith("[4095]255") and "--gamma-table" not in a, a[a.index("--red-gamma-table") + 1][-20:])
pb = cs.scan("Lineart", 100, area, model=p, wait_home=True, extra={"native_bw": True, "threshold": 30})
a = last()
check("LiDE 20: black & white by the scanner", pb.mode == "1" and a[a.index("--mode") + 1] == "Lineart" and "--threshold" not in a and "--depth" not in a, f"{pb.size}, black share {1 - arr(pb.convert('L')).mean() / 255:.2f}")
pa = cs.scan("Lineart", 100, area, model=p, wait_home=True)
check("LiDE 20: black & white by the app as before", pa.mode == "1" and last()[last().index("--mode") + 1] == "Gray")
pr = cs.scan("Gray", 100, area, model=p, wait_home=True, extra={"filter": "Blue"})
pc = cs.scan("Color", 100, area, model=p, wait_home=True)
a = json.loads(LOG.read_text().splitlines()[-2])
check("LiDE 20: drop-out made from a colour scan", a[a.index("--mode") + 1] == "Color" and "--color-filter" not in a and pr.mode == "L" and np.array_equal(arr(pr), arr(pc)[..., 2]))
pr16 = cs.scan("Gray", 100, area, model=p, wait_home=True, extra={"filter": "Blue", "depth": 16})
check("LiDE 20: ... also in 16 bits", pr16.deep.shape[2] == 1 and np.array_equal(arr(pr16), (pr16.deep[..., 0] >> 8)))
tiny = cs.scan("Lineart", 75, (5, 5, 10, 10), model=p, wait_home=True, extra={"native_bw": True})
check("LiDE 20: a tiny black & white area is cut out right", tiny.size == (30, 30) and tiny.mode == "1", str(tiny.size))

# ---------------- the LiDE 70's real option list
l70 = cs.MODELS["lide70"]
l70.options = cs.parse_options((HERE / "lide70_options.txt").read_text())
first, rest, skipped = cs.driver_args(l70, "Color", dict(cs.EXTRA_DEFAULT, depth=16, gamma=2.0, brightness=5, contrast=5, source="Transparency Adapter"))
check("LiDE 70: what it lacks is left out", (first, rest) == ([], []) and skipped == ["source", "depth", "brightness", "contrast", "gamma"], str(skipped))
first, rest, skipped = cs.driver_args(l70, "Lineart", dict(cs.EXTRA_DEFAULT, native_bw=True, threshold=70))
check("LiDE 70: black & white level passed", rest == ["--threshold", "70"] and not skipped)

# ---------------- files
tif = cs.save_deep(d, 150, OUT / "deep.tif")
back = cv2.imread(str(tif), cv2.IMREAD_UNCHANGED)
check("16-bit TIFF read back by OpenCV", back is not None and back.dtype == np.uint16 and np.array_equal(back[..., ::-1], d), f"{tif.stat().st_size} bytes for {d.nbytes}")
im = Image.open(tif)
check("... and opened by Pillow", im.size == (d.shape[1], d.shape[0]) and round(im.info["dpi"][0]) == 150, f"{im.mode}, dpi {im.info.get('dpi')}")
png = cs.save_deep(d, 150, OUT / "deep.png")
back = cv2.imread(str(png), cv2.IMREAD_UNCHANGED)
check("16-bit PNG read back", back.dtype == np.uint16 and np.array_equal(back[..., ::-1], d) and round(Image.open(png).info["dpi"][0]) == 150)
gt = cs.save_deep(dg.deep, 300, OUT / "deepgray.tif"); gp = cs.save_deep(dg.deep, 300, OUT / "deepgray.png")
check("16-bit gray TIFF and PNG", all(np.array_equal(cv2.imread(str(f), cv2.IMREAD_UNCHANGED), dg.deep[..., 0]) for f in (gt, gp)), f"Pillow: {Image.open(gt).mode}, {Image.open(gp).mode}")
check("no profile unless chosen", "icc_profile" not in Image.open(cs.save_pages([(plain, 150)], OUT / "plain.png")[0]).info)
check("sRGB chosen", cs.set_icc("srgb") == "")
srgb = cs._icc["bytes"]
for ext in ("png", "jpg", "tif"):
    f = cs.save_pages([(plain, 150)], OUT / f"tagged.{ext}")[0]
    got = Image.open(f)
    check(f"sRGB profile in the {ext.upper()}", got.info.get("icc_profile") == srgb and (ext == "jpg" or np.array_equal(arr(got), arr(plain))), f"{len(srgb)} bytes")
f = cs.save_pages([(gray, 150)], OUT / "graytag.png")[0]
check("gray pages get no colour profile", "icc_profile" not in Image.open(f).info)
f = cs.save_pages([(plain, 150), (gray, 150)], OUT / "mixed.tif")[0]
check("TIFF with colour and gray pages: none", "icc_profile" not in Image.open(f).info and Image.open(f).n_frames == 2)
f = cs.save_pages([(plain, 150), (bw, 150)], OUT / "tagged.pdf")[0]
check("PDF still written", f.stat().st_size > 1000)
tif = cs.save_deep(d, 150, OUT / "deeptag.tif"); png = cs.save_deep(d, 150, OUT / "deeptag.png")
check("profile in the 16-bit TIFF and PNG", Image.open(tif).info.get("icc_profile") == srgb and Image.open(png).info.get("icc_profile") == srgb and np.array_equal(cv2.imread(str(tif), cv2.IMREAD_UNCHANGED)[..., ::-1], d))
# a scanner profile of our own: sRGB with the red and green primaries exchanged
raw = bytearray(srgb)
n = struct.unpack(">I", raw[128:132])[0]
tags = {bytes(raw[132 + 12 * k:136 + 12 * k]): 132 + 12 * k for k in range(n)}
r_, g_ = tags[b"rXYZ"], tags[b"gXYZ"]
raw[r_ + 4:r_ + 12], raw[g_ + 4:g_ + 12] = raw[g_ + 4:g_ + 12], raw[r_ + 4:r_ + 12]
(OUT / "swapped.icc").write_bytes(raw)
check("a profile file, embedded as it is", cs.set_icc(str(OUT / "swapped.icc")) == "")
got = Image.open(cs.save_pages([(plain, 150)], OUT / "file.png")[0])
check("... pixels untouched, that profile inside", got.info.get("icc_profile") == bytes(raw) and np.array_equal(arr(got), arr(plain)))
check("a profile file, translated to sRGB", cs.set_icc(str(OUT / "swapped.icc"), True) == "")
got = Image.open(cs.save_pages([(plain, 150)], OUT / "conv.png")[0])
x = plain.width // 5
check("... colours translated, sRGB inside", got.info.get("icc_profile") == srgb and abs(int(arr(got)[5, x, 0]) - int(arr(plain)[5, x, 1])) < 12 and abs(int(arr(got)[5, x, 1]) - int(arr(plain)[5, x, 0])) < 12, f"{tuple(arr(plain)[5, x])} -> {tuple(arr(got)[5, x])}")
check("16-bit originals are never translated", np.array_equal(cv2.imread(str(cs.save_deep(d, 150, OUT / "deepconv.tif")), cv2.IMREAD_UNCHANGED)[..., ::-1], d))
(OUT / "junk.icc").write_bytes(b"not a profile" * 30)
check("not a profile", cs.set_icc(str(OUT / "junk.icc")) == "That file is not a colour profile." and cs._icc["bytes"] is None)
check("a printer (CMYK) profile", cs.set_icc(r"C:\Windows\System32\spool\drivers\color\RSWOP.icm") == "That profile is not for RGB pictures.")
check("a missing file", cs.set_icc(str(OUT / "nothing.icc")).startswith("The colour profile could not be read"))
check("Windows' own sRGB file", cs.set_icc(r"C:\Windows\System32\spool\drivers\color\sRGB Color Space Profile.icm", True) == "" and Image.open(cs.save_pages([(plain, 150)], OUT / "win.jpg")[0]).info.get("icc_profile") == srgb)
cs.set_icc("")
cs.CAPS_FILE.unlink()                  # leave no settings behind
print("FAILED:", bad or "none")
sys.exit(1 if bad else 0)
