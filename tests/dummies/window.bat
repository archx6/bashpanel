@echo off
cd /d "%~dp0"
"%DUMMY_PY%" service.py %1 %2
pause
