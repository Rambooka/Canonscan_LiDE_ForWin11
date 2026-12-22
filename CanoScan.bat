@echo off
rem Opens the CanoScan window, with the .venv environment if setup.bat made
rem one and with the system's Python otherwise. No console window stays open.
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" CanoScan.pyw
) else (
    start "" pythonw CanoScan.pyw
)
