@echo off
rem Packs the app into one file, dist\CanoScan.exe, that runs on a PC
rem without Python: the window, the scanner driver files (sane\) and the
rem Python packages are all inside. Needs the .venv made by setup.bat.
rem What the packaged app writes (settings, logs, the AI model) goes to
rem %LOCALAPPDATA%\CanoScan (see app_paths.py).
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Run setup.bat first: it makes the .venv this build uses.
    goto :failed
)
".venv\Scripts\python.exe" -c "import PyInstaller" 2>nul
if errorlevel 1 (
    echo Installing PyInstaller into .venv ...
    ".venv\Scripts\python.exe" -m pip install pyinstaller
    if errorlevel 1 goto :failed
)

".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --onefile ^
    --windowed --name CanoScan --icon "%~dp0assets\canoscan.ico" ^
    --add-data "%~dp0sane\bin;sane\bin" ^
    --add-data "%~dp0sane\etc;sane\etc" ^
    --add-data "%~dp0assets\canoscan.ico;assets" ^
    --add-data "%~dp0assets\canoscan.png;assets" ^
    --distpath dist --workpath _build\pyinstaller ^
    --specpath _build\pyinstaller CanoScan.pyw
if errorlevel 1 goto :failed

echo.
echo Done: "%~dp0dist\CanoScan.exe"
if not defined CANOSCAN_NO_PAUSE pause
exit /b 0

:failed
echo.
echo The build did not finish. See the messages above.
if not defined CANOSCAN_NO_PAUSE pause
exit /b 1
