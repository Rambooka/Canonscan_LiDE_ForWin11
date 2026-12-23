"""Stand-in for scanimage, for tests: behaves like a SANE driver with the
options of the newer LiDE driver ("genesys") or the LiDE 20's ("plustek").
Options are applied in the order given, as scanimage does, and setting one
that is switched off or out of range is an error, as it is there."""
import os, sys, re, json
args = sys.argv[1:]
log = os.environ.get("FAKE_LOG")
if log:
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps(args) + "\n")
def die(msg):
    sys.stderr.write("scanimage: " + msg + "\n"); sys.exit(1)
dev = args[args.index("-d") + 1]
G = dev == "genesys"
st = {"mode": "Gray" if G else "Color", "source": "Flatbed" if G else "Normal", "depth": 8,
      "resolution": 75 if G else 50, "custom-gamma": False, "brightness": 0, "contrast": 0,
      "color-filter": "None", "l": 0.0, "t": 0.0, "x": None, "y": None, "tables": {}}
GLEN, GTOP = (256, 65535) if G else (4096, 255)
def bed():
    return (36.0, 220.0) if st["source"].startswith("Transparency") else ((216.07, 299.0) if G else (215.0, 297.0))
def lists(name):
    if name == "mode": return ["Color", "Gray"] if G else ["Lineart", "Gray", "Color"]
    if name == "source": return ["Flatbed", "Transparency Adapter"] if G else ["Normal"]
    if name == "depth": return [8, 16] if G else [8, 14]
    if name == "resolution": return [4800, 2400, 1200, 600, 300, 150, 100, 75] if G else None
    if name == "color-filter": return ["Red", "Green", "Blue", "None"] if G else None
def active(name):
    if name == "depth": return st["mode"] != "Lineart"
    if name == "color-filter": return G and st["mode"] != "Color"
    if name == "gamma-table": return st["custom-gamma"] and st["mode"] != "Color"
    if name in ("red-gamma-table", "green-gamma-table", "blue-gamma-table"): return st["custom-gamma"] and st["mode"] == "Color"
    return True
def vector(name, text):
    vals, prev = [None] * GLEN, None
    for part in text.split("-") if "[" in text else [text]:
        m = re.match(r"^\[(\d+)\](\d+)$", part)
        if not m: die(f"option --{name}: bad value {part!r}")
        i, v = int(m.group(1)), int(m.group(2))
        if i >= GLEN: die(f"option --{name}: index {i} out of range [0..{GLEN - 1}]")
        if v > GTOP: die(f"option --{name}: value {v} out of range")
        if prev:
            for k in range(prev[0], i + 1):
                vals[k] = round(prev[1] + (v - prev[1]) * (k - prev[0]) / max(1, i - prev[0]))
        vals[i] = v; prev = (i, v)
    for k in range(GLEN):
        if vals[k] is None: vals[k] = prev[1]
    return vals
show, i = False, 0
while i < len(args):
    a = args[i]; i += 1
    if a == "-d": i += 1; continue
    if a in ("-p", "--format=pnm"): continue
    if a == "-A": show = True; continue
    if a in ("-l", "-t", "-x", "-y"):
        v = float(args[i]); i += 1
        lim = bed()[0 if a in ("-l", "-x") else 1]
        st[a[1]] = min(max(0.0, v), lim)      # SANE rounds to the range
        continue
    if a == "--custom-gamma=yes": st["custom-gamma"] = True; continue
    if not a.startswith("--"): die(f"unrecognized option {a!r}")
    name = a[2:]; val = args[i]; i += 1
    known = ["mode", "source", "depth", "resolution", "brightness", "contrast", "gamma-table", "red-gamma-table", "green-gamma-table", "blue-gamma-table"] + (["color-filter"] if G else [])
    if name not in known: die(f"unrecognized option '--{name}'")
    if not active(name): die(f"attempted to set inactive option {name}")
    if name.endswith("gamma-table"): st["tables"][name] = vector(name, val); continue
    if name in ("brightness", "contrast"):
        if not -100 <= int(val) <= 100: die("out of range")
        st[name] = int(val); continue
    if name == "resolution":
        v = int(val)
        if lists(name) and v not in lists(name): die(f"setting of option --resolution failed (Invalid argument)")
        if not lists(name) and not 50 <= v <= 1200: die("resolution out of range")
        st[name] = v; continue
    opts = lists(name)
    v = int(val) if name == "depth" else val
    if v not in opts: die(f"setting of option --{name} failed (Invalid argument)")
    st[name] = v
    if name == "source" and G: st["x"] = st["y"] = None
