# boCut Studio

**Автоматическая нарезка длинных видео и стримов в вертикальный формат 9:16 (Shorts / Reels / TikTok) с караоке-субтитрами, баннерами, Telegram-ботом и автопостингом в Instagram Reels.**

[![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![License](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![FFmpeg](https://img.shields.io/badge/FFmpeg-NVENC%20%2F%20QSV%20%2F%20AMF%20%2F%20x264-007808?logo=ffmpeg&logoColor=white)](https://github.com/BtbN/FFmpeg-Builds)

Работает **локально и без API-ключей**: распознавание речи (`faster-whisper`) и семантический поиск лучших моментов (`E5-small ONNX`) выполняются на вашем ПК. Telegram-бот и автопостинг в Instagram Reels (Zernio) — опциональны.

---

## ⚡ Установка (Windows)

### Вариант 1: Готовый установщик `Setup.exe` (рекомендуется)
Скачайте последний **All-in-One установщик (`Setup.exe`)** со страницы [GitHub Releases](https://github.com/JAGUARWR/boCut_/releases).  
Установщик уже включает собранное приложение, `ffmpeg` / `ffprobe`, `yt-dlp`, `deno` и встроенную модель `E5-small ONNX` — Python, Git и Node.js устанавливать не нужно.

### Вариант 2: Установка из исходников через PowerShell (`install.ps1`)

Откройте **PowerShell** и выполните одну строку:

```powershell
$u='https://raw.githubusercontent.com/JAGUARWR/boCut_/main/install.ps1'; $o="$env:TEMP\bocut-install.ps1"; for($i=0;$i -lt 5;$i++){ try{ irm $u -OutFile $o -TimeoutSec 90; if((Get-Item $o).Length -gt 0){break} }catch{ Start-Sleep 2 } }; powershell -NoProfile -ExecutionPolicy Bypass -File $o
```

> Скрипт скачивает установщик с **5 повторами** (сеть/прокси порой обрываются) и запускает его. Если `raw.githubusercontent.com` недоступен, включите VPN/прокси и повторите.

Установщик сам:
1. поставит [`uv`](https://docs.astral.sh/uv/) и **Python 3.12**;
2. скачает исходники и установит все библиотеки;
3. скачает бинарники **ffmpeg / ffprobe / yt-dlp / deno** (с автоподхватом системного прокси);
4. создаст команду `bocut`, ярлык **«boCut Studio»** на рабочем столе и в меню «Пуск».

> **Node.js и Git не нужны** — собранный фронтенд уже в репозитории, архив качается напрямую.

После установки откройте **новое** окно терминала:

```powershell
bocut            # запуск GUI (или ярлык «boCut Studio» на рабочем столе)
bocut update     # быстрое обновление — проекты и настройки НЕ затираются
bocut doctor     # диагностика: cv2 / ffmpeg / yt-dlp / faster_whisper / сеть
bocut uninstall  # аккуратное удаление (спросит, удалять ли проекты)
```

**Код и данные разделены:** программа ставится в `%LOCALAPPDATA%\boCut\app`, а проекты, настройки и баннеры — в `%LOCALAPPDATA%\boCut\data`. Поэтому `bocut update` никогда не удаляет ваши данные.

<details>
<summary><b>Параметры установщика (необязательно)</b></summary>

```powershell
# своя папка программы и данных, другая ветка:
.\install.ps1 -InstallDir "D:\boCut\app" -DataDir "D:\boCut\data" -Branch main
```
- `-InstallDir` — папка программы (по умолчанию `%LOCALAPPDATA%\boCut\app`);
- `-DataDir` — папка данных (по умолчанию `%LOCALAPPDATA%\boCut\data`);
- `-Branch` — ветка GitHub (по умолчанию `main`);
- `-Update` — обновление поверх существующей установки;
- `-Uninstall` — удаление.

</details>

---

## Возможности

- **Сплит-экран с ИИ-поиском вебки:** отдельный блок для веб-камеры и экрана игры/трансляции, автопоиск рамки вебки по кадру, ручное выделение мышью, быстрые углы и пресеты стримеров. Также: **умный кроп по лицам** (YuNet + слежение за говорящим), **блюр-фон**, **центральный кроп** и **фулл + залипалка** (`full_retention`).
- **Локальный ИИ без облачных ключей:** распознавание речи через `faster-whisper` (`auto` / `small` / `medium` / `large-v3-turbo`), семантический поиск и оценка виральности на базе встроенного **`E5-small ONNX`**, караоке-субтитры, выбор шрифта (`Montserrat ExtraBold`) и safe-zone позиционирование.
- **Баннеры с озвучкой и auto-ducking:** PNG/GIF/WEBM/MP4, удаление зелёного/чёрного фона (chromakey), однократная вставка с подбором паузы в речи и приглушением основного звука.
- **Экономная нарезка Twitch / YouTube VOD:** для длинных записей сначала скачивается только звук для поиска лучших моментов, видео — короткими фрагментами вокруг выбранных клипов.
- **Telegram-бот:** отправьте ссылку боту или выгрузите готовые клипы из Студии в чат.
- **Автопостинг в Instagram Reels** через [Zernio](https://zernio.com) (сейчас или по расписанию).

---

## 🚀 Первый запуск

1. Запустите **boCut Studio** (или команду `bocut`).
2. Вставьте ссылку на видео/стрим **или** выберите локальный файл.
3. Выберите режим нарезки (умный ИИ-анализ `E5 + Whisper` / локальный скоринг / по длительности / по громкости / таймкоды), формат кадра, субтитры и баннер.
4. Нажмите **«Нарезать»**. Готовые клипы появятся в сетке — их можно открыть в редакторе, перерендерить, экспортировать в Telegram-бота или отправить в Instagram Reels.

> При первом запуске всё работает в локальном режиме без API-ключей. Выбранная модель Whisper скачается один раз в локальный кэш (модель `E5-small ONNX` уже встроена в установщик).

---

## 🌐 Работа через VPN и прокси

`ffmpeg`, `yt-dlp` и `huggingface_hub` сами не всегда читают настройки прокси Windows, поэтому boCut автоматически резолвит рабочий прокси в таком порядке:
1. Ручной адрес **`CUSTOM_PROXY`** (указывается во вкладке **⚙️ Настройки** — например `http://127.0.0.1:10809` или `socks5h://127.0.0.1:1080`).
2. Системный прокси Windows (`ProxyEnable` / `ProxyServer` в параметрах сети).
3. Локальные порты популярных VPN-клиентов на `127.0.0.1`: `7890`, `10808`, `10809`, `2080`, `2081`, `1080`, `8080`.

Если после включения/переключения VPN возникли сетевые ошибки или зависли фоновые загрузки, нажмите кнопку **«Починить»** в интерфейсе Студии — она очистит зависшие процессы, перепроверит прокси, обновит правила рантайма и проверит доступность YouTube.

---

## ⚙️ Дополнительная настройка (по желанию)

Все настройки — во вкладке **⚙️ Настройки** приложения (или в `.env` папки данных).

<details>
<summary><b>📱 Telegram-бот</b></summary>

1. Создайте бота у [@BotFather](https://t.me/BotFather), скопируйте токен.
2. Узнайте свой `user_id` через [@Getmyid_bot](https://t.me/Getmyid_bot).
3. Укажите `TG_BOT_TOKEN` и `TG_ALLOWED_USER_IDS` в настройках и сохраните.
4. Нажмите **«Запустить бота»**. Команды: `/start`, `/projects`, `/status`, `/cancel`, `/clean`, `/accounts`.

</details>

<details>
<summary><b>🚀 Автопостинг в Instagram Reels (Zernio)</b></summary>

1. Получите API-ключ **`ZERNIO_API_KEY`** в личном кабинете Zernio и подключите Instagram-аккаунт (установка Node.js не требуется).
2. Вставьте `ZERNIO_API_KEY` во вкладке **⚙️ Настройки** и сохраните.
3. После нарезки можно публиковать отдельные клипы или запускать пакетную публикацию / отложку прямо из Студии или бота. Автопостинг работает только для **Instagram Reels** (для YouTube Shorts и TikTok загружайте готовые файлы вручную).

</details>

<details>
<summary><b>💾 Вынос тяжёлых файлов на другой диск (HDD)</b></summary>

В настройках укажите **`STORAGE_ROOT`** (например `D:\clips_data`) — там разместятся `temp/`, `output/` и локальный кэш, чтобы не занимать системный SSD.

</details>

---

## 🛠️ Диагностика и решение проблем

Запустите `bocut doctor` — он проверит `cv2.CascadeClassifier`, `ffmpeg`, `yt-dlp`, `faster_whisper` и сеть.

- **Видео не скачивается / SSL-ошибки YouTube:** включите VPN, проверьте **`CUSTOM_PROXY`** / системный прокси или нажмите **«Починить»** в Студии.
- **Whisper не скачивается:** загрузчик поочерёдно пробует Hugging Face (через активный прокси / напрямую) и зеркало `hf-mirror.com`.
- **Мало места на диске:** укажите `STORAGE_ROOT` на диске со свободным местом (порог `MIN_FREE_GB`, по умолчанию 3 ГБ).
- **После обновления команда `bocut` не найдена:** откройте новое окно терминала (`PATH` обновляется для новых процессов).

---

## 👩‍💻 Разработка из исходников

```powershell
git clone https://github.com/JAGUARWR/boCut_.git
cd boCut_
uv sync                              # зависимости + dev-группа (pytest/ruff)
uv run python -m studio.desktop      # запуск GUI
```

Проверки:

```powershell
uv run pytest -q
python -m unittest discover -s tests                        # офлайн-тесты (сетевые пропускаются)
uv run ruff check --select E9,F821,F823,F811,B023,F841 core studio bot utils
cd studio/web; npm.cmd install; npx.cmd tsc --noEmit; npm.cmd run build   # фронтенд (sourcemap: false)
```

> ⚠️ Не используйте `unittest discover -k "not real_ytdlp"`: в `unittest` фильтр `-k`
> это fnmatch по имени теста **без** поддержки отрицания, поэтому такая команда
> запускает **0 тестов**. Полный офлайн-прогон — это просто `python -m unittest discover -s tests`.
>
> Сетевые тесты (реальный `yt-dlp.exe` против Twitch VOD) по умолчанию **skipped**
> и включаются явно:
>
> ```powershell
> $env:BOCUT_REAL_YTDLP = "1"                                   # включить сетевой тест
> $env:BOCUT_TEST_TWITCH_VOD_URLS = "https://www.twitch.tv/videos/<id1>,https://www.twitch.tv/videos/<id2>"
> python -m unittest discover -s tests                          # теперь и сетевой прогон
> ```
>
> VOD у Twitch удаляются: если все кандидаты недоступны, тест помечается `skipped`,
> а не `FAILED`. Путь к `yt-dlp.exe` можно задать через `BOCUT_YTDLP_EXE`
> (иначе берётся `packaging/bin/yt-dlp.exe`, затем `yt-dlp` из PATH).

Собранный `studio/web/dist/` хранится в репозитории, чтобы пользователи ставили boCut **без Node.js**. После `npm run build` изменения `dist/` коммитьте **отдельным** коммитом `chore(dist): ...`, не смешивая с правками исходников. Аудит открытой публикации: `uv run python scripts/audit_public_export.py`.

---

## Лицензия

**GNU GPL v3.0** (см. [`LICENSE`](LICENSE)) — код открыт, но его нельзя закрыть и перепродавать.

## Ссылки

- Telegram: https://t.me/bo_cut
- GitHub: https://github.com/JAGUARWR/boCut_
