"""The network scanner (escl.py, and scan() for it in canoscan.py) against a
stand-in for AirSane that runs in this process; no scanner and no network
needed.

    python tests/escl_test.py

The stand-in answers the way AirSane 0.4 does on a CanoScan LiDE 70: the
same capabilities file, a job per POST, the picture as PNG or JPEG in pieces,
503 while it is busy. It also checks what it is asked for.
"""
import io
import json
import struct
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image  # noqa: E402

import canoscan as cs  # noqa: E402
import escl  # noqa: E402

OUT = Path(tempfile.mkdtemp(prefix="canoscan-escl-"))
cs.CAPS_FILE = OUT / "caps.json"
cs.TIMES_FILE = OUT / "timings.json"
cs.LOG_DIR = OUT

CAPS = """<?xml version='1.0' encoding='UTF-8'?>
<scan:ScannerCapabilities xmlns:pwg='http://www.pwg.org/schemas/2010/12/sm' xmlns:scan='http://schemas.hp.com/imaging/escl/2011/05/03'>
<pwg:Version>2.0</pwg:Version>
<pwg:MakeAndModel>CANON CanoScan LiDE 70</pwg:MakeAndModel>
<scan:Platen><scan:PlatenInputCaps>
<scan:MinWidth>0</scan:MinWidth><scan:MinHeight>0</scan:MinHeight>
<scan:MaxWidth>2552</scan:MaxWidth><scan:MaxHeight>3508</scan:MaxHeight>
<scan:SettingProfiles><scan:SettingProfile name='0'>
<scan:ColorModes>%s</scan:ColorModes>
<scan:SupportedResolutions><scan:DiscreteResolutions>
<scan:DiscreteResolution><scan:XResolution>75</scan:XResolution><scan:YResolution>75</scan:YResolution></scan:DiscreteResolution>
<scan:DiscreteResolution><scan:XResolution>150</scan:XResolution><scan:YResolution>150</scan:YResolution></scan:DiscreteResolution>
<scan:DiscreteResolution><scan:XResolution>300</scan:XResolution><scan:YResolution>300</scan:YResolution></scan:DiscreteResolution>
<scan:DiscreteResolution><scan:XResolution>600</scan:XResolution><scan:YResolution>600</scan:YResolution></scan:DiscreteResolution>
</scan:DiscreteResolutions></scan:SupportedResolutions>
<scan:DocumentFormats>%s</scan:DocumentFormats>
</scan:SettingProfile></scan:SettingProfiles>
</scan:PlatenInputCaps></scan:Platen>
</scan:ScannerCapabilities>
"""


class Box:                         # what the stand-in is set to, and saw
    modes = ["Grayscale8", "RGB24"]
    formats = ["application/pdf", "image/jpeg", "image/png"]
    busy = 0                       # answer 503 this many times first
    slow = 0.0                     # seconds between the pieces of a picture
    hang = False                   # never send the picture (until deleted)
    asked = []                     # the settings of each job
    deleted = []
    jobs = {}


