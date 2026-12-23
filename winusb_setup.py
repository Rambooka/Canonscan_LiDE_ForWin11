"""Gives the supported CanoScan scanners Windows' own WinUSB driver, without
Device Manager.

It does by program what CLAUDE.md describes by hand (Update driver > Let me
pick > Universal Serial Bus devices > WinUsb Device): it selects the
"WinUsb Device" entry of the winusb.inf that ships with Windows and installs
it on each connected scanner listed in SUPPORTED. Nothing is downloaded and no driver file is added.

Windows only lets an administrator do this, so install_elevated() restarts
this file through the Windows permission prompt (UAC) and waits for it.

    python winusb_setup.py              show what the scanner uses now
    python winusb_setup.py --check      also show the driver that would be used
    python winusb_setup.py --install    install (asks for administrator rights)
"""
import argparse
import ctypes
import json
import os
import sys
from ctypes import POINTER, byref, c_void_p, c_wchar_p, sizeof
from ctypes import wintypes as wt
from pathlib import Path

import scanner_models
from app_paths import APP_DIR, FROZEN, LOG_DIR

RESULT = LOG_DIR / "winusb-install.json"
SUPPORTED = {scanner_models.hwid(pid): name      # USB hardware id -> model
             for _key, pid, name, _backend, _also in scanner_models.SCANNERS}
WINUSB_INF = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "INF" / "winusb.inf"

DIGCF_PRESENT, DIGCF_ALLCLASSES = 0x2, 0x4
SPDRP_DEVICEDESC, SPDRP_SERVICE, SPDRP_CLASS, SPDRP_CLASSGUID = 0, 4, 7, 8
SPDIT_CLASSDRIVER = 1
DI_ENUMSINGLEINF = 0x00010000
DI_FLAGSEX_ALLOWEXCLUDEDDRVS = 0x00000800
ERROR_CANCELLED = 1223
SEE_MASK_NOCLOSEPROCESS = 0x40
INVALID_HANDLE = c_void_p(-1).value


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD),
                ("Data4", ctypes.c_ubyte * 8)]

    def __str__(self):
        d = bytes(self.Data4).hex()
        return (f"{{{self.Data1:08x}-{self.Data2:04x}-{self.Data3:04x}-"
                f"{d[:4]}-{d[4:]}}}")


class DEVINFO(ctypes.Structure):                 # SP_DEVINFO_DATA
    _fields_ = [("cbSize", wt.DWORD), ("ClassGuid", GUID),
                ("DevInst", wt.DWORD), ("Reserved", c_void_p)]


class DRVINFO(ctypes.Structure):                 # SP_DRVINFO_DATA_V2_W
    _fields_ = [("cbSize", wt.DWORD), ("DriverType", wt.DWORD),
                ("Reserved", c_void_p), ("Description", ctypes.c_wchar * 256),
                ("MfgName", ctypes.c_wchar * 256),
                ("ProviderName", ctypes.c_wchar * 256),
                ("DriverDate", wt.FILETIME),
                ("DriverVersion", ctypes.c_ulonglong)]


class PARAMS(ctypes.Structure):                  # SP_DEVINSTALL_PARAMS_W
    _fields_ = [("cbSize", wt.DWORD), ("Flags", wt.DWORD),
                ("FlagsEx", wt.DWORD), ("hwndParent", c_void_p),
                ("InstallMsgHandler", c_void_p),
                ("InstallMsgHandlerContext", c_void_p),
                ("FileQueue", c_void_p), ("ClassInstallReserved", c_void_p),
                ("Reserved", wt.DWORD), ("DriverPath", ctypes.c_wchar * 260)]


class SHELLEXECUTEINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("fMask", wt.ULONG), ("hwnd", c_void_p),
                ("lpVerb", c_wchar_p), ("lpFile", c_wchar_p),
                ("lpParameters", c_wchar_p), ("lpDirectory", c_wchar_p),
                ("nShow", ctypes.c_int), ("hInstApp", c_void_p),
                ("lpIDList", c_void_p), ("lpClass", c_wchar_p),
                ("hkeyClass", c_void_p), ("dwHotKey", wt.DWORD),
                ("hIcon", c_void_p), ("hProcess", c_void_p)]


