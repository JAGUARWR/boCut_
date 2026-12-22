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

if not exist "studio\web\dist\index.html" (
    echo [*] Сборка фронтенда studio\web...
    call studio\build_web.bat
    if errorlevel 1 (
        echo [!] Не удалось собрать фронтенд studio\web.
        pause
        exit /b 1
    )
)

set "PY_CLI=.venv\Scripts\python.exe"
if exist "%PY_CLI%" (
    for /f "delims=" %%T in ('"%PY_CLI%" -c "import secrets; print(secrets.token_urlsafe(32))"') do (
        set "BOCUT_API_TOKEN=%%T"
        set "VITE_BOCUT_API_TOKEN=%%T"
    )
)

start "" ".venv\Scripts\pythonw.exe" -m studio.desktop
