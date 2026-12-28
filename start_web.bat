@echo off
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"

echo ========================================================
echo   GIGABYTE EIS Mobile-end Server
echo ========================================================

set "PY=python"
if exist "%USERPROFILE%\anaconda3\python.exe" set "PY=%USERPROFILE%\anaconda3\python.exe"

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Creating virtual environment .venv ...
    "%PY%" -m venv --clear .venv
    if errorlevel 1 goto failed
)

.venv\Scripts\python.exe -c "import fastapi, uvicorn, docx, httpx" >nul 2>&1
if errorlevel 1 (
    echo [2/3] Installing dependencies from requirements.txt ...
    .venv\Scripts\python.exe -m pip install -r requirements.txt
    if errorlevel 1 goto failed
    echo ok> .venv\ready.txt
)

echo [3/3] Starting FastAPI server...
echo.
echo   URL:  http://127.0.0.1:8000
echo   Stop: Press Ctrl + C
echo.

start /b cmd /c "ping -n 3 127.0.0.1 >nul & start "" http://127.0.0.1:8000"
.venv\Scripts\python.exe -m uvicorn server:app --host 127.0.0.1 --port 8000
if errorlevel 1 goto failed
pause
exit /b 0

:failed
echo.
echo FAILED. Please copy the error message above.
pause
exit /b 1
