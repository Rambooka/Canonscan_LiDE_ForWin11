@echo off
rem Creates the Python environment for CanoScan in the .venv folder next to
rem this file and installs what requirements.txt lists. Safe to run again:
rem it then only updates the packages.
setlocal
cd /d "%~dp0"

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY (
    echo Python 3 was not found. Install it from https://www.python.org/downloads/
    echo and tick "Add python.exe to PATH" in its installer, then run this again.
    goto :failed
)

if not exist ".venv\Scripts\python.exe" (
    echo Creating the environment in "%~dp0.venv" ...
    %PY% -m venv .venv
    if errorlevel 1 goto :failed
)

echo Installing the packages from requirements.txt ...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :failed

".venv\Scripts\python.exe" -c "import tkinter, PIL, numpy; print('Python', __import__('sys').version.split()[0], '- Pillow', PIL.__version__, '- numpy', numpy.__version__)"
if errorlevel 1 goto :failed

echo.
echo Done. Start the app with CanoScan.bat.
if not defined CANOSCAN_NO_PAUSE pause
exit /b 0

:failed
echo.
echo Setup did not finish. See the message above.
if not defined CANOSCAN_NO_PAUSE pause
exit /b 1
