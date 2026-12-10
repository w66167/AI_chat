@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "PORT=8000"
if not "%~1"=="" set "PORT=%~1"

netstat -ano -p tcp | findstr /C:"127.0.0.1:%PORT% " | findstr /C:"LISTENING" >nul
if not errorlevel 1 (
    echo Backend is already running on port %PORT%.
    echo URL: http://127.0.0.1:%PORT%
    pause
    exit /b 0
)

rem Prefer the project virtualenv, then the local GPU environment.
set "PYTHON=python"
if exist "knowledge_base\.venv\Scripts\python.exe" (
    set "PYTHON=%~dp0knowledge_base\.venv\Scripts\python.exe"
) else if exist "D:\venvs\pytorch-gpu\Scripts\python.exe" (
    set "PYTHON=D:\venvs\pytorch-gpu\Scripts\python.exe"
)

echo ============================================================
echo  Campus QA System - Backend
echo  URL:  http://127.0.0.1:%PORT%
echo  Stop: Press Ctrl+C in this window
echo ============================================================
echo.

pushd backend
"%PYTHON%" run.py --port %PORT%
set "EXIT_CODE=%ERRORLEVEL%"
popd

if not "%EXIT_CODE%"=="0" (
    echo.
    echo Startup failed. Check the Python environment and error above.
    pause
)
endlocal
