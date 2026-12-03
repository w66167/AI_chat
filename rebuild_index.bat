@echo off
chcp 65001 >nul
rem Rebuild the vector index. Run this after changing anything under knowledge_base\data.
cd /d "%~dp0knowledge_base"

echo ================================================================
echo  Rebuilding vector index (knowledge_base\data\indexes)
echo  - uses the GPU environment: D:\venvs\pytorch-gpu
echo  - first run downloads the embedding + reranker models
echo ================================================================
echo.

"D:\venvs\pytorch-gpu\Scripts\python.exe" scripts\build_index.py
if errorlevel 1 (
    echo.
    echo   FAILED. Read the output above.
) else (
    echo.
    echo   Done. Restart the backend (stop_backend.bat then start_backend.bat).
)
echo.
pause
