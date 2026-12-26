@echo off
chcp 65001 >nul
if not exist "%~dp0.venv\Scripts\pythonw.exe" (
    echo Run uv sync --locked in the project directory first.
    exit /b 1
)
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0Студия.pyw"
exit /b
