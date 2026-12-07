@echo off
REM Politics2Cash launcher (Windows). Double-click to start the dashboard.
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (set PYEXE=py) else (set PYEXE=python)
echo Starting Politics2Cash (PAPER unless config says otherwise)...
%PYEXE% app.py
if %errorlevel% neq 0 (
  echo.
  echo Something went wrong. First run:  %PYEXE% -m pip install -r requirements.txt
  pause
)
