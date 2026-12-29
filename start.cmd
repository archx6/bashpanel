@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  call install.cmd
  exit /b
)
start "" ".venv\Scripts\pythonw.exe" -m panel window