if show:
    w, h = bed()
    def flag(name): return "" if active(name) else " [inactive]"
    def cur(name, v): return f" [{v}]" if active(name) else " [inactive]"
    print(f"\nAll options specific to device `{dev}':\n  Scan Mode:")
    print(f"    --mode {'|'.join(lists('mode'))} [{st['mode']}]\n        Selects the scan mode (e.g., lineart, monochrome, or color).")
    print(f"    --source {'|'.join(lists('source'))} [{st['source']}]\n        Selects the scan source (such as a document-feeder).")
    print(f"    --depth {'|'.join(map(str, lists('depth')))}bit{cur('depth', st['depth'])}\n        Number of bits per sample, typical values are 1 for \"line-art\" and 8\n        for multibit scans.")
    if G: print(f"    --resolution {'|'.join(map(str, lists('resolution')))}dpi [{st['resolution']}]\n        Sets the resolution of the scanned image.")
    else: print(f"    --resolution 50..1200dpi [{st['resolution']}]\n        Sets the resolution of the scanned image.")
    print(f"  Geometry:\n    -l 0..{w:g}mm [0]\n        Top-left x position of scan area.\n    -t 0..{h:g}mm [0]\n        Top-left y position of scan area.\n    -x 0..{w:g}mm [{w:g}]\n        Width of scan-area.\n    -y 0..{h:g}mm [{h:g}]\n        Height of scan-area.")
    print("  Enhancement:")
    pc = "" if G else "%"
    print(f"    --brightness -100..100{pc} (in steps of 1) [0]\n        Controls the brightness of the acquired image.")
    print(f"    --contrast -100..100{pc} (in steps of 1) [0]\n        Controls the contrast of the acquired image.")
    print(f"    --custom-gamma[=(yes|no)] [no]{' [advanced]' if G else ''}\n        Determines whether a builtin or a custom gamma-table should be used.")
    for n in ("gamma-table", "red-gamma-table", "green-gamma-table", "blue-gamma-table"):
        print(f"    --{n} 0..{GTOP},... [inactive]\n        Gamma-correction table.")
    if G:
        print(f"  Extras:\n    --color-filter Red|Green|Blue|None{cur('color-filter', st['color-filter'])}\n        When using gray or lineart this option selects the used color.")
        print("    --calibration-file <string> [] [advanced]\n        Specify the calibration file to use")
        print("    --lamp-off-time 0..60 [15]\n        The lamp will be turned off after the given time (in minutes).")
        print("  Sensors:\n    --scan[=(yes|no)] [no] [hardware]\n        Scan button")
    else:
        print("  Device-settings:\n    --lamp-switch[=(yes|no)] [no]\n        Manually switching the lamp(s).")
        print("    --lampoff-time 0..999 (in steps of 1) [300]\n        Lampoff-time in seconds.")
        print("    --red-gain -1..63 (in steps of 1) [-1] [advanced]\n        Red gain value of the AFE")
    sys.exit(0)
import numpy as np
w, h = bed()
dpi = st["resolution"]
pw = max(1, round((w if st["x"] is None else min(st["x"], w - st["l"])) / 25.4 * dpi))
ph = max(1, round((h if st["y"] is None else min(st["y"], h - st["t"])) / 25.4 * dpi))
ramp = np.linspace(0.0, 1.0, pw)                      # light grows to the right
def tone(v, name):
    t = st["tables"].get(name)
    if t is not None:
        v = np.asarray(t, float)[np.round(v * (GLEN - 1)).astype(int)] / GTOP
    return np.clip(v * (1 + st["contrast"] / 100) + st["brightness"] / 200, 0, 1)
r, g, b = 1 - ramp, ramp, ramp * 0.5                  # three different channels
out = sys.stdout.buffer
sys.stderr.write("Progress: 10.0%\r"); sys.stderr.flush()
if st["mode"] == "Lineart":
    row = np.packbits((0.3 * r + 0.6 * g + 0.1 * b) < 0.5)     # set bit = black
    out.write(b"P4\n%d %d\n" % (pw, ph)); out.write(row.tobytes() * ph)
else:
    if st["mode"] == "Color":
        rows = np.stack([tone(r, "red-gamma-table"), tone(g, "green-gamma-table"), tone(b, "blue-gamma-table")], 1)
    else:
        f = st["color-filter"]
        gray = {"Red": r, "Green": g, "Blue": b}.get(f, 0.3 * r + 0.6 * g + 0.1 * b)
        rows = tone(gray, "gamma-table")[:, None]
    deep = st["depth"] > 8
    top = 65535 if deep else 255
    data = np.round(rows * top).astype(">u2" if deep else "u1").tobytes()
    out.write(b"P%d\n%d %d\n%d\n" % (6 if st["mode"] == "Color" else 5, pw, ph, top))
    for k in range(ph):
        out.write(data)
        if k == ph // 2: out.flush(); sys.stderr.write("Progress: 50.0%\r"); sys.stderr.flush()
out.flush()
sys.stderr.write("Progress: 100.0%\r\n")
