@echo off
rem Builds dist\DriveHub.exe - a single file you can pin to taskbar / Start.
cd /d "%~dp0"
if not exist .venv call run.bat
.venv\Scripts\python -m pip install -q pyinstaller
.venv\Scripts\pyinstaller --noconfirm --onefile --windowed --name DriveHub --add-data "static;static" app.py
echo.
echo Done: dist\DriveHub.exe
pause