def picture(settings):
    """What lies on the stand-in's glass, as the job asks for it: red rises
    to the right, green downwards (both in mm), blue is a fine pattern that
    packs badly, so the file is long enough to arrive in pieces."""
    dpi, mode = settings["dpi"], settings["mode"]
    w = round(settings["w"] / 300 * dpi)
    h = round(settings["h"] / 300 * dpi)
    img = Image.new("RGB", (w, h))
    px = img.load()
    for y in range(h):
        gy = int((settings["y"] / 300 + y / dpi) * 25.4) % 256
        for x in range(w):
            px[x, y] = (int((settings["x"] / 300 + x / dpi) * 25.4) % 256,
                        gy, 60 + (x * x * 31 + y * y * 17 + x * y * 7) % 97)
    if mode == "Grayscale8":
        img = img.convert("L")
    elif mode == "BlackAndWhite1":
        img = img.convert("L").point(lambda v: 255 if v > 100 else 0, "1")
    out = io.BytesIO()
    if settings["kind"] == "image/png":    # hardly packed: many pieces
        img.save(out, "PNG", compress_level=1)
    else:
        img.save(out, "JPEG")
    return out.getvalue()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def reply(self, code, body=b"", kind="text/xml", extra=()):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/eSCL/ScannerCapabilities":
            self.reply(200, (CAPS % (
                "".join(f"<scan:ColorMode>{m}</scan:ColorMode>"
                        for m in Box.modes),
                "".join(f"<pwg:DocumentFormat>{f}</pwg:DocumentFormat>"
                        for f in Box.formats))).encode())
        elif self.path.endswith("/NextDocument"):
            job = self.path.split("/")[-2]
            if job not in Box.jobs:
                self.reply(404)
                return
            while Box.hang and job not in Box.deleted:
                time.sleep(0.05)
            if job in Box.deleted:           # cancelled: the line just ends
                self.close_connection = True
                return
            settings = Box.jobs[job]
            data = picture(settings)
            self.send_response(200)
            self.send_header("Content-Type", settings["kind"])
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for at in range(0, len(data), 4096):
                piece = data[at:at + 4096]
                self.wfile.write(b"%x\r\n%s\r\n" % (len(piece), piece))
                self.wfile.flush()
                if Box.slow:
                    time.sleep(Box.slow)
                if job in Box.deleted:
                    self.close_connection = True
                    return
            self.wfile.write(b"0\r\n\r\n")
        else:
            self.reply(404)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path != "/eSCL/ScanJobs":
            self.reply(404)
            return
        if Box.busy:
            Box.busy -= 1
            self.reply(503)
            return
        root = ET.fromstring(body)

        def get(name):
            return next(e.text for e in root.iter()
                        if e.tag.endswith("}" + name))

        settings = {"x": int(get("XOffset")), "y": int(get("YOffset")),
                    "w": int(get("Width")), "h": int(get("Height")),
                    "dpi": int(get("XResolution")), "mode": get("ColorMode"),
                    "kind": get("DocumentFormat"),
                    "source": get("InputSource"),
                    "units": get("ContentRegionUnits")}
        if settings["mode"] not in Box.modes \
                or settings["kind"] not in Box.formats \
                or settings["x"] + settings["w"] > 2552 \
                or settings["y"] + settings["h"] > 3508:
            self.reply(409)
            return
        job = f"job{len(Box.jobs) + 1}"
        Box.jobs[job] = settings
        Box.asked.append(settings)
        # like AirSane: the whole address, with the name it gives itself
        self.reply(201, extra=[("Location",
                                f"http://standin.local:1/eSCL/ScanJobs/{job}")])

    def do_DELETE(self):
        Box.deleted.append(self.path.split("/")[-1])
        self.reply(200)


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{server.server_address[1]}/eSCL"
checks = 0


def check(what, ok, got=""):
    global checks
    checks += 1
    if not ok:
        print(f"FAILED: {what}  {got}")
        sys.exit(1)
    print(f"ok  {what}")


# ---- the scanner's address and its answer ----
check("address as typed", escl.normal_url(" 192.168.1.50:8090/ ")
      == "http://192.168.1.50:8090/eSCL"
      and escl.normal_url("https://nas.local/scan/eSCL")
      == "https://nas.local/scan/eSCL" and escl.normal_url("") == "")
caps = escl.capabilities(URL)
check("capabilities", caps == {
    "name": "CANON CanoScan LiDE 70", "bed": (216.0, 297.0),
    "dpis": [75, 150, 300, 600], "modes": ["Grayscale8", "RGB24"],
    "formats": ["application/pdf", "image/jpeg", "image/png"]}, caps)
try:
    escl.capabilities(URL + "/nothing")
    check("a wrong address is an error", False)
except escl.EsclError as e:
    check("a wrong address is an error", "404" in str(e), e)

# ---- an mDNS answer, as avahi sends it (names shortened by pointers) ----


def name(text):
    return b"".join(bytes([len(p)]) + p.encode() for p in text.split(".")) \
        + b"\0"


def record(owner, kind, body):
    return owner + struct.pack(">HHIH", kind, 1, 120, len(body)) + body


question = name("_uscan._tcp.local") + struct.pack(">HH", 12, 1)
service = b"\xc0\x0c"                              # points at the question
inst = b"\x16CANON CanoScan LiDE 70" + service
txt = b"".join(bytes([len(t)]) + t for t in (
    b"txtvers=1", b"ty=CANON CanoScan LiDE 70", b"note=Study", b"rs=eSCL"))
