@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo ==================================================
echo  ADB Tools - Clean generated files
echo ==================================================
echo.

for %%D in (build dist .venv) do (
    if exist "%%D\" (
        echo Removing %%D\ ...
        rmdir /s /q "%%D"
        if exist "%%D\" echo [WARNING] Could not remove %%D\ ^(maybe it is in use^).
    ) else (
        echo Skipping %%D\ ^(not present^).
    )
)

echo Removing *.spec files...
del /q "*.spec" 2>nul

echo Removing __pycache__ directories...
for /d /r %%D in (__pycache__) do @if exist "%%D" rmdir /s /q "%%D"

echo Removing *.pyc / *.pyo files...
del /s /q "*.pyc" 2>nul
del /s /q "*.pyo" 2>nul

echo.
echo ==================================================
echo  Clean completed!
echo ==================================================
echo.
if /i not "%~1"=="--no-pause" pause
exit /b 0
