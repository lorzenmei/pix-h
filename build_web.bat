@echo off
setlocal EnableExtensions
cd /d "%~dp0"

REM ============================================================
REM  Pix Option A (React + TS DSH-Aligned UI) One-Click Builder
REM
REM  Usage:
REM    build_web.bat                          -> Ask for packaging, then build Web + Electron
REM    build_web.bat all|web|electron          -> Same modes, still asks for packaging
REM    build_web.bat web onedir                -> Web Browser folder build (no prompt)
REM    build_web.bat electron onefile          -> Electron with a single-exe backend
REM
REM  Packaging (Web Host via PyInstaller):
REM    onedir   - folder + exe, faster startup (default)
REM    onefile  - one self-contained exe, slower first launch
REM
REM  Outputs:
REM    pix_web_V{version}\pix_web_V{version}.exe     (Browser Edition, onedir)
REM    pix_web_V{version}.exe                        (Browser Edition, onefile)
REM    Pix-H_V{version}.exe, next to main.py         (Electron Desktop Edition)
REM ============================================================

REM Keep errors visible when launched by double-click; scripted builds never pause.
if not "%~1"=="" goto :build
call :build
if not errorlevel 1 exit /b 0
echo [ERROR] Packaging stopped. Review the error above before closing this window.
pause
exit /b 1

:build
set "MODE=%~1"
if "%MODE%"=="" set "MODE=all"
if /I not "%MODE%"=="all" if /I not "%MODE%"=="web" if /I not "%MODE%"=="electron" set "MODE=all"
set "PACK=%~2"
if /I not "%PACK%"=="onefile" if /I not "%PACK%"=="onedir" set "PACK="
if defined PACK goto :pack_selected
echo.
echo   Select Web Host packaging:
echo     [1] onedir   - folder + exe, faster startup  ^(default^)
echo     [2] onefile  - single self-contained exe, slower first launch
echo.
set /p "PACK_CHOICE=  Enter 1 or 2 [1]: "
if "%PACK_CHOICE%"=="2" (set "PACK=onefile") else (set "PACK=onedir")
:pack_selected
set "ONEFILE=0"
if /I "%PACK%"=="onefile" set "ONEFILE=1"
set "PIX_BUILD_ONEFILE=%ONEFILE%"
set "STALE_DIR=.tmp\running_old"

if exist "%STALE_DIR%\" (
    for /d %%o in ("%STALE_DIR%\*") do rd /s /q "%%o" 2>nul
    for %%o in ("%STALE_DIR%\*") do del /f /q "%%o" 2>nul
    rd "%STALE_DIR%" 2>nul
)

echo [0/4] Check build environment ...
for %%F in (LICENSE LICENSE_CN.md THIRD_PARTY_NOTICES.md scripts\community_notices.py scripts\setup_venv.bat requirements.txt requirements-dev.txt src\core\version.py pix_web_main.py pix_web.spec assets\pix.ico assets\pix.png web-ui\package.json web-ui\package-lock.json) do (
    if not exist "%%F" (
        echo [ERROR] Missing build input: %%F
        goto :fail
    )
)
where node.exe >nul 2>&1 || (echo [ERROR] Install Node.js 24 and npm. & goto :fail)
where npm.cmd >nul 2>&1 || (echo [ERROR] npm.cmd not found in PATH. & goto :fail)
call scripts\setup_venv.bat
if errorlevel 1 goto :fail
set "PY=%~dp0.venv\Scripts\python.exe"
set "PYTHONDONTWRITEBYTECODE=1"
call :ensure_node web-ui .bin\tsc.cmd .bin\vite.cmd @esbuild\win32-x64\esbuild.exe
if errorlevel 1 goto :fail
if /I not "%MODE%"=="web" (
    call :ensure_desktop
    if errorlevel 1 goto :fail
)
echo [pix-web-build] Mode: %MODE%
echo [pix-web-build] Package: %PACK% (PIX_BUILD_ONEFILE=%ONEFILE%)
echo [pix-web-build] Python: %PY%

