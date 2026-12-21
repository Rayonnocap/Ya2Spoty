@echo off
setlocal
set "PYTHON=%~dp0.venv\Scripts\python.exe"
if not exist "%PYTHON%" (
    echo Run python -m venv .venv and install requirements.txt first.
    exit /b 1
)
"%PYTHON%" -X utf8 "%~dp0ya2spotify.py" %*