def _setupapi():
    s = ctypes.WinDLL("setupapi", use_last_error=True)
    dev, drv = POINTER(DEVINFO), POINTER(DRVINFO)
    sig = {
        "SetupDiGetClassDevsW": (c_void_p, [c_void_p, c_wchar_p, c_void_p,
                                            wt.DWORD]),
        "SetupDiCreateDeviceInfoList": (c_void_p, [c_void_p, c_void_p]),
        "SetupDiOpenDeviceInfoW": (wt.BOOL, [c_void_p, c_wchar_p, c_void_p,
                                             wt.DWORD, dev]),
        "SetupDiEnumDeviceInfo": (wt.BOOL, [c_void_p, wt.DWORD, dev]),
        "SetupDiGetDeviceInstanceIdW": (wt.BOOL, [c_void_p, dev, c_wchar_p,
                                                  wt.DWORD, POINTER(wt.DWORD)]),
        "SetupDiGetDeviceRegistryPropertyW": (
            wt.BOOL, [c_void_p, dev, wt.DWORD, POINTER(wt.DWORD), c_void_p,
                      wt.DWORD, POINTER(wt.DWORD)]),
        "SetupDiSetDeviceRegistryPropertyW": (
            wt.BOOL, [c_void_p, dev, wt.DWORD, c_void_p, wt.DWORD]),
        "SetupDiGetDeviceInstallParamsW": (wt.BOOL, [c_void_p, dev,
                                                     POINTER(PARAMS)]),
        "SetupDiSetDeviceInstallParamsW": (wt.BOOL, [c_void_p, dev,
                                                     POINTER(PARAMS)]),
        "SetupDiBuildDriverInfoList": (wt.BOOL, [c_void_p, dev, wt.DWORD]),
        "SetupDiEnumDriverInfoW": (wt.BOOL, [c_void_p, dev, wt.DWORD,
                                             wt.DWORD, drv]),
        "SetupDiSetSelectedDriverW": (wt.BOOL, [c_void_p, dev, drv]),
        "SetupDiGetINFClassW": (wt.BOOL, [c_wchar_p, POINTER(GUID), c_wchar_p,
                                          wt.DWORD, POINTER(wt.DWORD)]),
        "SetupDiDestroyDeviceInfoList": (wt.BOOL, [c_void_p]),
    }
    for name, (res, args) in sig.items():
        f = getattr(s, name)
        f.restype, f.argtypes = res, args
    return s


def _fail(what):
    code = ctypes.get_last_error()
    return OSError(f"{what} failed: {ctypes.FormatError(code).strip()} "
                   f"(Windows error {code & 0xFFFFFFFF:#x})")


def _prop(s, devs, dev, prop):
    buf = ctypes.create_unicode_buffer(1024)
    ok = s.SetupDiGetDeviceRegistryPropertyW(devs, byref(dev), prop, None, buf,
                                             sizeof(buf), None)
    return buf.value if ok else ""


def scanners():
    """Every connected supported scanner:
    [(instance id, model name, driver service or "")].

    The service is "WINUSB" once the driver is in place, "" when Windows has
    no driver for the scanner on this port. Needs no administrator rights.
    """
    s = _setupapi()
    devs = s.SetupDiGetClassDevsW(None, "USB", None,
                                  DIGCF_PRESENT | DIGCF_ALLCLASSES)
    if devs in (None, INVALID_HANDLE):
        raise _fail("Listing USB devices")
    found = []
    try:
        dev = DEVINFO(cbSize=sizeof(DEVINFO))
        i = 0
        while s.SetupDiEnumDeviceInfo(devs, i, byref(dev)):
            i += 1
            inst = ctypes.create_unicode_buffer(512)
            if not s.SetupDiGetDeviceInstanceIdW(devs, byref(dev), inst, 512,
                                                 None):
                continue
            hwid = inst.value.upper().rpartition("\\")[0]
            if hwid in SUPPORTED:
                found.append((inst.value, SUPPORTED[hwid],
                              _prop(s, devs, dev, SPDRP_SERVICE)))
    finally:
        s.SetupDiDestroyDeviceInfoList(devs)
    return found


def has_winusb(service):
    return service.upper() == "WINUSB"


def _open(s, instance):
    devs = s.SetupDiCreateDeviceInfoList(None, None)
    if devs in (None, INVALID_HANDLE):
        raise _fail("Opening the device list")
    dev = DEVINFO(cbSize=sizeof(DEVINFO))
    if not s.SetupDiOpenDeviceInfoW(devs, instance, None, 0, byref(dev)):
        err = _fail("Opening the scanner")
        s.SetupDiDestroyDeviceInfoList(devs)
        raise err
    return devs, dev


