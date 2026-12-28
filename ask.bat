@echo off
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
set "PY=python"
if exist "%USERPROFILE%\anaconda3\python.exe" set "PY=%USERPROFILE%\anaconda3\python.exe"
if exist .venv\ready.txt goto run

echo First run: installing, please keep this window open...
"%PY%" -m venv --clear .venv
if errorlevel 1 goto failed
.venv\Scripts\python.exe -m pip install -r requirements.txt
if errorlevel 1 goto failed
echo ok> .venv\ready.txt

:run
.venv\Scripts\python.exe ask.py
if errorlevel 1 goto failed
pause
exit /b 0

:failed
echo.
echo FAILED. Please copy the message above.
pause
exit /b 1
