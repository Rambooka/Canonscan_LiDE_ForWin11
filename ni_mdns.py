"""Turn the "NI mDNS Responder" service of National Instruments software off
and on again (Tools menu of the window).

That service takes the mDNS port (UDP 5353) on the PC's network address.
While it runs, Windows' own mDNS gets no answers: Settings > Printers &
scanners > Add device finds no scanner or printer in the network, and names
ending in .local do not resolve. The app's own search (escl.discover) is not
affected; this is for adding the network scanner to Windows itself.

Windows only lets an administrator change a service, so set_enabled() runs
PowerShell through the Windows permission prompt.

    python ni_mdns.py           show the state of the service
    python ni_mdns.py off       stop it and keep it from starting
    python ni_mdns.py on        start it, and with Windows from now on
"""
import ctypes
import re
import subprocess
import sys
from ctypes import POINTER, byref, c_void_p, sizeof
from ctypes import wintypes as wt

from winusb_setup import (ERROR_CANCELLED, SEE_MASK_NOCLOSEPROCESS,
                          SHELLEXECUTEINFO)

SERVICE = "nimDNSResponder"
NAME = "NI mDNS Responder"
NO_WINDOW = 0x08000000                           # CREATE_NO_WINDOW
OFF = (f"Stop-Service {SERVICE} -Force; "
       f"Set-Service {SERVICE} -StartupType Disabled")
ON = (f"Set-Service {SERVICE} -StartupType Automatic; "
      f"Start-Service {SERVICE}")


def _sc(verb):
    """Output of "sc <verb> <service>", or None when there is no such
    service. sc's words follow Windows' language, its numbers do not."""
    try:
        r = subprocess.run(["sc.exe", verb, SERVICE], capture_output=True,
                           text=True, errors="replace",
                           creationflags=NO_WINDOW, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def state():
    """{"installed", "running", "disabled"} of the service; needs no
    administrator rights."""
    query, conf = _sc("query"), _sc("qc")
    if query is None or conf is None:
        return {"installed": False, "running": False, "disabled": False}
    run = re.search(r"STATE\s*:\s*(\d+)", query)
    start = re.search(r"START_TYPE\s*:\s*(\d+)", conf)
    return {"installed": True,
            "running": bool(run) and run.group(1) != "1",      # 1 = stopped
            "disabled": bool(start) and start.group(1) == "4"}


def is_off(st):
    return not st["running"] and st["disabled"]


def set_enabled(on):
    """Turn the service on or off as administrator and wait for it. Returns
    {"ok", "message"}, with "cancelled" if the permission prompt was
    declined."""
    info = SHELLEXECUTEINFO(
        cbSize=sizeof(SHELLEXECUTEINFO), fMask=SEE_MASK_NOCLOSEPROCESS,
        lpVerb="runas", lpFile="powershell.exe",
        lpParameters="-NoProfile -NonInteractive -WindowStyle Hidden "
                     f'-Command "{ON if on else OFF}"', nShow=0)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [POINTER(SHELLEXECUTEINFO)]
    if not shell32.ShellExecuteExW(byref(info)):
        if ctypes.get_last_error() == ERROR_CANCELLED:
            return {"ok": False, "cancelled": True, "message":
                    "Nothing was changed: administrator permission was not "
                    "given."}
        raise ctypes.WinError(ctypes.get_last_error())
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.WaitForSingleObject.argtypes = [c_void_p, wt.DWORD]
    k32.CloseHandle.argtypes = [c_void_p]
    k32.WaitForSingleObject(info.hProcess, 60000)
    k32.CloseHandle(info.hProcess)
    st = state()                       # what counts is what the service does
    if on:
        ok = st["running"] and not st["disabled"]
        msg = (f"{NAME} is running again and starts with Windows."
               if ok else f"{NAME} could not be started.")
    else:
        ok = is_off(st)
        msg = (f"{NAME} is stopped and will not start with Windows. Windows "
               "can now find scanners and printers in the network: Settings "
               "> Bluetooth & devices > Printers & scanners > Add device."
               if ok else f"{NAME} could not be turned off.")
    return {"ok": ok, "message": msg}


def main():
    if sys.argv[1:] in (["on"], ["off"]):
        if not state()["installed"]:
            print(f"{NAME} is not installed on this PC.")
            return 1
        res = set_enabled(sys.argv[1] == "on")
        print(res["message"])
        return 0 if res["ok"] else 1
    st = state()
    print(f"{NAME}: " + ("not installed" if not st["installed"] else
                         f"{'running' if st['running'] else 'stopped'}, "
                         f"{'disabled' if st['disabled'] else 'enabled'}"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
