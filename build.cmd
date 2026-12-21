@echo off
setlocal
cd /d "%~dp0"
set "PYTHON=%~dp0.venv\Scripts\python.exe"
if not exist "%PYTHON%" (
    echo Create .venv and install requirements-desktop.txt first.
    exit /b 1
)
if not exist build mkdir build
"%PYTHON%" -c "from desktop import application, logo; app=application(['icon','-platform','offscreen']); assert logo().pixmap(256,256).save('build/icon.ico','ICO')"
if errorlevel 1 exit /b 1
"%PYTHON%" -m PyInstaller --noconfirm --onefile --windowed --name Ya2Spotify --specpath build --icon icon.ico --add-data "..\fonts:fonts" --log-level WARN desktop.py
exit /b %errorlevel%