"%PY%" -c "import sys; sys.path.insert(0, 'src/core'); from version import __version__, ELECTRON_EXE_NAME; print(__version__, ELECTRON_EXE_NAME)" > "%TEMP%\pix_web_ver.tmp"
if errorlevel 1 (
    echo [ERROR] Could not read version metadata from src/core/version.py
    exit /b 1
)
set "PIX_VER="
set "ELECTRON_EXE="
for /f "usebackq tokens=1,2" %%V in ("%TEMP%\pix_web_ver.tmp") do (
    set "PIX_VER=%%V"
    set "ELECTRON_EXE=%%W"
)
del /f /q "%TEMP%\pix_web_ver.tmp" 2>nul
if not defined ELECTRON_EXE (
    echo [ERROR] Incomplete version metadata from src/core/version.py
    exit /b 1
)
set "ELECTRON_NEW=%ELECTRON_EXE:~0,-4%_new.exe"
echo [pix-web-build] Version: %PIX_VER%

echo.
echo [1/4] Build React + TypeScript Web UI (web-ui/dist) ...
pushd web-ui
call npm run build
if errorlevel 1 (
    popd
    goto :fail
)
popd

echo.
echo [2/4] Build Qt-free Pix Web Host via PyInstaller (pix_web.spec) ...
rd /s /q build_web_tmp 2>nul
rd /s /q dist_web_tmp 2>nul
"%PY%" -m PyInstaller pix_web.spec --noconfirm --clean --distpath dist_web_tmp --workpath build_web_tmp
if errorlevel 1 goto :fail

set "WEB_OUT=pix_web_V%PIX_VER%"
REM Verify the frozen interpreter and host imports before publishing either edition.
set "CHECK_HOST=dist_web_tmp\%WEB_OUT%\%WEB_OUT%.exe"
if "%ONEFILE%"=="1" set "CHECK_HOST=dist_web_tmp\%WEB_OUT%.exe"
echo [pix-web-build] Checking packaged Web Host startup ...
"%PY%" -c "import subprocess,sys; subprocess.run([sys.argv[1], '--check-startup'], check=True, timeout=45)" "%CHECK_HOST%"
if errorlevel 1 goto :fail
set "WEB_PUBLISHED="
if /I "%MODE%"=="electron" goto :sidecar
if "%ONEFILE%"=="1" goto :collect_web_onefile

set /a TRIES=0

:collect_web
set /a TRIES+=1
set "LOCKED="
set "PARKED_WEB="
if exist "%WEB_OUT%\" (
    if not exist "%STALE_DIR%\" mkdir "%STALE_DIR%" 2>nul
    set "PARKED_WEB=%STALE_DIR%\%WEB_OUT%.%RANDOM%_%TRIES%.running.old"
)
if defined PARKED_WEB (
    move /y "%WEB_OUT%" "%PARKED_WEB%" >nul 2>nul
)
if not exist "%WEB_OUT%\" (
    move /y "dist_web_tmp\%WEB_OUT%" "%WEB_OUT%" >nul 2>nul
    if not exist "dist_web_tmp\%WEB_OUT%\" (
        set "WEB_PUBLISHED=%WEB_OUT%"
        if defined PARKED_WEB rd /s /q "%PARKED_WEB%" 2>nul
    )
)
if defined WEB_PUBLISHED if defined PARKED_WEB if exist "%PARKED_WEB%\" (
    echo [!] Old %WEB_OUT% is RUNNING; parked to %PARKED_WEB% and hot-swapped.
)
if not defined WEB_PUBLISHED (
    if %TRIES% GEQ 2 (
        if exist "%WEB_OUT%_new\" (
            if not exist "%STALE_DIR%\" mkdir "%STALE_DIR%" 2>nul
            move /y "%WEB_OUT%_new" "%STALE_DIR%\%WEB_OUT%_new.%RANDOM%_%TRIES%.running.old" >nul 2>nul
        )
        move /y "dist_web_tmp\%WEB_OUT%" "%WEB_OUT%_new" >nul 2>nul
        if not exist "dist_web_tmp\%WEB_OUT%\" (
            set "WEB_PUBLISHED=%WEB_OUT%_new"
            echo [!] Old pix_web is RUNNING: onedir saved as %WEB_OUT%_new
        )
    )
)
if not defined WEB_PUBLISHED set "LOCKED=1"
if defined LOCKED (
    if %TRIES% GEQ 6 (
        echo.
        echo [ERROR] Could not replace %WEB_OUT% after %TRIES% tries. Built files kept in dist_web_tmp\%WEB_OUT%.
        exit /b 1
    )
    echo [!] %WEB_OUT% locked by running pix_web, retry %TRIES%/6 ...
    ping -n 3 127.0.0.1 >nul
    goto :collect_web
)
rd "%STALE_DIR%" 2>nul
rd /s /q dist_web_tmp 2>nul
rd /s /q build_web_tmp 2>nul
"%PY%" -c "import ctypes; from pathlib import Path; r=Path.cwd(); s=ctypes.windll.shell32; p=r/'%WEB_PUBLISHED%'/'%WEB_OUT%.exe'; s.SHChangeNotify(0x2000,0x1005,ctypes.c_wchar_p(str(p)),None); s.SHChangeNotify(0x1000,0x1005,ctypes.c_wchar_p(str(r)),None)" 2>nul

