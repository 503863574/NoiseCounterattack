@echo off
setlocal
title Noise Counter Launcher
cd /d "%~dp0"

echo.
echo  ============================================
echo    Noise Counter  -  Launcher
echo  ============================================
echo.

set "PY="
for %%P in ("D:\zk_work_soft\python3.12.10\python.exe" "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" "%LOCALAPPDATA%\Programs\Python\Python311\python.exe") do (
    if exist %%P (
        set "PY=%%~P"
        goto :found
    )
)
where python >nul 2>nul && set "PY=python"
:found
if not defined PY (
    echo [ERROR] Python not found. Please install Python 3.10+ and check "Add to PATH".
    echo         Download: https://www.python.org/downloads/
    pause
    exit /b 1
)

echo [1/3] Interpreter: %PY%

"%PY%" -c "import numpy, sounddevice, tkinter" >nul 2>&1
if errorlevel 1 (
    echo [2/3] Installing dependencies: numpy / sounddevice ...
    "%PY%" -m pip install numpy sounddevice --quiet --disable-pip-version-check
    if errorlevel 1 (
        echo [ERROR] Dependency install failed. Please run:
        echo         %PY% -m pip install numpy sounddevice
        pause
        exit /b 1
    )
) else (
    echo [2/3] Dependencies ready
)

echo [3/3] Launching UI ...
echo.
"%PY%" ui.py
if errorlevel 1 (
    echo.
    echo [EXIT] The program exited with an error. Please share the message above.
    pause
)
endlocal
