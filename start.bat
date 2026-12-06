@echo off
chcp 65001 >nul
cd /d "%~dp0"

set "PY_EXE=.venv\Scripts\pythonw.exe"
if not exist "%PY_EXE%" set "PY_EXE=.venv\Scripts\python.exe"
if not exist "%PY_EXE%" (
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
    if %errorlevel% neq 0 (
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

start "" "%PY_EXE%" -m studio.desktop
