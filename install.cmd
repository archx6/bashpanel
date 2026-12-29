@echo off
setlocal
cd /d "%~dp0"
if exist .venv\Scripts\python.exe goto dependencies
python -c "import sys; sys.exit(sys.version_info < (3,12))" >nul 2>&1
if not errorlevel 1 (
  python -m venv .venv || goto fail
) else (
  py -3 -m venv .venv || goto fail
)
:dependencies
.venv\Scripts\python.exe -c "import sys; sys.exit(sys.version_info < (3,12))" || goto fail
.venv\Scripts\python.exe -m pip install -r requirements.txt || goto fail
if /i "%~1"=="--no-launch" exit /b 0
.venv\Scripts\python.exe -m panel shortcut || goto fail
start "" ".venv\Scripts\pythonw.exe" -m panel window
exit /b 0
:fail
echo Setup failed. Check the message above and install Python 3.12 or newer.
pause
exit /b 1
