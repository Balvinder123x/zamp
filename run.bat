@echo off
REM Ledgerly — one-click start on Windows. First run creates the virtual environment.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Creating virtual environment...
  python -m venv .venv || goto :err
  .venv\Scripts\python -m pip install --upgrade pip
  .venv\Scripts\python -m pip install -r requirements.txt || goto :err
)
if not exist data\samples\01_sharma_SOS-2026-1142.pdf .venv\Scripts\python scripts\generate_samples.py
echo.
echo   Ledgerly is starting on http://localhost:8000
echo.
start "" http://localhost:8000
.venv\Scripts\python -m uvicorn app.main:app --port 8000
goto :eof
:err
echo Setup failed. Make sure Python 3.11+ is installed and on PATH.
pause
