@echo off
setlocal EnableExtensions
REM ============================================================
REM  pix - one-command venv bootstrap (idempotent)
REM  Creates .venv if missing, installs runtime + build deps.
REM  Usage: scripts\setup_venv.bat
REM ============================================================
cd /d "%~dp0\.."

if exist ".venv\Scripts\python.exe" goto :install

echo [INFO] Creating local Python 3.11 environment ...
python -c "import sys; sys.exit(sys.version_info[:2] != (3, 11))" >nul 2>&1
if not errorlevel 1 (
    python -m venv .venv
) else (
    py -3.11 -m venv .venv
)
if errorlevel 1 (
    echo [FAIL] Could not create .venv. Install Python 3.11 x64 with venv and pip.
    exit /b 1
)

:install
set "PYTHON=.venv\Scripts\python.exe"
echo [INFO] Python: %PYTHON%
"%PYTHON%" -c "import sys; print(sys.version); sys.exit(sys.prefix == sys.base_prefix)"
if errorlevel 1 (
    echo [FAIL] Invalid .venv. Back it up and recreate it with Python 3.11 x64.
    exit /b 1
)

REM requirements-dev.txt includes requirements.txt. Never install into global Python.
echo [INFO] Checking runtime and packaging requirements ...
"%PYTHON%" -m pip install --disable-pip-version-check --no-input --quiet -r requirements-dev.txt
if errorlevel 1 (
    echo [FAIL] Could not install requirements-dev.txt. Check the pip error above.
    exit /b 1
)
"%PYTHON%" -m pip check || exit /b 1
"%PYTHON%" -c "import aiohttp, imageio_ffmpeg, PyInstaller; print('[OK] PyInstaller', PyInstaller.__version__)" || exit /b 1
exit /b 0
