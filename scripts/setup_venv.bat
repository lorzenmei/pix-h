@echo off
chcp 65001 >nul
REM ============================================================
REM  pix - one-command venv bootstrap (idempotent)
REM  Creates .venv if missing, installs runtime + build deps.
REM  Usage: scripts\setup_venv.bat
REM ============================================================
cd /d "%~dp0\.."

if exist ".venv\Scripts\python.exe" goto :install

echo [INFO] .venv not found, creating with system Python ...
where python >nul 2>&1
if not errorlevel 1 (
    python -m venv .venv
    goto :created
)
where py >nul 2>&1
if not errorlevel 1 (
    py -3 -m venv .venv
    goto :created
)
echo [FAIL] Python 3.10+ not found in PATH. Install it first.
pause & exit /b 1

:created
if not exist ".venv\Scripts\python.exe" (
    echo [FAIL] Failed to create .venv
    pause & exit /b 1
)

:install
set "PYTHON=.venv\Scripts\python.exe"
echo [INFO] Python: %PYTHON%
"%PYTHON%" --version

echo [INFO] Upgrading pip ...
"%PYTHON%" -m pip install --upgrade pip -q || (echo [FAIL] pip upgrade failed & pause & exit /b 1)

echo [INFO] Installing requirements.txt + requirements-dev.txt ...
"%PYTHON%" -m pip install -r requirements.txt -r requirements-dev.txt || (echo [FAIL] pip install failed & pause & exit /b 1)

"%PYTHON%" -c "import PySide6, PyInstaller" || (echo [FAIL] dependency self-check failed & pause & exit /b 1)

echo.
echo [OK] .venv ready: PySide6 + PyInstaller installed.
echo      Run app : .venv\Scripts\python.exe main.py
echo      Build   : build\build_onefile.bat
pause
