@echo off
setlocal
cd /d "%~dp0"
set "ECO_NO_DOTENV=1"
set "PYTHONPATH=%CD%\src"
if not exist ".venv\Scripts\python.exe" (
    where uv >nul 2>&1
    if errorlevel 1 (
        echo Install uv and Python 3.11 or later, then retry.
        pause
        exit /b 1
    )
    uv sync --locked --extra dev
    if errorlevel 1 (
        pause
        exit /b 1
    )
)
set "HEADLESS="
if /i "%~1"=="--no-open-browser" set "HEADLESS=--no-open-browser"
".venv\Scripts\python.exe" -m eprj3_eco_pilot.cli studio --host 127.0.0.1 --port 8766 %HEADLESS%
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" if not defined HEADLESS pause
exit /b %RESULT%
