"""Where the app's files are.

Run from source, everything is in the project folder. Packaged as
CanoScan.exe (PyInstaller, see build_exe.bat) the program's own files are
unpacked to a temporary folder at each start, so what must last (settings,
logs, the AI model) goes to %LOCALAPPDATA%\\CanoScan instead.
"""
import os
import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))
if FROZEN:
    APP_DIR = Path(sys.executable).resolve().parent      # where the .exe is
    BUNDLE = Path(getattr(sys, "_MEIPASS", APP_DIR))     # its unpacked files
    DATA_DIR = Path(os.environ.get("LOCALAPPDATA")
                    or Path.home() / "AppData" / "Local") / "CanoScan"
else:
    APP_DIR = BUNDLE = DATA_DIR = Path(__file__).resolve().parent

SANE_ROOT = BUNDLE / "sane"          # scanimage, its DLLs and config; /tmp
ASSETS = BUNDLE / "assets"
# plustek's calibration files, settings.json, caps.json, timings.json
HOME_DIR = (DATA_DIR if FROZEN else SANE_ROOT) / "home"
LOG_DIR = DATA_DIR / "Log"           # app log, driver logs and driver dumps
MODEL_DIR = DATA_DIR / "models"      # the AI model for removing objects
