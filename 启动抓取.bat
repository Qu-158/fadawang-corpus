@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "PY="
python -c "import sys" >nul 2>nul
if not errorlevel 1 set "PY=python"
if not defined PY (
    py -3 -c "import sys" >nul 2>nul
    if not errorlevel 1 set "PY=py -3"
)
if not defined PY (
    echo.
    echo [ERROR] Python 3 not found.
    echo Please install Python 3 from https://www.python.org/downloads/
    echo and check "Add python.exe to PATH" during installation.
    echo.
    pause
    exit /b 1
)

%PY% "%~dp0fadawang_scraper.py" %*
set "RC=%ERRORLEVEL%"

echo.
if "%RC%"=="0" echo [OK] Finished. New articles are saved in data\articles
if not "%RC%"=="0" echo [WARN] Some articles failed. See the logs folder; they will be retried next run.
echo.
echo Press any key to close...
pause >nul
endlocal
