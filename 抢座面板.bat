@echo off
cd /d "%~dp0"
python gui.py
if errorlevel 1 (
  echo.
  echo Failed to start. Copy the error above and send it to me.
  pause
)
