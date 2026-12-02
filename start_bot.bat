@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [!] Виртуальное окружение .venv не найдено.
    echo Сначала запустите install.bat.
    echo.
    pause
    exit /b 1
)

if not exist ".env" (
    if exist ".env.example" copy /y ".env.example" ".env" >nul
)

echo ==================================================
echo   boCut Telegram Bot (автоперезапуск при сбоях)
echo ==================================================
echo.

:loop
".venv\Scripts\python.exe" -m bot.main
set "EXIT_CODE=%errorlevel%"
if "%EXIT_CODE%"=="0" goto :end
if "%EXIT_CODE%"=="2" (
    echo.
    echo [!] Бот остановлен из-за ошибки конфигурации или отсутствия FFmpeg.
    echo Проверьте TG_BOT_TOKEN и TG_ALLOWED_USER_IDS в .env (или во вкладке "Настройки").
    echo.
    pause
    exit /b 2
)
echo.
echo Бот остановился (код %EXIT_CODE%). Перезапуск через 5 секунд...
timeout /t 5 /nobreak >nul
goto :loop

:end
