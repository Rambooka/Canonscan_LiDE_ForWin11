"""Scanners in the network that speak eSCL ("AirScan"), above all a USB
scanner shared by AirSane (https://github.com/SimulPiscator/AirSane) on a
NAS or a Raspberry Pi.

Nothing is installed for these: the scanner is found by its mDNS
announcement (`_uscan._tcp`), says what it can do in an XML file and takes
a scan job over HTTP. Only Python's own modules are used.

    discover()            -> [{"name", "url", "host", "note"}]
    capabilities(url)     -> {"name", "bed", "dpis", "modes", "formats"}
    scan(url, ...)        -> the picture as the bytes of a PNG or JPEG file
"""
import http.client
import socket
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zlib

SERVICE = "_uscan._tcp.local"        # eSCL over plain HTTP
MDNS = ("224.0.0.251", 5353)
AGENT = "CanoScan"
UNIT = 300.0                         # eSCL measures in 1/300 inch
MODES = {"Color": "RGB24", "Gray": "Grayscale8", "Lineart": "BlackAndWhite1"}
BUSY_WAIT = 20                       # seconds to wait for a busy scanner
FIRST_DATA = 600                     # seconds a scanner may take to answer


class EsclError(RuntimeError):
    pass


# what a request can fail with: no route, refused, timed out, broken off
NET_ERRORS = (OSError, urllib.error.URLError, http.client.HTTPException)


class Cancelled(EsclError):
    """The scan was stopped on request."""


class Unreachable(EsclError):
    """Nothing answers at the scanner's address (it may have a new one)."""


# ---------------------------------------------------------- finding ----

def _name(data, at):
    """The DNS name at `at`, and where the record goes on after it."""
    parts, end, hops = [], None, 0
    while True:
        n = data[at]
        if n == 0:
            at += 1
            break
        if n & 0xC0 == 0xC0:                    # a pointer to an earlier name
            if end is None:
                end = at + 2
            at = ((n & 0x3F) << 8) | data[at + 1]
            hops += 1
            if hops > 30:
                raise ValueError("name loops")
            continue
        parts.append(data[at + 1:at + 1 + n].decode("utf-8", "replace"))
        at += n + 1
    return ".".join(parts), at if end is None else end


def _records(data):
    """Every record of an mDNS answer: (name, type, value)."""
    questions, *counts = struct.unpack(">HHHH", data[4:12])
    at = 12
    for _ in range(questions):
        _n, at = _name(data, at)
        at += 4
    for _ in range(sum(counts)):
        name, at = _name(data, at)
        kind, _cls, _ttl, size = struct.unpack(">HHIH", data[at:at + 10])
        at += 10
        body = data[at:at + size]
        if kind == 12:                          # PTR: the name of a service
            yield name, "PTR", _name(data, at)[0]
        elif kind == 33:                        # SRV: its host and port
            yield name, "SRV", (_name(data, at + 6)[0],
                                struct.unpack(">H", body[4:6])[0])
        elif kind == 16:                        # TXT: key=value notes
            txt, p = {}, 0
            while p < len(body):
                n = body[p]
                key, _, value = body[p + 1:p + 1 + n].decode(
                    "utf-8", "replace").partition("=")
                txt[key.lower()] = value
                p += n + 1
            yield name, "TXT", txt
        elif kind == 1 and size == 4:           # A: an IPv4 address
            yield name, "A", socket.inet_ntoa(body)
        at += size


def _query():
    q = struct.pack(">HHHHHH", 0, 0, 1, 0, 0, 0)
    for label in SERVICE.split("."):
        q += bytes([len(label)]) + label.encode("ascii")
    return q + b"\0" + struct.pack(">HH", 12, 0x8001)   # PTR, answer to us


def _addresses():
    """This PC's own IPv4 addresses: the question goes out on each network."""
    found = []
    try:
        found = [a for a in socket.gethostbyname_ex(socket.gethostname())[2]
                 if not a.startswith("127.")]
    except OSError:
        pass
    return found or [""]


