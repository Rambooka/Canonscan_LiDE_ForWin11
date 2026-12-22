"""Scan the whole glass at every resolution and report what happened.

    python tests/scan_all_dpi.py                 # colour, 2 passes per dpi
    python tests/scan_all_dpi.py --passes 3 --mode Gray --dpi 600 1200
    python tests/scan_all_dpi.py --scanner lide70

It uses the scanner that is plugged in unless --scanner names one, and that
scanner's own list of resolutions unless --dpi gives one.

Each scan goes through canoscan.scan(), the same path the window uses.
A small thumbnail of every scan is kept in Log/selftest/ for a visual check.
"""
import argparse
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import canoscan as cs  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--passes", type=int, default=2)
ap.add_argument("--mode", default="Color", choices=["Color", "Gray"])
ap.add_argument("--dpi", type=int, nargs="*")
ap.add_argument("--scanner", default="auto", choices=["auto"] + list(cs.MODELS))
a = ap.parse_args()
try:
    model = cs.pick_scanner(a.scanner)
except cs.ScanError as e:
    sys.exit(f"error: {e}")
if not model.known:
    cs.read_caps(model)
dpis = a.dpi or model.dpis
bed_w, bed_h = model.bed
print(f"{model.name}: glass {bed_w} x {bed_h} mm, testing {dpis} dpi")

out = cs.LOG_DIR / "selftest"
out.mkdir(parents=True, exist_ok=True)
area = (0, 0, bed_w, bed_h)
tag = model.key + "-" + a.mode.lower()
rows, ok = [], 0
for dpi in dpis:
    want = (round(bed_w / 25.4 * dpi), round(bed_h / 25.4 * dpi))
    for n in range(1, a.passes + 1):
        name = f"{tag}-{dpi}dpi-pass{n}"
        print(f"{name}: scanning...", flush=True)
        t0 = time.time()
        try:
            img = cs.scan(a.mode, dpi, area, model=model, wait_home=True)
        except cs.ScanError as e:
            result = "FAILED: " + str(e).splitlines()[0]
        else:
            close = all(abs(g - w) <= max(4, w // 100)
                        for g, w in zip(img.size, want))
            result = f"ok, {img.width} x {img.height} px"
            # a scan that lost the scanner is padded with pure black
            tail = img.crop((0, img.height - max(2, img.height // 50),
                             img.width, img.height))
            if not close:
                result = f"WRONG SIZE {img.size}, expected about {want}"
            elif not tail.convert("L").getbbox():
                result = "BLACK at the bottom: the scan was cut short"
            else:
                ok += 1
            thumb = img.copy() if max(img.size) < 900 else img.reduce(
                max(1, max(img.size) // 800))
            thumb.save(out / f"{name}.png")
            del img, thumb
        rows.append((name, f"{time.time() - t0:.0f} s", result))
        print(f"{name}: {rows[-1][1]}, {result}", flush=True)

print("\nSummary")
for name, took, result in rows:
    print(f"  {name:32s} {took:>7s}  {result}")
print(f"\n{ok} of {len(rows)} scans completed.")
sys.exit(0 if ok == len(rows) else 1)