packet = struct.pack(">HHHHHH", 0, 0x8400, 1, 4, 0, 0) + question
packet += record(service, 12, inst)
at_inst = len(packet) - len(inst)
packet += record(struct.pack(">H", 0xC000 | at_inst), 16, txt)
host = name("MyNAS.local")
packet += record(struct.pack(">H", 0xC000 | at_inst), 33,
                 struct.pack(">HHH", 0, 0, 8095) + host)
packet += record(host, 1, bytes([192, 168, 1, 50]))
records = list(escl._records(packet))
check("mDNS answer", records == [
    ("_uscan._tcp.local", "PTR", "CANON CanoScan LiDE 70._uscan._tcp.local"),
    ("CANON CanoScan LiDE 70._uscan._tcp.local", "TXT",
     {"txtvers": "1", "ty": "CANON CanoScan LiDE 70", "note": "Study",
      "rs": "eSCL"}),
    ("CANON CanoScan LiDE 70._uscan._tcp.local", "SRV", ("MyNAS.local", 8095)),
    ("MyNAS.local", "A", "192.168.1.50")], records)

# ---- escl.scan ----
seen, first = [], []
data = escl.scan(URL, "Color", 150, (10, 20, 100, 50), "image/png",
                 progress=seen.append, started=lambda: first.append(1))
img = Image.open(io.BytesIO(data))
asked = Box.asked[-1]
check("job settings", asked == {
    "x": 118, "y": 236, "w": 1181, "h": 591, "dpi": 150, "mode": "RGB24",
    "kind": "image/png", "source": "Platen",
    "units": "escl:ThreeHundredthsOfInches"}, asked)
check("PNG picture", img.size == (590, 296) and img.mode == "RGB"
      and img.getpixel((0, 0)) == (9, 19, 60), (img.size, img.getpixel((0, 0))))
check("progress rises to 1", len(seen) > 3 and seen == sorted(seen)
      and seen[-1] == 1.0 and seen[0] < 0.5 and first == [1], seen[:3])
check("the job is deleted afterwards", Box.deleted == ["job1"], Box.deleted)

data = escl.scan(URL, "Gray", 75, (0, 0, 216, 297), "image/jpeg",
                 progress=seen.append)
img = Image.open(io.BytesIO(data))
check("JPEG picture, gray", img.format == "JPEG" and img.mode == "L"
      and img.size == (638, 877), (img.format, img.mode, img.size))

Box.busy = 2
t0 = time.time()
escl.scan(URL, "Gray", 75, (0, 0, 50, 50))
check("a busy scanner is waited for", 1.8 < time.time() - t0 < 8
      and Box.busy == 0, time.time() - t0)

Box.modes = ["RGB24"]
try:
    escl.scan(URL, "Gray", 75, (0, 0, 50, 50))
    check("refused settings are an error", False)
except escl.EsclError as e:
    check("refused settings are an error", "Gray" in str(e), e)
Box.modes = ["Grayscale8", "RGB24"]

try:
    escl.scan("http://127.0.0.1:9/eSCL", "Gray", 75, (0, 0, 50, 50))
    check("nobody there", False)
except escl.Unreachable:
    check("nobody there", True)

# Stop while the picture arrives, and Stop before any of it has come
for label, setup in (("Stop during the transfer", {"slow": 0.05}),
                     ("Stop before the first data", {"hang": True})):
    for k, v in setup.items():
        setattr(Box, k, v)
    cancel = threading.Event()
    threading.Timer(0.6, cancel.set).start()
    t0, before = time.time(), len(Box.deleted)
    try:
        escl.scan(URL, "Color", 300, (0, 0, 216, 297), cancel=cancel)
        check(label, False, "the scan went through")
    except escl.Cancelled:
        check(label, time.time() - t0 < 5
              and len(Box.deleted) == before + 1, time.time() - t0)
    Box.slow, Box.hang = 0.0, False

