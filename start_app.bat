@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\pythonw.exe" (
    echo [!] Виртуальное окружение .venv не найдено.
    echo Сначала запустите install.bat.
    echo.
    pause
    exit /b 1
)

if not exist ".env" (
    if exist ".env.example" copy /y ".env.example" ".env" >nul
)

start "" ".venv\Scripts\pythonw.exe" main.py
