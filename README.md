# boCut Studio

**Автоматическая нарезка длинных видео и стримов в вертикальный формат 9:16 (Shorts / Reels / TikTok) с караоке-субтитрами, баннерами, Telegram-ботом и автопостингом.**

[![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![License](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![FFmpeg](https://img.shields.io/badge/FFmpeg-NVENC%20%2F%20x264-007808?logo=ffmpeg&logoColor=white)](https://github.com/BtbN/FFmpeg-Builds)

Работает **локально и без API-ключей**: распознавание речи (faster-whisper) и скоринг вирусности выполняются на вашем ПК. Облачные ИИ-провайдеры, Telegram-бот и автопостинг — опциональны.

---

## ⚡ Установка за 1 минуту (Windows, через терминал)

Откройте **PowerShell** и выполните одну строку:

```powershell
$u='https://raw.githubusercontent.com/JAGUARWR/boCut_/main/install.ps1'; $o="$env:TEMP\bocut-install.ps1"; for($i=0;$i -lt 5;$i++){ try{ irm $u -OutFile $o -TimeoutSec 90; if((Get-Item $o).Length -gt 0){break} }catch{ Start-Sleep 2 } }; powershell -NoProfile -ExecutionPolicy Bypass -File $o
```

> Строка скачивает установщик с **5 повторами** (сеть/прокси порой обрываются) и запускает его. Если raw.githubusercontent недоступен, включите VPN/прокси и повторите.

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

- **Сплит-экран с ИИ-поиском вебки:** отдельный блок для веб-камеры и экрана игры/трансляции, автопоиск рамки вебки по кадру, ручное выделение мышью, быстрые углы и пресеты стримеров. Также: **умный кроп по лицам** (YuNet + слежение за говорящим), **блюр-фон** и **центральный кроп**.
- **Караоке-субтитры:** локальное распознавание речи через `faster-whisper` (`tiny`/`base`/`small`/`medium`), подсветка каждого слова, выбор шрифта (встроенный `Montserrat ExtraBold`) и цвета акцента, safe-zone позиционирование.
- **Баннеры с озвучкой и auto-ducking:** PNG/GIF/WEBM/MP4, удаление зелёного/чёрного фона (chromakey), однократная вставка на 10–20-й секунде с подбором паузы в речи и приглушением основного звука.
- **Экономная нарезка Twitch / YouTube VOD:** для длинных записей сначала скачивается только звук для поиска лучших моментов, видео — короткими фрагментами вокруг выбранных клипов.
- **Локальный скоринг вирусности:** анализ речи, хуков, эмоций и динамики громкости без облачных сервисов.
- **Telegram-бот:** отправьте ссылку боту, выберите режим и получите готовые ролики в чат.
- **Автопостинг в Reels** через [Zernio](https://zernio.com) (сейчас или по расписанию).

---

## 🚀 Первый запуск

1. Запустите `bocut` (или ярлык). Откроется окно **boCut Studio**.
2. Вставьте ссылку на видео/стрим **или** выберите локальный файл.
3. Выберите режим нарезки (по длительности / ИИ-хайлайты / локальный скоринг / таймкоды), формат кадра (сплит / умный кроп / блюр / центр), субтитры и баннер.
4. Нажмите **«Нарезать»**. Готовые клипы появятся в сетке — их можно открыть, отредактировать, переименовать или отправить в Telegram/Reels.

> При первом запуске всё работает в локальном режиме без каких-либо ключей. Модель Whisper скачается автоматически (при проблемах с сетью — через зеркало, см. «Диагностика»).

---

## ⚙️ Дополнительная настройка (по желанию)

Все настройки — во вкладке **⚙️ Настройки** приложения (или в `.env` папки данных).

<details>
<summary><b>🧠 ИИ-провайдер: Qwen / Google Gemini / свой OpenAI-шлюз</b></summary>

Во вкладке настроек выберите провайдера:
- **Qwen (DashScope)** — ключ `DASHSCOPE_API_KEY`, модели `qwen3.8-flash` / `qwen3.7-plus` / `qwen3.8-max`;
- **Google Gemini** — ключ `GEMINI_API_KEY` (Google AI Studio), модели `gemini-2.5-flash` / `gemini-2.5-pro` / `gemini-2.0-flash`; запросы идут через системный прокси/VPN;
- **OpenAI / свой шлюз** — произвольный `LLM_BASE_URL`, `LLM_API_KEY` и **любая** модель (`gpt-4o-mini`, `deepseek-chat`, `claude-3-5-haiku` и т.д.).

Кнопка **«🔍 Проверить ИИ-ключ»** делает тестовый запрос и показывает точный результат. Ключи в ответе API маскируются.

</details>

<details>
<summary><b>📱 Telegram-бот</b></summary>

1. Создайте бота у [@BotFather](https://t.me/BotFather), скопируйте токен.
2. Узнайте свой `user_id` (например, через `@userinfobot`).
3. Укажите `TG_BOT_TOKEN` и `TG_ALLOWED_USER_IDS` в настройках, сохраните.
4. Нажмите **«Запустить бота»**. Команды: `/start`, `/status`, `/cancel`, `/clean`, `/accounts`.

</details>

<details>
<summary><b>🚀 Автопостинг в Reels / TikTok (Zernio)</b></summary>

1. Установите [Node.js](https://nodejs.org/) и CLI: `npm install -g @zernio/cli`.
2. Авторизуйтесь: `zernio auth:login`, подключите соцсети.
3. После нарезки через бота под клипами появятся кнопки публикации и отложки.

</details>

<details>
<summary><b>💾 Вынос тяжёлых файлов на другой диск (HDD)</b></summary>

В настройках укажите **`STORAGE_ROOT`** (например `D:\clips_data`) — там разместятся `temp/`, `output/` и кэш моделей Whisper, чтобы не занимать системный SSD.

</details>

---

## 🛠️ Диагностика и решение проблем

Запустите `bocut doctor` — он проверит `cv2.CascadeClassifier`, `ffmpeg`, `yt-dlp`, `faster_whisper` и сеть.

- **Видео не скачивается / SSL-ошибки YouTube:** обычно нужен прокси/VPN. boCut автоматически подхватывает системный прокси Windows; убедитесь, что VPN включён и системный прокси активен.
- **Whisper не скачивается:** загрузчик пробует Hugging Face через прокси, затем напрямую, затем зеркало `hf-mirror.com`. Проверьте сеть/прокси.
- **Мало места на диске:** укажите `STORAGE_ROOT` на диске с свободным местом (порог `MIN_FREE_GB`, по умолчанию 3 ГБ).
- **После обновления команда `bocut` не найдена:** откройте новое окно терминала (PATH обновляется для новых процессов).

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
python -m unittest discover -s tests                        # офлайн-тесты (сетевые пропускаются)
uv run ruff check --select E9,F821,F823,F811 core studio bot utils
cd studio/web; npm install; npx tsc --noEmit; npm run build   # фронтенд (sourcemap: false)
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
