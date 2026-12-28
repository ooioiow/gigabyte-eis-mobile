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
echo.
echo 1 = Test 15 questions
echo 2 = Compare 4 chunking designs
echo 3 = Compare with and without rewriting
set "CHOICE="
set /p "CHOICE=Type 1, 2 or 3, then press Enter: "
set "JOB="
if "%CHOICE%"=="1" set "JOB=tests.evaluate"
if "%CHOICE%"=="2" set "JOB=tests.compare_chunks"
if "%CHOICE%"=="3" set "JOB=tests.compare_rewrite"
if not defined JOB goto run
.venv\Scripts\python.exe -m %JOB%
if errorlevel 1 goto failed
echo.
echo FINISHED. See the results folder.
pause
exit /b 0

:failed
echo.
echo FAILED. Please copy the message above.
pause
exit /b 1