echo.
echo [OK] Web Browser Edition ready: %WEB_PUBLISHED%\%WEB_OUT%.exe

if /I "%MODE%"=="web" goto :done
goto :sidecar

:collect_web_onefile
set /a TRIES=0
:collect_onefile_retry
set /a TRIES+=1
set "PARKED_ONE="
if exist "%WEB_OUT%.exe" (
    if not exist "%STALE_DIR%\" mkdir "%STALE_DIR%" 2>nul
    set "PARKED_ONE=%STALE_DIR%\%WEB_OUT%.%RANDOM%_%TRIES%.running.old"
)
if defined PARKED_ONE (
    move /y "%WEB_OUT%.exe" "%PARKED_ONE%" >nul 2>nul
)
if not exist "%WEB_OUT%.exe" (
    move /y "dist_web_tmp\%WEB_OUT%.exe" "%WEB_OUT%.exe" >nul 2>nul
    if exist "%WEB_OUT%.exe" (
        set "WEB_PUBLISHED=%WEB_OUT%.exe"
        if defined PARKED_ONE del /f /q "%PARKED_ONE%" 2>nul
    )
)
if not defined WEB_PUBLISHED (
    if %TRIES% GEQ 6 (
        move /y "dist_web_tmp\%WEB_OUT%.exe" "%WEB_OUT%_new.exe" >nul 2>nul
        if exist "%WEB_OUT%_new.exe" (
            set "WEB_PUBLISHED=%WEB_OUT%_new.exe"
            echo [!] Old %WEB_OUT%.exe is RUNNING: onefile saved as %WEB_OUT%_new.exe
        )
    )
)
if not defined WEB_PUBLISHED (
    if %TRIES% GEQ 12 (
        echo.
        echo [ERROR] Could not replace %WEB_OUT%.exe after %TRIES% tries. Built file kept in dist_web_tmp\%WEB_OUT%.exe.
        exit /b 1
    )
    echo [!] %WEB_OUT%.exe locked by running pix_web, retry %TRIES%/12 ...
    ping -n 4 127.0.0.1 >nul
    goto :collect_onefile_retry
)
if defined PARKED_ONE if exist "%PARKED_ONE%" (
    echo [i] Previous %WEB_OUT%.exe kept as %PARKED_ONE% - delete failed.
)
rd "%STALE_DIR%" 2>nul
rd /s /q dist_web_tmp 2>nul
rd /s /q build_web_tmp 2>nul
"%PY%" -c "import ctypes; from pathlib import Path; r=Path.cwd(); s=ctypes.windll.shell32; p=r/'%WEB_PUBLISHED%'; s.SHChangeNotify(0x2000,0x1005,ctypes.c_wchar_p(str(p)),None); s.SHChangeNotify(0x1000,0x1005,ctypes.c_wchar_p(str(r)),None)" 2>nul
echo.
echo [OK] Web Browser Edition ready: %WEB_PUBLISHED%

if /I "%MODE%"=="web" goto :done

:sidecar
echo.
echo [3/4] Prepare sidecar backend for Electron ...
set "WEB_SOURCE=%WEB_PUBLISHED%"
if /I "%MODE%"=="electron" (
    if "%ONEFILE%"=="1" (set "WEB_SOURCE=dist_web_tmp\%WEB_OUT%.exe") else (set "WEB_SOURCE=dist_web_tmp\%WEB_OUT%")
)
rd /s /q dist_web_sidecar 2>nul
mkdir dist_web_sidecar 2>nul
if "%ONEFILE%"=="1" (
    copy /y "%WEB_SOURCE%" "dist_web_sidecar\%WEB_OUT%.exe" >nul
    if errorlevel 1 goto :fail
) else (
    robocopy "%WEB_SOURCE%" "dist_web_sidecar" /E /NFL /NDL /NJH /NJS /NC /NS >nul
    if errorlevel 8 goto :fail
)
rd /s /q dist_web_tmp 2>nul
rd /s /q build_web_tmp 2>nul

