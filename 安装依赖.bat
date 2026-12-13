@echo off
setlocal
title Noise Counter - Install Dependenciescd /d "%~dp0"

echo.
echo Installing dependencies (numpy / sounddevice) ...
echo sounddevice ships with its own PortAudio binary, no extra setup needed.
echo.

set "PY="
for %%P in ("D:\zk_work_soft\python3.12.10\python.exe" "%LOCALAPPDATA%\Programs\Python\Python312\python.exe") do (
    if exist %%P (
        set "PY=%%~P"
        goto :found
    )
)
where python >nul 2>nul && set "PY=python"
:found
if not defined PY (
    echo [ERROR] Python not found.
    pause
    exit /b 1
)

"%PY%" -m pip install numpy sounddevice --upgrade --disable-pip-version-check
echo.
echo Done. Press any key to close ...
pause >nul
endlocal
