@echo off
cd /d "%~dp0"
set "VENV=%LOCALAPPDATA%\AddText\venv"
if not exist "%VENV%\Scripts\python.exe" (
  py -3.12 -m venv "%VENV%"
)
"%VENV%\Scripts\python.exe" -m pip install -r "%~dp0requirements.txt"
"%VENV%\Scripts\python.exe" "%~dp0app.py"
if errorlevel 1 pause
