@echo off
cd /d "%~dp0"
echo ================================================
echo  Cleanup: remove temp cert, fix system proxy
echo  Add --purge to also delete login ticket and logs
echo ================================================
echo.
python cleanup.py %*
echo.
pause
