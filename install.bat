@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
cd /d "%~dp0"

echo ==================================================
echo   boCut - установка окружения
echo ==================================================
echo.

set "PY_CMD="
where py >nul 2>&1
if %errorlevel%==0 (
    py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
    if !errorlevel!==0 set "PY_CMD=py -3"
)

if not defined PY_CMD (
    where python >nul 2>&1
    if !errorlevel!==0 (
        python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
        if !errorlevel!==0 set "PY_CMD=python"
    )
)

if not defined PY_CMD (
    echo [!] Python 3.10+ не найден.
    echo.
    echo Установите Python 3.10 - 3.12 с официального сайта:
    echo   https://www.python.org/downloads/
    echo.
    echo Важно: при установке отметьте галочку "Add python.exe to PATH".
    echo После установки запустите install.bat снова.
    echo.
    pause
    exit /b 1
)

echo [1/4] Найден Python: %PY_CMD%

if not exist ".venv\Scripts\python.exe" (
    echo [2/4] Создаю виртуальное окружение .venv...
    %PY_CMD% -m venv .venv
    if !errorlevel! neq 0 (
        echo [!] Не удалось создать .venv.
        pause
        exit /b 1
    )
) else (
    echo [2/4] Окружение .venv уже существует.
)

echo [3/4] Обновляю pip и устанавливаю зависимости...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if %errorlevel% neq 0 (
    echo [!] Ошибка обновления pip. Проверьте подключение к интернету.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" -m pip install -r requirements.txt
if %errorlevel% neq 0 (
    echo [!] Ошибка установки зависимостей из requirements.txt.
    pause
    exit /b 1
)

if not exist ".env" (
    if exist ".env.example" (
        copy /y ".env.example" ".env" >nul
        echo [OK] Создан файл .env из .env.example
    )
)

echo [4/4] Проверяю наличие FFmpeg...
set "HAS_FFMPEG=0"
where ffmpeg >nul 2>&1 && set "HAS_FFMPEG=1"
if exist "tools\ffmpeg.exe" set "HAS_FFMPEG=1"
if exist "tools\bin\ffmpeg.exe" set "HAS_FFMPEG=1"
if exist "tools\ffmpeg\bin\ffmpeg.exe" set "HAS_FFMPEG=1"

if "%HAS_FFMPEG%"=="0" (
    echo.
    echo [!] FFmpeg не найден ни в PATH, ни в папке tools\.
    where winget >nul 2>&1
    if !errorlevel!==0 (
        choice /C YN /M "Установить FFmpeg автоматически через winget (Gyan.FFmpeg)?"
        if !errorlevel!==1 (
            winget install Gyan.FFmpeg --accept-package-agreements --accept-source-agreements
            if !errorlevel!==0 (
                echo [OK] FFmpeg установлен. Если приложение не увидит его сразу, перезапустите ПК или откройте новое окно.
            ) else (
                echo [!] Не удалось установить через winget.
                goto :ffmpeg_manual
            )
        ) else (
            goto :ffmpeg_manual
        )
    ) else (
        goto :ffmpeg_manual
    )
) else (
    echo [OK] FFmpeg найден.
)

goto :done

:ffmpeg_manual
echo.
echo Ручная установка FFmpeg:
echo   1. Скачайте архив: https://www.gyan.dev/ffmpeg/builds/ (ffmpeg-release-essentials.zip)
echo   2. Распакуйте ffmpeg.exe и ffprobe.exe в папку tools\ рядом с main.py
echo      либо выполните в терминале: winget install Gyan.FFmpeg
echo.

:done
echo.
echo [+] Проверяю JS-рантайм для YouTube (deno / node)...
set "HAS_JS=0"
where deno >nul 2>&1 && set "HAS_JS=1"
where node >nul 2>&1 && set "HAS_JS=1"
if "%HAS_JS%"=="0" (
    echo [!] Deno и Node.js не найдены в PATH. Для стабильной работы YouTube без ограничений
    echo     рекомендуется установить Deno: winget install DenoLand.Deno
) else (
    echo [OK] JS-рантайм найден.
)

echo.
echo ==================================================
echo   Готово! Запустите boCut через start_app.bat
echo ==================================================
pause