def discover(wait=2.5):
    """The eSCL scanners that answer in the local network within `wait`
    seconds: [{"name", "url", "host", "note"}], in the order they answered.
    An empty list if there is none, or no network."""
    socks = []
    for address in _addresses():
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.bind((address, 0))
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
            s.settimeout(0.2)
            s.sendto(_query(), MDNS)
            socks.append(s)
        except OSError:
            pass
    found, seen, end, again = [], set(), time.time() + wait, time.time() + 0.6
    try:
        while socks and time.time() < end:
            if again and time.time() > again:   # once more: UDP gets lost
                again = None
                for s in socks:
                    try:
                        s.sendto(_query(), MDNS)
                    except OSError:
                        pass
            for s in socks:
                try:
                    data, sender = s.recvfrom(9000)
                    records = list(_records(data))
                except (OSError, ValueError, IndexError, struct.error):
                    continue
                hosts = {n.lower(): v for n, k, v in records if k == "A"}
                txts = {n: v for n, k, v in records if k == "TXT"}
                srvs = {n: v for n, k, v in records if k == "SRV"}
                for owner, kind, instance in records:
                    if kind != "PTR" or owner.lower() != SERVICE \
                            or instance not in srvs:
                        continue
                    host, port = srvs[instance]
                    ip = hosts.get(host.lower(), sender[0])
                    txt = txts.get(instance, {})
                    path = (txt.get("rs") or "eSCL").strip("/")
                    url = f"http://{ip}:{port}/{path}"
                    if url in seen:
                        continue
                    seen.add(url)
                    found.append({
                        "name": txt.get("ty") or instance.split("._")[0],
                        "url": url, "note": txt.get("note", ""),
                        "host": host[:-6] if host.lower().endswith(".local")
                        else host})
    finally:
        for s in socks:
            s.close()
    return found


def normal_url(text):
    """What somebody typed as the scanner's address, as its eSCL address:
    192.168.1.50:8090 -> http://192.168.1.50:8090/eSCL"""
    text = text.strip().rstrip("/")
    if not text:
        return ""
    if "://" not in text:
        text = "http://" + text
    parts = urllib.parse.urlsplit(text)
    if not parts.path.strip("/"):
        text += "/eSCL"
    return text


# ------------------------------------------------------------- HTTP ----

def _open(url, data=None, method=None, timeout=20):
    headers = {"User-Agent": AGENT}
    if data is not None:
        headers["Content-Type"] = "text/xml"
    request = urllib.request.Request(url, data=data, method=method,
                                     headers=headers)
    return urllib.request.urlopen(request, timeout=timeout)


def _why(e):
    """A network error in a few plain words."""
    if isinstance(e, urllib.error.HTTPError):
        return f"it answered {e.code} {e.reason}"
    reason = getattr(e, "reason", e)
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return "it did not answer in time"
    return str(reason) or type(e).__name__


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _all(node, name):
    return [e for e in node.iter() if _local(e.tag) == name]


def _text(node, name, default=""):
    for e in _all(node, name):
        if e.text and e.text.strip():
            return e.text.strip()
    return default