# ---- through canoscan.scan ----
net = cs.MODELS[cs.NETWORK]
check("the network scanner is the first in the list",
      list(cs.MODELS)[0] == cs.NETWORK and net.network
      and not any(m.network for m in list(cs.MODELS.values())[1:])
      and net.name == "Network scanner (AirSane)")
net.url, net.known = "", False
check("connect by address", cs.connect_network(net, URL.replace(
    "http://", "").replace("/eSCL", "")) and net.url == URL
    and net.bed == (216.0, 297.0) and net.dpis == [75, 150, 300, 600]
    and net.device == "CANON CanoScan LiDE 70", (net.url, net.bed, net.dpis))
saved = json.loads(cs.CAPS_FILE.read_text())[cs.NETWORK]
check("remembered in caps.json", saved["url"] == URL
      and saved["dpis"] == [75, 150, 300, 600], saved)
check("no black & white by this scanner, no other extras",
      not cs.can(net, "native_bw") and not cs.can(net, "depth")
      and not cs.can(net, "brightness") and cs.sources(net) == [])

seen = []
img = cs.scan("Color", 150, (10, 20, 100, 50), seen.append, model=net)
check("colour scan", img.size == (590, 296) and img.mode == "RGB"
      and seen and seen[-1] == 100.0, (img.size, img.mode, seen[-3:]))
img = cs.scan("Gray", 75, None, model=net)
check("gray scan of the whole glass", img.mode == "L"
      and img.size == (638, 877) and Box.asked[-1]["mode"] == "Grayscale8",
      (img.mode, img.size))
img = cs.scan("Black & white", 75, (0, 0, 100, 100), model=net)
check("black & white is cut from gray", img.mode == "1"
      and Box.asked[-1]["mode"] == "Grayscale8", img.mode)
img = cs.scan("Gray", 75, (0, 0, 100, 100), model=net,
              extra={"filter": "Red"})
check("drop-out colour from a colour scan", img.mode == "L"
      and Box.asked[-1]["mode"] == "RGB24"
      and img.getpixel((200, 5)) == int(200 / 75 * 25.4),
      (img.mode, img.getpixel((200, 5))))
img = cs.scan("Color", 75, (200, 290, 50, 50), model=net)
check("an area over the edge is cut to the glass",
      Box.asked[-1]["x"] + Box.asked[-1]["w"] <= 2552
      and Box.asked[-1]["y"] + Box.asked[-1]["h"] <= 3508, Box.asked[-1])
try:
    cs.scan("Color", 1200, None, model=net)
    check("a resolution it does not have", False)
except cs.ScanError as e:
    check("a resolution it does not have", "75, 150, 300, 600" in str(e), e)

Box.modes = ["RGB24", "BlackAndWhite1"]
cs.connect_network(net, URL)
img = cs.scan("Gray", 75, (0, 0, 100, 100), model=net)
check("no gray mode: gray from a colour scan", img.mode == "L"
      and Box.asked[-1]["mode"] == "RGB24", img.mode)
check("black & white by the scanner is offered", cs.can(net, "native_bw"))
img = cs.scan("Black & white", 75, (0, 0, 100, 100), model=net,
              extra={"native_bw": True})
check("black & white by the scanner", img.mode == "1"
      and Box.asked[-1]["mode"] == "BlackAndWhite1", Box.asked[-1]["mode"])
Box.modes = ["Grayscale8", "RGB24"]

Box.formats = ["application/pdf", "image/jpeg"]
cs.connect_network(net, URL)
img = cs.scan("Color", 75, (0, 0, 100, 100), model=net)
check("no PNG: JPEG is asked for", Box.asked[-1]["kind"] == "image/jpeg"
      and img.mode == "RGB", Box.asked[-1]["kind"])
Box.formats = ["application/pdf", "image/jpeg", "image/png"]
cs.connect_network(net, URL)

Box.slow = 0.05
cancel = threading.Event()
threading.Timer(0.6, cancel.set).start()
try:
    cs.scan("Color", 300, None, model=net, cancel=cancel)
    check("Stop", False)
except cs.ScanCancelled:
    check("Stop", True)
Box.slow = 0.0
check("the time is remembered for the time-left display",
      cs.estimate_time(net, "Color", 75) is not None)

server.shutdown()
print(f"\nall {checks} checks passed")
