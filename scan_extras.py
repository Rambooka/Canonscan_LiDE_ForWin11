"""Things to do with a scanned page, after Canon's old CanoScan Toolbox:
read its text (OCR), put it in a new e-mail, open it in another program.

Everything here uses what Windows already has. Nothing is downloaded.
"""
import ctypes
import io
import os
import subprocess
import tempfile
import time
import zlib
from pathlib import Path

NO_WINDOW = 0x08000000               # CREATE_NO_WINDOW
OCR_MAX_SIDE = 4000                  # Windows' OCR refuses images over 10000 px

# Windows 10/11 ship a text recogniser (Windows.Media.Ocr). Windows
# PowerShell 5.1 can call it; this prints the lines it finds as UTF-8.
_OCR_PS = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, $type) {
    $task = $asTask.MakeGenericMethod($type).Invoke($null, @($op))
    $task.Wait(-1) | Out-Null
    $task.Result
}
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($env:CANOSCAN_OCR_FILE)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { Write-Error 'NO_OCR_LANGUAGE'; exit 3 }
$result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
if ($env:CANOSCAN_OCR_WORDS) {
    # one line per word: W, left, top, width, height (pixels), text
    foreach ($line in $result.Lines) {
        'L'
        foreach ($w in $line.Words) {
            $r = $w.BoundingRect
            "W`t{0}`t{1}`t{2}`t{3}`t{4}" -f [int]$r.X, [int]$r.Y, [int]$r.Width, [int]$r.Height, $w.Text
        }
    }
} else {
    foreach ($line in $result.Lines) { $line.Text }
}
"""


class ExtraError(RuntimeError):
    pass


def _temp_file(img, suffix, dpi=None):
    fd, path = tempfile.mkstemp(prefix=time.strftime("scan-%Y%m%d-%H%M%S-"),
                                suffix=suffix)
    os.close(fd)
    if img.mode == "1" and suffix == ".jpg":
        img = img.convert("L")
    img.save(path, **({"dpi": (dpi, dpi)} if dpi else {}))
    return path


def _ocr(img, words=False):
    """Run Windows' text recognition on a page: (output, scale), where
    scale is how much the picture was shrunk for it."""
    if img.mode not in ("L", "RGB"):
        img = img.convert("L")
    scale = 1.0
    if max(img.size) > OCR_MAX_SIDE:
        scale = OCR_MAX_SIDE / max(img.size)
        img = img.resize((round(img.width * scale), round(img.height * scale)))
    path = _temp_file(img, ".png")
    try:
        env = dict(os.environ, CANOSCAN_OCR_FILE=path)
        env.pop("CANOSCAN_OCR_WORDS", None)
        if words:
            env["CANOSCAN_OCR_WORDS"] = "1"
        r = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
             _OCR_PS], env=env, capture_output=True, timeout=180,
            creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        raise ExtraError(f"Could not start Windows' text recognition: {e}")
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    if r.returncode != 0:
        err = r.stderr.decode("utf-8", "replace")
        if "NO_OCR_LANGUAGE" in err:
            raise ExtraError(
                "Windows has no text-recognition language installed. Add "
                "one under Settings > Time & language > Language & region "
                "(a language pack with 'Optical character recognition').")
        raise ExtraError("Windows' text recognition failed:\n"
                         + (err.strip().splitlines() or ["unknown error"])[0])
    return r.stdout.decode("utf-8", "replace").replace("\r\n", "\n"), scale


def ocr_text(img) -> str:
    """The text Windows can read on a page image ("" if it finds none)."""
    return _ocr(img)[0].strip()


def ocr_words(img):
    """The words on a page with where they are: a list of lines, each a
    list of (text, left, top, width, height) in pixels of `img`."""
    out, scale = _ocr(img, words=True)
    lines = []
    for row in out.split("\n"):
        if row == "L":
            lines.append([])
        elif row.startswith("W\t") and lines:
            part = row.split("\t", 5)
            if len(part) == 6 and part[5].strip():
                box = [int(v) / scale for v in part[1:5]]
                lines[-1].append((part[5].strip(), *box))
    return [line for line in lines if line]


# ---- searchable PDF: the scan as a picture, its text invisibly on top ----

# widths of Helvetica's characters 32..126, in 1/1000 of the font size
_HELV = (278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333,
         278, 278, 556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 278, 278,
         584, 584, 584, 556, 1015, 667, 667, 722, 722, 667, 611, 778, 722, 278,
         500, 667, 556, 833, 722, 778, 667, 778, 722, 667, 611, 722, 667, 944,
         667, 667, 611, 278, 278, 278, 469, 556, 333, 556, 556, 500, 556, 556,
         278, 556, 556, 222, 222, 500, 222, 833, 556, 556, 556, 556, 333, 500,
         278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584)


def _text_layer(lines, dpi, page_h):
    """PDF drawing commands that put each word, invisible, where it is."""
    k = 72.0 / dpi
    out = ["BT", "3 Tr"]                   # 3 = neither filled nor stroked
    for line in lines:
        tall = sorted(w[4] for w in line)[len(line) // 2]
        size = max(2.0, tall * k * 1.2)
        base = max(w[2] + w[4] for w in line)      # bottom of the line
        for text, x, y, w, h in line:
            raw = (text + " ").encode("cp1252", "replace")
            natural = sum(_HELV[c - 32] if 32 <= c <= 126 else 556
                          for c in raw[:-1]) / 1000 * size
            stretch = max(10, min(1000, 100 * w * k / max(natural, 0.1)))
            safe = raw.replace(b"\\", b"\\\\").replace(
                b"(", b"\\(").replace(b")", b"\\)").decode("latin-1")
            out.append(f"/F1 {size:.2f} Tf {stretch:.1f} Tz "
                       f"1 0 0 1 {x * k:.2f} {page_h - base * k + 0.2 * size:.2f}"
                       f" Tm ({safe}) Tj")
    out.append("ET")
    return "\n".join(out)


def save_searchable_pdf(pages, path, progress=None, read=ocr_words):
    """Save pages [(image, dpi)] as a PDF whose text can be searched,
    selected and copied: Windows reads each page, and the words are laid
    invisibly over the picture. Returns the number of words found.

    The text is stored in Western (cp1252) letters; others become '?'."""
    objects = [None, None, (b"<< /Type /Font /Subtype /Type1 /BaseFont "
                            b"/Helvetica /Encoding /WinAnsiEncoding >>")]
    kids, found = [], 0
    for n, (img, dpi) in enumerate(pages):
        if img.mode not in ("1", "L", "RGB"):
            img = img.convert("RGB")
        lines = read(img)
        found += sum(len(line) for line in lines)
        w, h = img.width * 72.0 / dpi, img.height * 72.0 / dpi
        if img.mode == "1":                # black & white: kept exactly
            data = zlib.compress(img.tobytes(), 9)
            kind = "/DeviceGray /BitsPerComponent 1 /Filter /FlateDecode"
        else:
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=90)
            data = buf.getvalue()
            kind = ("/DeviceGray" if img.mode == "L" else "/DeviceRGB") + \
                " /BitsPerComponent 8 /Filter /DCTDecode"
        draw = (f"q {w:.2f} 0 0 {h:.2f} 0 0 cm /Im0 Do Q\n"
                + _text_layer(lines, dpi, h)).encode("latin-1")
        draw = zlib.compress(draw)
        first = len(objects) + 1           # this page's object number
        kids.append(first)
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {w:.2f} {h:.2f}] "
            f"/Contents {first + 1} 0 R /Resources << /Font << /F1 3 0 R >> "
            f"/XObject << /Im0 {first + 2} 0 R >> >> >>".encode())
        objects.append(b"<< /Length %d /Filter /FlateDecode >>\nstream\n"
                       % len(draw) + draw + b"\nendstream")
        objects.append(
            f"<< /Type /XObject /Subtype /Image /Width {img.width} /Height "
            f"{img.height} /ColorSpace {kind} /Length {len(data)} >>\n"
            "stream\n".encode() + data + b"\nendstream")
        if progress:
            progress(100 * (n + 1) / len(pages))
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[1] = ("<< /Type /Pages /Count %d /Kids [%s] >>" % (
        len(kids), " ".join(f"{k} 0 R" for k in kids))).encode()
    with open(path, "wb") as f:
        f.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        where = []
        for i, body in enumerate(objects, 1):
            where.append(f.tell())
            f.write(b"%d 0 obj\n" % i + body + b"\nendobj\n")
        start = f.tell()
        f.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
        for pos in where:
            f.write(b"%010d 00000 n \n" % pos)
        f.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
                % (len(objects) + 1, start))
    return found


# ---- clipboard ----

def _dib(img) -> bytes:
    """A picture as Windows keeps it on the clipboard: a BMP file without
    its 14-byte file header."""
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "BMP")
    return buf.getvalue()[14:]


def copy_image(img, window=None):
    """Put a picture on the Windows clipboard, for pasting elsewhere.
    `window` is the handle of the window that does it, if there is one."""
    data = _dib(img)
    k32, u32 = ctypes.windll.kernel32, ctypes.windll.user32
    k32.GlobalAlloc.restype = ctypes.c_void_p
    k32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalLock.argtypes = [ctypes.c_void_p]
    k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    k32.GlobalFree.argtypes = [ctypes.c_void_p]
    u32.OpenClipboard.argtypes = [ctypes.c_void_p]
    u32.SetClipboardData.restype = ctypes.c_void_p
    u32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    handle = k32.GlobalAlloc(0x0002, len(data))        # GMEM_MOVEABLE
    if not handle:
        raise ExtraError("Not enough memory to copy the page.")
    ctypes.memmove(k32.GlobalLock(handle), data, len(data))
    k32.GlobalUnlock(handle)
    for _ in range(10):                    # another program may hold it
        if u32.OpenClipboard(window):
            break
        time.sleep(0.05)
    else:
        k32.GlobalFree(handle)
        raise ExtraError("Windows did not let the clipboard be opened. "
                         "Another program may be using it; try again.")
    try:
        u32.EmptyClipboard()
        if not u32.SetClipboardData(8, handle):        # CF_DIB
            k32.GlobalFree(handle)
            raise ExtraError("Windows did not accept the picture.")
    finally:
        u32.CloseClipboard()


def open_in_app(img, dpi=None) -> str:
    """Open the page in the program Windows uses for PNG pictures."""
    path = _temp_file(img, ".png", dpi)
    os.startfile(path)
    return path


# ---- e-mail: Simple MAPI, the "Send to > Mail recipient" mechanism ----

class _MapiFile(ctypes.Structure):
    _fields_ = [("ulReserved", ctypes.c_ulong), ("flFlags", ctypes.c_ulong),
                ("nPosition", ctypes.c_ulong), ("lpszPathName", ctypes.c_char_p),
                ("lpszFileName", ctypes.c_char_p), ("lpFileType", ctypes.c_void_p)]


class _MapiMessage(ctypes.Structure):
    _fields_ = [("ulReserved", ctypes.c_ulong), ("lpszSubject", ctypes.c_char_p),
                ("lpszNoteText", ctypes.c_char_p),
                ("lpszMessageType", ctypes.c_char_p),
                ("lpszDateReceived", ctypes.c_char_p),
                ("lpszConversationID", ctypes.c_char_p),
                ("flFlags", ctypes.c_ulong), ("lpOriginator", ctypes.c_void_p),
                ("nRecipCount", ctypes.c_ulong), ("lpRecips", ctypes.c_void_p),
                ("nFileCount", ctypes.c_ulong),
                ("lpFiles", ctypes.POINTER(_MapiFile))]


def mail_file(path, subject="Scan"):
    """Open a new message in the default mail program with `path` attached.
    The user writes and sends it; nothing is sent from here.

    Needs a mail program that registers with Windows (classic Outlook,
    Thunderbird...). Raises ExtraError when there is none or it refuses."""
    path = str(Path(path).resolve())
    try:
        mapi = ctypes.WinDLL("mapi32")
        send = mapi.MAPISendMail
    except (OSError, AttributeError):
        raise ExtraError("Windows has no mail program set up for this.")
    send.restype = ctypes.c_ulong
    send.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                     ctypes.POINTER(_MapiMessage), ctypes.c_ulong,
                     ctypes.c_ulong]
    enc = "mbcs"
    attach = _MapiFile(nPosition=0xFFFFFFFF,
                       lpszPathName=path.encode(enc, "replace"),
                       lpszFileName=os.path.basename(path).encode(enc, "replace"))
    msg = _MapiMessage(lpszSubject=subject.encode(enc, "replace"),
                       lpszNoteText=b"", nFileCount=1,
                       lpFiles=ctypes.pointer(attach))
    MAPI_LOGON_UI, MAPI_DIALOG = 0x1, 0x8
    cwd = os.getcwd()                # MAPI clients like to change it
    try:
        rc = send(None, None, ctypes.byref(msg), MAPI_LOGON_UI | MAPI_DIALOG, 0)
    finally:
        os.chdir(cwd)
    if rc not in (0, 1):             # 1 = the user closed the message
        raise ExtraError("The mail program did not open a new message "
                         f"(MAPI error {rc}).")
