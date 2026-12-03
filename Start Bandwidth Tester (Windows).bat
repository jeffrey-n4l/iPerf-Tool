@echo off
REM Double-click to start the School Bandwidth Tester on Windows.
REM The first run sets everything up (about a minute); later runs start straight away.

set "APP_DIR=%~dp0"
set "VENV=%USERPROFILE%\.venvs\iperf-tool"

where py >nul 2>nul && (set "PY=py -3") || (set "PY=python")
%PY% --version >nul 2>nul || (
    echo Python 3 is not installed. Download it from python.org ^(tick "Add python.exe to PATH"^), then run this again.
    pause
    exit /b 1
)

if not exist "%VENV%\Scripts\pythonw.exe" (
    echo First run: setting up ^(this takes about a minute^)...
    %PY% -m venv "%VENV%" || (echo Could not create the Python environment. & pause & exit /b 1)
)

fc /b "%APP_DIR%requirements.txt" "%VENV%\requirements.stamp" >nul 2>nul || (
    echo Installing required packages...
    "%VENV%\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r "%APP_DIR%requirements.txt" || (echo Package install failed. Check your internet connection. & pause & exit /b 1)
    copy /y "%APP_DIR%requirements.txt" "%VENV%\requirements.stamp" >nul
)

cd /d "%APP_DIR%"
start "" "%VENV%\Scripts\pythonw.exe" iperf_gui.py