def _winusb_driver(s, devs, dev):
    """The "WinUsb Device" entry of Windows' winusb.inf for this device, or
    None. Only reads; changes nothing on the PC."""
    p = PARAMS(cbSize=sizeof(PARAMS))
    if not s.SetupDiGetDeviceInstallParamsW(devs, byref(dev), byref(p)):
        raise _fail("Reading the install settings")
    p.Flags |= DI_ENUMSINGLEINF                  # look in winusb.inf only
    p.FlagsEx |= DI_FLAGSEX_ALLOWEXCLUDEDDRVS
    p.DriverPath = str(WINUSB_INF)
    if not s.SetupDiSetDeviceInstallParamsW(devs, byref(dev), byref(p)):
        raise _fail("Choosing winusb.inf")
    if not s.SetupDiBuildDriverInfoList(devs, byref(dev), SPDIT_CLASSDRIVER):
        raise _fail("Reading winusb.inf")
    i = 0
    while True:
        drv = DRVINFO(cbSize=sizeof(DRVINFO))
        if not s.SetupDiEnumDriverInfoW(devs, byref(dev), SPDIT_CLASSDRIVER,
                                        i, byref(drv)):
            return None
        if "winusb" in drv.Description.lower().replace(" ", ""):
            return drv
        i += 1


def check():
    """What install() would use, without changing anything:
    [(instance id, service, driver description or None)]."""
    s = _setupapi()
    out = []
    for inst, _name, service in scanners():
        devs, dev = _open(s, inst)
        try:
            drv = _winusb_driver(s, devs, dev)
            out.append((inst, service, drv and
                        f"{drv.Description} ({drv.ProviderName})"))
        finally:
            s.SetupDiDestroyDeviceInfoList(devs)
    return out


def _set_class_like_inf(s, devs, dev):
    """Put the device in winusb.inf's device class ("Universal Serial Bus
    devices"), as picking that class in Device Manager does."""
    guid, name = GUID(), ctypes.create_unicode_buffer(64)
    if not s.SetupDiGetINFClassW(str(WINUSB_INF), byref(guid), name, 64, None):
        raise _fail("Reading the class of winusb.inf")
    buf = ctypes.create_unicode_buffer(str(guid))
    if not s.SetupDiSetDeviceRegistryPropertyW(devs, byref(dev),
                                               SPDRP_CLASSGUID, buf,
                                               sizeof(buf)):
        raise _fail("Setting the device class")
    buf = ctypes.create_unicode_buffer(name.value)   # Windows may refuse this
    s.SetupDiSetDeviceRegistryPropertyW(devs, byref(dev), SPDRP_CLASS, buf,
                                        sizeof(buf))  # one; the GUID decides


def install(force=False):
    """Install WinUSB on every connected supported scanner that lacks it (all
    of them with force). Must run as administrator. Returns a result dict."""
    if not ctypes.windll.shell32.IsUserAnAdmin():
        return {"ok": False, "message": "Administrator rights are needed."}
    if sizeof(c_void_p) != 8 and "PROGRAMFILES(X86)" in os.environ:
        return {"ok": False, "message": "Run this with 64-bit Python."}
    if not WINUSB_INF.exists():
        return {"ok": False, "message": f"{WINUSB_INF} is missing."}
    s = _setupapi()
    newdev = ctypes.WinDLL("newdev", use_last_error=True)
    newdev.DiInstallDevice.restype = wt.BOOL
    newdev.DiInstallDevice.argtypes = [c_void_p, c_void_p, POINTER(DEVINFO),
                                       POINTER(DRVINFO), wt.DWORD,
                                       POINTER(wt.BOOL)]
    found = scanners()
    if not found:
        return {"ok": False, "message": "No supported scanner is connected."}
    done, reboot_needed = [], False
    for inst, name, service in found:
        if has_winusb(service) and not force:
            continue
        devs, dev = _open(s, inst)
        try:
            drv = _winusb_driver(s, devs, dev)
            if drv is None:                      # class mismatch: set it, retry
                _set_class_like_inf(s, devs, dev)
                s.SetupDiDestroyDeviceInfoList(devs)
                devs, dev = _open(s, inst)
                drv = _winusb_driver(s, devs, dev)
            if drv is None:
                return {"ok": False, "message":
                        "Windows did not offer its WinUsb Device driver for "
                        f"the {name}."}
            if not s.SetupDiSetSelectedDriverW(devs, byref(dev), byref(drv)):
                raise _fail("Selecting the WinUSB driver")
            reboot = wt.BOOL(False)
            if not newdev.DiInstallDevice(None, devs, byref(dev), byref(drv),
                                          0, byref(reboot)):
                raise _fail("Installing the WinUSB driver")
            done.append(name)
            reboot_needed = reboot_needed or bool(reboot.value)
        finally:
            s.SetupDiDestroyDeviceInfoList(devs)
    now = scanners()
    ok = bool(now) and all(has_winusb(svc) for _i, _n, svc in now)
    if ok:
        msg = (f"The WinUSB driver is installed for the {' and the '.join(done)}"
               " on this USB port." if done else
               "The WinUSB driver was already installed on this USB port.")
        if reboot_needed:
            msg += " Windows asks for a restart to finish."
    else:
        msg = ("Windows accepted the driver, but the scanner does not show "
               "it yet. Unplug the scanner, plug it back in and check again.")
    return {"ok": ok, "installed": len(done), "reboot": reboot_needed,
            "message": msg}


