@echo off
setlocal
pushd "%~dp0"
if errorlevel 1 (
    echo [ERROR] Could not enter directory "%~dp0".
    pause
    exit /b 1
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%CD%\build_windows.ps1" -NoPause %*
set "ERR=%ERRORLEVEL%"
echo.
if "%ERR%"=="0" (
    echo [OK] Build finished. Log: "%CD%\build_windows.log"
) else (
    echo [FAILED] Build failed with exit code %ERR%.
    echo See log file: "%CD%\build_windows.log"
)
popd
pause
exit /b %ERR%