def capabilities(url, timeout=20):
    """What the scanner at `url` offers for its glass:
    {"name", "bed": (width, height) in mm, "dpis": [..], "modes": [eSCL
    colour modes], "formats": [MIME types]}"""
    try:
        with _open(url + "/ScannerCapabilities", timeout=timeout) as r:
            root = ET.fromstring(r.read())
    except NET_ERRORS as e:
        raise EsclError(f"The scanner at {url} could not be asked what it "
                        f"can do: {_why(e)}.") from e
    except ET.ParseError as e:
        raise EsclError(f"The answer from {url} is not an eSCL scanner's "
                        f"({e}).") from e
    glass = (_all(root, "PlatenInputCaps") or [None])[0]
    if glass is None:
        raise EsclError(f"The scanner at {url} has no glass to scan from "
                        "(a sheet feeder only is not supported).")
    try:
        bed = tuple(int(int(_text(glass, k)) / UNIT * 254) / 10
                    for k in ("MaxWidth", "MaxHeight"))
    except ValueError:
        raise EsclError(f"The scanner at {url} did not say how large its "
                        "glass is.") from None
    dpis = sorted({int(e.text) for e in _all(glass, "XResolution")
                   if (e.text or "").strip().isdigit()})
    if not dpis:                                # a range in place of a list
        for rng in _all(glass, "XResolutionRange"):
            try:
                lo, hi = int(_text(rng, "Min")), int(_text(rng, "Max"))
            except ValueError:
                continue
            dpis = [d for d in (75, 100, 150, 200, 300, 600, 1200, 2400, 4800)
                    if lo <= d <= hi]
    if not dpis:
        raise EsclError(f"The scanner at {url} did not say which "
                        "resolutions it has.")
    formats = [e.text.strip() for e in _all(glass, "DocumentFormat")
               + _all(glass, "DocumentFormatExt") if e.text]
    return {"name": _text(root, "MakeAndModel", "Network scanner"),
            "bed": bed, "dpis": dpis,
            "modes": [e.text.strip() for e in _all(glass, "ColorMode")
                      if e.text],
            "formats": list(dict.fromkeys(formats))}


def _settings(mode, dpi, area, kind):
    left, top, width, height = (round(v / 25.4 * UNIT) for v in area)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<scan:ScanSettings '
        'xmlns:scan="http://schemas.hp.com/imaging/escl/2011/05/03" '
        'xmlns:pwg="http://www.pwg.org/schemas/2010/12/sm">'
        '<pwg:Version>2.0</pwg:Version>'
        '<pwg:ScanRegions><pwg:ScanRegion>'
        '<pwg:ContentRegionUnits>escl:ThreeHundredthsOfInches'
        '</pwg:ContentRegionUnits>'
        f'<pwg:XOffset>{left}</pwg:XOffset><pwg:YOffset>{top}</pwg:YOffset>'
        f'<pwg:Width>{max(1, width)}</pwg:Width>'
        f'<pwg:Height>{max(1, height)}</pwg:Height>'
        '</pwg:ScanRegion></pwg:ScanRegions>'
        '<pwg:InputSource>Platen</pwg:InputSource>'
        f'<scan:ColorMode>{MODES[mode]}</scan:ColorMode>'
        f'<scan:XResolution>{dpi}</scan:XResolution>'
        f'<scan:YResolution>{dpi}</scan:YResolution>'
        f'<pwg:DocumentFormat>{kind}</pwg:DocumentFormat>'
        f'<scan:DocumentFormatExt>{kind}</scan:DocumentFormatExt>'
        '</scan:ScanSettings>\n').encode("utf-8")


