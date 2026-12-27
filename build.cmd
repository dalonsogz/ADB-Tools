@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo ==================================================
echo  ADB Tools - Build standalone executable
echo ==================================================
echo.

if not exist ".venv\Scripts\python.exe" (
    echo [1/4] Creating virtual environment in .venv...
    python --version >nul 2>&1
    if errorlevel 1 (
        echo [ERROR] Python was not found on PATH.
        echo         Install Python and make sure it is available as "python".
        goto :fail
    )
    python -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Could not create the virtual environment.
        goto :fail
    )
) else (
    echo [1/4] Using existing virtual environment .venv
)

set "PYTHON=.venv\Scripts\python.exe"

echo.
echo [2/4] Checking Python...
"%PYTHON%" --version
if errorlevel 1 (
    echo [ERROR] The virtual environment seems to be broken. Run clean.cmd and try again.
    goto :fail
)

echo.
echo [3/4] Checking PyInstaller...
"%PYTHON%" -m PyInstaller --version >nul 2>&1
if errorlevel 1 (
    echo PyInstaller not found. Installing dependencies from requirements.txt...
    "%PYTHON%" -m pip install -r requirements.txt
    if errorlevel 1 goto :fail
)

echo.
echo [4/4] Building ADB_Tools.exe...
"%PYTHON%" -m PyInstaller --noconfirm --clean --onefile --noconsole --icon="app_icon.ico" --add-data "app_icon.ico;." --name "ADB_Tools" adbtools.py
if errorlevel 1 goto :fail

echo.
echo ==================================================
echo  Build completed successfully!
echo  Executable: %~dp0dist\ADB_Tools.exe
echo ==================================================
echo.
if /i not "%~1"=="--no-pause" pause
exit /b 0

:fail
echo.
echo ==================================================
echo  [ERROR] Build failed. See the output above.
echo ==================================================
echo.
if /i not "%~1"=="--no-pause" pause
exit /b 1
