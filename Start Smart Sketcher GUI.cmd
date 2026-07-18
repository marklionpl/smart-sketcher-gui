@echo off
setlocal

title smART sketcher GUI
cd /d "%~dp0"

echo Starting smART sketcher GUI...
echo This window must stay open while the app is running.
echo.

where uv >nul 2>nul
if not errorlevel 1 (
    uv sync --frozen
    if errorlevel 1 goto dependency_failed

    uv run smart-sketcher-gui
    set "EXIT_CODE=%ERRORLEVEL%"
    goto app_stopped
)

echo uv was not found. Using a local Python virtual environment instead.
echo.

where python >nul 2>nul
if not errorlevel 1 (
    set "PYTHON_CMD=python"
) else (
    where py >nul 2>nul
    if not errorlevel 1 (
        set "PYTHON_CMD=py -3"
    )
)

if not defined PYTHON_CMD (
    echo Python 3.11 or newer is required to start smART sketcher GUI.
    echo Install Python from https://www.python.org/downloads/windows/ and double-click this file again.
    echo.
    pause
    exit /b 1
)

%PYTHON_CMD% -c "import sys; print(f'Using Python {sys.version.split()[0]}'); raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
if errorlevel 1 (
    echo Python 3.11 or newer is required to start smART sketcher GUI.
    echo.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    %PYTHON_CMD% -m venv .venv
    if errorlevel 1 goto dependency_failed
)

".venv\Scripts\python.exe" -m ensurepip --upgrade >nul 2>nul
".venv\Scripts\python.exe" -m pip install --upgrade pip setuptools
if errorlevel 1 goto dependency_failed

".venv\Scripts\python.exe" -m pip install -e .
if errorlevel 1 goto dependency_failed

".venv\Scripts\python.exe" -m app.main
set "EXIT_CODE=%ERRORLEVEL%"
goto app_stopped

:dependency_failed
echo.
echo Dependency setup failed. See the messages above for details.
echo.
pause
exit /b 1

:app_stopped
echo.
if not "%EXIT_CODE%"=="0" (
    echo smART sketcher GUI stopped with exit code %EXIT_CODE%.
) else (
    echo smART sketcher GUI has stopped.
)
echo.
pause
exit /b %EXIT_CODE%