echo.
echo [4/4] Package Electron Desktop via electron-builder ...
set "PIX_BUILD_PYTHON=%PY%"
pushd desktop-electron
call npm run dist
if errorlevel 1 (
    popd
    goto :fail
)
popd
rd /s /q dist_web_sidecar 2>nul
REM 单文件交付：Electron 便携包已内嵌后端，清理中间产物（pix_web_V*/ 目录与解包目录）
if /I not "%MODE%"=="web" (
    if defined WEB_PUBLISHED (
        echo [clean] removing intermediate backend bundle: %WEB_PUBLISHED%
        if "%ONEFILE%"=="1" (del /f /q "%WEB_PUBLISHED%" 2>nul) else (rd /s /q "%WEB_PUBLISHED%" 2>nul)
        set "WEB_PUBLISHED="
    )
    if exist "dist_electron\win-unpacked" (
        echo [clean] removing dist_electron\win-unpacked
        rd /s /q "dist_electron\win-unpacked" 2>nul
    )
    rd /s /q "%STALE_DIR%" 2>nul
)

:done
echo.
echo ================================================
echo  Pix Web / Electron Build Completed! (V%PIX_VER%)
echo ------------------------------------------------
if /I not "%MODE%"=="electron" if defined WEB_PUBLISHED (
    if "%ONEFILE%"=="1" echo   Web Browser:  %WEB_PUBLISHED%
    if "%ONEFILE%"=="0" echo   Web Browser:  %WEB_PUBLISHED%\%WEB_OUT%.exe
)
if /I not "%MODE%"=="web" (
    if exist "%ELECTRON_EXE%" echo   Electron:     %ELECTRON_EXE%
    if exist "%ELECTRON_NEW%" echo   Electron new: %ELECTRON_NEW%
    if exist "%ELECTRON_EXE%" for %%F in ("%ELECTRON_EXE%") do echo   Size:         %%~zF bytes
)
echo ================================================
exit /b 0

:fail
echo.
echo [ERROR] Build failed. See log above.
exit /b 1

:ensure_node
for %%F in (%2 %3 %4) do if not exist "%~1\node_modules\%%F" goto :install_node
exit /b 0

:install_node
echo [INFO] Restoring %~1 dependencies from package-lock.json ...
call npm --prefix "%~1" ci --no-audit --no-fund --prefer-offline
if errorlevel 1 exit /b 1
for %%F in (%2 %3 %4) do if not exist "%~1\node_modules\%%F" (
    echo [ERROR] Missing after npm ci: %~1\node_modules\%%F
    exit /b 1
)
exit /b 0

:ensure_desktop
for %%F in (assets\splash.bmp desktop-electron\package.json desktop-electron\package-lock.json desktop-electron\build.cjs) do if not exist "%%F" (
    echo [ERROR] Missing desktop input: %%F
    exit /b 1
)
if not defined ELECTRON_MIRROR set "ELECTRON_MIRROR=https://cdn.npmmirror.com/binaries/electron/"
if not defined ELECTRON_CUSTOM_DIR for /f %%V in ('node -p "require('./desktop-electron/package-lock.json').packages['node_modules/electron'].version"') do set "ELECTRON_CUSTOM_DIR=%%V"
if not defined ELECTRON_BUILDER_BINARIES_MIRROR set "ELECTRON_BUILDER_BINARIES_MIRROR=https://cdn.npmmirror.com/binaries/electron-builder-binaries/"
call :ensure_node desktop-electron electron\install.js electron-builder\package.json .bin\electron-builder.cmd
if errorlevel 1 exit /b 1
REM npm can skip postinstall even when electron/package.json exists.
node desktop-electron\node_modules\electron\install.js
if errorlevel 1 exit /b 1
if not exist "desktop-electron\node_modules\electron\dist\electron.exe" (
    echo [ERROR] Electron runtime missing. Check ELECTRON_SKIP_BINARY_DOWNLOAD, network and mirror settings.
    exit /b 1
)
exit /b 0
