@echo off
setlocal
cd /d "%~dp0"

if not exist "mergeguard\engine.py" goto wrongplace
set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"

echo.
echo Drag your Laravel project folder into this window, then press Enter.
set "PROJECT="
set /p "PROJECT=Project folder: "
if not defined PROJECT goto nofolder
set "PROJECT=%PROJECT:"=%"
if not exist "%PROJECT%\composer.json" goto nofolder

echo.
echo These are the branches in your project:
git -C "%PROJECT%" branch -a
if errorlevel 1 goto end

echo.
set "BASE="
set /p "BASE=Main branch, the one you merge INTO: "
set "TARGET="
set /p "TARGET=Branch with your NEW changes: "

echo.
"%PY%" -m mergeguard analyze "%PROJECT%" --base "%BASE%" --target "%TARGET%" --output "%~dp0..\my-report"
if errorlevel 1 goto end
start "" notepad "%~dp0..\my-report\report.md"
goto end

:wrongplace
echo Put this file inside the mergeguard folder, next to README.md, and open it again.
goto end

:nofolder
echo That is not a Laravel project folder. It must contain a file called composer.json.

:end
echo.
pause