class _PngRows:
    """Counts the rows of a PNG file while it arrives, for the progress:
    the picture's size is in its first chunk, and the unpacked data is one
    byte plus one row of pixels per row."""

    def __init__(self):
        self.buf = b""
        self.unpack = zlib.decompressobj()
        self.total = self.got = 0
        self.ok = True

    def feed(self, data):
        """Take the next piece of the file; returns the part done (0..1),
        or None while that is not known."""
        if not self.ok:
            return None
        self.buf += data
        try:
            if self.total == 0 and len(self.buf) >= 33:
                if self.buf[:8] != b"\x89PNG\r\n\x1a\n":
                    raise ValueError("not a PNG file")
                width, height, depth, colour, _c, _f, interlace = \
                    struct.unpack(">IIBBBBB", self.buf[16:29])
                if interlace:
                    raise ValueError("interlaced")
                samples = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[colour]
                self.total = height * (1 + (width * samples * depth + 7) // 8)
                self.buf = self.buf[8:]
            while self.total and len(self.buf) >= 8:
                size, kind = struct.unpack(">I4s", self.buf[:8])
                if len(self.buf) < size + 12:
                    break
                if kind == b"IDAT":
                    body = self.buf[8:8 + size]
                    while body:                 # 1 MB at a time, then dropped
                        self.got += len(self.unpack.decompress(body, 1 << 20))
                        body = self.unpack.unconsumed_tail
                self.buf = self.buf[size + 12:]
        except (ValueError, KeyError, struct.error, zlib.error):
            self.ok = False
            return None
        return min(1.0, self.got / self.total) if self.total else None


def scan(url, mode="Color", dpi=300, area=(0, 0, 210, 297), kind="image/png",
         progress=None, cancel=None, started=None):
    """Scan `area` (left, top, width, height in mm) of the glass of the
    scanner at `url`; returns the picture as the bytes of a `kind` file.

    `mode` is Color, Gray or Lineart. progress(fraction) is called while
    the picture arrives (PNG only: a JPEG does not say how long it will
    be). `cancel` is a threading.Event: setting it ends the scan, which
    then raises Cancelled. started() is called when the first data
    arrives."""
    body = _settings(mode, dpi, area, kind)
    job, tries = None, 0
    while job is None:
        try:
            with _open(url + "/ScanJobs", data=body, timeout=60) as r:
                job = r.headers.get("Location", "")
        except urllib.error.HTTPError as e:
            # 503: the scanner wakes up, or somebody else is scanning
            if e.code == 503 and tries < BUSY_WAIT:
                tries += 1
                if cancel is None:
                    time.sleep(1)
                elif cancel.wait(1):
                    raise Cancelled("The scan was stopped.") from None
                continue
            if e.code == 503:
                raise EsclError("The scanner is busy: somebody else is "
                                "scanning, or it is still finishing the "
                                "last scan.") from e
            if e.code == 409:
                raise EsclError("The scanner does not take these settings "
                                f"({mode}, {dpi} dpi).") from e
            raise EsclError(f"The scanner refused the scan: {_why(e)}.") from e
        except NET_ERRORS as e:
            raise Unreachable(f"The scanner at {url} was not reached: "
                              f"{_why(e)}.") from e
    # only the path counts: the scanner may name itself in front of it
    path = urllib.parse.urlsplit(job).path.rstrip("/")
    if not path:
        raise EsclError("The scanner took the scan but did not say where "
                        "the picture will be.")
    base = urllib.parse.urlsplit(url)
    job = f"{base.scheme}://{base.netloc}{path}"

    def forget():                               # done, or no longer wanted
        try:
            _open(job, method="DELETE", timeout=10).close()
        except NET_ERRORS:
            pass

    done = threading.Event()
    if cancel is not None:
        def watch():                            # Stop: the scanner ends it
            while not done.is_set():
                if cancel.wait(0.2):
                    forget()
                    return
        threading.Thread(target=watch, daemon=True).start()
    rows = _PngRows() if kind == "image/png" else None
    parts, tries = [], 0
    try:
        while True:
            try:
                with _open(job + "/NextDocument", timeout=FIRST_DATA) as r:
                    while True:
                        piece = r.read1(65536)   # what has come so far
                        if not piece:
                            break
                        if not parts and started:
                            started()
                        parts.append(piece)
                        part = rows.feed(piece) if rows else None
                        if progress and part is not None:
                            progress(part)
                break
            except urllib.error.HTTPError as e:
                if cancel is not None and cancel.is_set():
                    raise Cancelled("The scan was stopped.") from None
                if e.code == 503 and tries < 120 and not parts:
                    tries += 1                  # not ready yet
                    time.sleep(1)
                    continue
                raise EsclError("The scanner sent no picture: "
                                f"{_why(e)}.") from e
            except NET_ERRORS + (ValueError,) as e:
                # also when the answer breaks off in the middle
                if cancel is not None and cancel.is_set():
                    raise Cancelled("The scan was stopped.") from None
                raise EsclError("The connection to the scanner broke off "
                                f"during the scan: {_why(e)}.") from e
        if cancel is not None and cancel.is_set():
            raise Cancelled("The scan was stopped.")
        data = b"".join(parts)
        if not data:
            raise EsclError("The scanner sent an empty picture.")
        return data
    finally:
        done.set()
        if cancel is None or not cancel.is_set():
            forget()
