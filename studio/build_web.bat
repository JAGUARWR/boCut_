@echo off
chcp 65001 >nul
cd /d "%~dp0web"

if not exist "node_modules" (
    echo [*] Устанавливаю npm-зависимости...
    call npm install
    if %errorlevel% neq 0 exit /b 1
)

echo [*] Собираю production-бандл studio\web\dist...
call npm run build
if %errorlevel% neq 0 exit /b 1
echo [OK] Сборка завершена.
