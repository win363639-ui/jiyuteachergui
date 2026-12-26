@echo off
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
    py -3 teacher_gui.py
) else (
    python teacher_gui.py
)
if errorlevel 1 pause