def install_elevated(force=False):
    """Run install() as administrator through the Windows permission prompt
    and wait for it. Returns its result dict; {"cancelled": True} if the
    prompt was declined."""
    try:
        RESULT.parent.mkdir(parents=True, exist_ok=True)
        RESULT.unlink(missing_ok=True)
    except OSError:
        pass
    exe = Path(sys.executable)
    if FROZEN:                         # CanoScan.exe runs this file itself
        quiet = exe
        args = f'--winusb --install --result "{RESULT}"'
    else:
        quiet = exe.with_name("pythonw.exe")     # no console window
        args = f'"{Path(__file__).resolve()}" --install --result "{RESULT}"'
    if force:
        args += " --force"
    info = SHELLEXECUTEINFO(cbSize=sizeof(SHELLEXECUTEINFO),
                            fMask=SEE_MASK_NOCLOSEPROCESS, lpVerb="runas",
                            lpFile=str(quiet if quiet.exists() else exe),
                            lpParameters=args, lpDirectory=str(APP_DIR),
                            nShow=0)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [POINTER(SHELLEXECUTEINFO)]
    if not shell32.ShellExecuteExW(byref(info)):
        if ctypes.get_last_error() == ERROR_CANCELLED:
            return {"ok": False, "cancelled": True, "message":
                    "Nothing was changed: administrator permission was not "
                    "given."}
        raise _fail("Asking for administrator rights")
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.WaitForSingleObject.argtypes = [c_void_p, wt.DWORD]
    k32.CloseHandle.argtypes = [c_void_p]
    k32.WaitForSingleObject(info.hProcess, 0xFFFFFFFF)
    k32.CloseHandle(info.hProcess)
    try:
        return json.loads(RESULT.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"ok": False, "message":
                "The installer stopped without reporting a result."}


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true",
                    help="show the driver that would be installed")
    ap.add_argument("--install", action="store_true",
                    help="install the WinUSB driver for the scanner")
    ap.add_argument("--force", action="store_true",
                    help="reinstall even where WinUSB is already in place")
    ap.add_argument("--result", help=argparse.SUPPRESS)
    a = ap.parse_args()

    def say(*text):
        if sys.stdout:                           # none under pythonw
            print(*text)

    if a.install:
        try:
            if ctypes.windll.shell32.IsUserAnAdmin():
                res = install(a.force)
            else:
                res = install_elevated(a.force)
        except OSError as e:
            res = {"ok": False, "message": str(e)}
        if a.result:
            Path(a.result).write_text(json.dumps(res), encoding="utf-8")
        say(res["message"])
        return 0 if res["ok"] else 1
    found = scanners()
    if not found:
        say("No supported scanner is connected.")
        return 1
    for inst, name, service in found:
        say(f"{name}  {inst}")
        say("  driver:", service or "none (WinUSB not installed on this port)")
    if a.check:
        for inst, _service, drv in check():
            say(f"  would install: {drv or 'nothing found in winusb.inf'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
