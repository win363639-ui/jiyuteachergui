@echo off
cd /d "%~dp0"
set "PYPI=https://pypi.tuna.tsinghua.edu.cn/simple"

where py >nul 2>nul
if %errorlevel%==0 (
    py -3 -m pip config set global.index-url %PYPI%
    py -3 -m pip install -i %PYPI% -r requirements.txt
) else (
    python -m pip config set global.index-url %PYPI%
    python -m pip install -i %PYPI% -r requirements.txt
)
pause
