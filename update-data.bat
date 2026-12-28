@echo off
rem Updates quests (and map images if they changed) from Potservers after a game patch.
rem Takes about 15 minutes: every quest is re-downloaded, slowly, to respect the site's limits.
rem Quests you added yourself in the quest editor are kept.
cd /d "%~dp0"
echo ============================================================
echo  Updating quest data (about 15 minutes).
echo  You can keep playing: the overlay keeps working meanwhile.
echo  Easier: the control panel's Home page has "Update now",
echo  which does this in the background and switches by itself.
echo ============================================================
echo.
if not exist ".venv\Scripts\python.exe" (
    call setup.bat --quiet
    if errorlevel 1 exit /b 1
)
".venv\Scripts\python.exe" -m tools.fetch_potservers --refresh
if errorlevel 1 (
    echo.
    echo Update failed - check your internet connection and run update-data.bat again.
    echo It continues where it stopped.
    pause
    exit /b 1
)
echo.
echo ============================================================
echo  Quest data updated. If the overlay is running, click
echo  Settings ^> Reload in the control panel.
echo ============================================================
pause
