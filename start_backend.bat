@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set "PORT=8000"
if not "%~1"=="" set "PORT=%~1"

rem Skip broken virtual environments, including those left behind after moving the project.
set "PYTHON="
if defined CAMPUS_PYTHON call :probe "%CAMPUS_PYTHON%"
if not defined PYTHON if exist "knowledge_base\.venv\Scripts\python.exe" call :probe "%~dp0knowledge_base\.venv\Scripts\python.exe"
if not defined PYTHON if exist "D:\venvs\pytorch-gpu\Scripts\python.exe" call :probe "D:\venvs\pytorch-gpu\Scripts\python.exe"
if not defined PYTHON call :probe python
if not defined PYTHON if exist "D:\anaconda\python.exe" call :probe "D:\anaconda\python.exe"
if not defined PYTHON (
    echo 未找到已安装 pydantic 的 Python 3.10+。可通过 CAMPUS_PYTHON 指定解释器。
    echo 安装后端依赖请在项目根目录运行 python -m pip install -r backend\requirements.txt
    pause
    exit /b 1
)

echo 校园知答  Python "%PYTHON%"
"%PYTHON%" -X utf8 -u "%~dp0backend\run.py" --port "%PORT%"
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" if not "%EXIT_CODE%"=="-1" pause
exit /b %EXIT_CODE%

:probe
"%~1" -X utf8 -c "import sys, pydantic; sys.exit(sys.version_info < (3, 10) or tuple(map(int, pydantic.VERSION.split('.')[:2])) < (1, 10))" >nul 2>&1
if not errorlevel 1 set "PYTHON=%~1"
exit /b
