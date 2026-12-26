@echo off
rem First-time setup: finds (or installs) Python, creates .venv, installs the packages and
rem downloads the map images. Safe to run again; it skips whatever is already done.
setlocal
cd /d "%~dp0"
title PoT Quest Overlay setup

rem Python 3.12, .venv and requirements.txt: shared with other apps (appkit\setup_python.bat).
call "%~dp0appkit\setup_python.bat"
if errorlevel 1 exit /b 1
rem Unused parts of the packages (Qt's QML engine, designer, video codecs...): about 180 MB less.
".venv\Scripts\python.exe" -m tools.trim_install

set "NEEDMAPS="
for %%M in (riparia gondwa gondwa_tlc panjura) do if not exist "data\maps\%%M.webp" set "NEEDMAPS=1"
if not defined NEEDMAPS goto :done
echo.
echo Downloading map images from Potservers (about 28 MB)...
".venv\Scripts\python.exe" -m tools.fetch_potservers --images-only
if errorlevel 1 goto :mapfail

:done
echo.
echo ============================================================
echo  Setup done. Start the overlay with run.bat.
echo  Screen positions are worked out for your resolution. Only if
echo  markers look off, run calibrate.bat once with the game open.
echo ============================================================
if not "%~1"=="--quiet" pause
exit /b 0

:mapfail
echo.
echo Downloading the maps failed. Check your internet connection and run setup.bat again.
pause
exit /b 1
