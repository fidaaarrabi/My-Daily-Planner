@echo off
cd /d "%~dp0"
where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw planner.py
) else (
    python planner.py
    if errorlevel 1 pause
)
