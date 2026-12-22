"""Things to do with a scanned page, after Canon's old CanoScan Toolbox:
read its text (OCR), put it in a new e-mail, open it in another program.

Everything here uses what Windows already has. Nothing is downloaded.
"""
import ctypes
import os
import subprocess
import tempfile
import time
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
foreach ($line in $result.Lines) { $line.Text }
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


def ocr_text(img) -> str:
    """The text Windows can read on a page image ("" if it finds none)."""
    if img.mode not in ("L", "RGB"):
        img = img.convert("L")
    if max(img.size) > OCR_MAX_SIDE:
        f = OCR_MAX_SIDE / max(img.size)
        img = img.resize((round(img.width * f), round(img.height * f)))
    path = _temp_file(img, ".png")
    try:
        env = dict(os.environ, CANOSCAN_OCR_FILE=path)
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
    return r.stdout.decode("utf-8", "replace").replace("\r\n", "\n").strip()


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
