# boCut Studio — правила работы в репозитории

## Карта проекта

- `core/` — pipeline, FFmpeg, транскрибация, AI и HyperFrames.
- `studio/server/` — API, очередь задач, проекты и SQLite.
- `studio/web/` — React, TypeScript, Vite и UI-дистрибутив.
- `bot/` — Telegram-бот. `packaging/` — Setup/Update. `scripts/` — проверки.
- `tests/` — офлайн-тесты Python и `web_matrix.cjs`.

## Запреты

- Не запускай `studio/desktop.py`, установщики и видимые GUI-окна.
- Для визуального QA используй только локальный headless Chromium/Edge.
- В тестах запрещены сеть, загрузка моделей, внешние API и реальный yt-dlp.
- Без явной команды не меняй версию, не мержи в `main`, не делай push и не двигай теги.
- Не коммить `AGENT_REPORT.txt`, `CLOUD_PLAN.md`, `.env`, cookies, скриншоты, медиа, кэши, модели, БД, логи и бинарники.
- Не записывай секреты или личные абсолютные пути в отслеживаемые файлы.

## Совместимость и данные

- Сохраняй совместимость старых БД, проектов, пресетов, JSON `overrides` и Telegram-бота.
- Новые поля делай необязательными. Не добавляй миграции без необходимости.
- Не затирай неизвестные поля и параллельные пользовательские правки.
- Не ломай вертикальные `9:16`, горизонтальную `16:9 Нарезку`, баннеры, музыку с лимитом результата `<= 59 с`, цензуру и уникализацию.
- Новое видео заменяй атомарно после проверки результата. При отмене сохраняй оригинал.
- Различай секунды проекта, локальные секунды фрагмента и секунды готового клипа.

## Рендер и подпроцессы

- Для подпроцессов используй `clean_subprocess_env()` и аргументы списком.
- При отмене или таймауте вызывай `kill_process_tree()` и освобождай временные ресурсы.
- Учитывай кириллицу, пробелы, длинные имена и каталог без прав записи.
- При правках рендера проверяй синтетическое видео локальными `tools/ffmpeg.exe` и `tools/ffprobe.exe`.
- Проверяй фактические кадры, звук, длительность и отсутствие повторного наложения текста.

## HyperFrames

- Используй только локальный GSAP с `paused: true`, `drawelement` capture и `ALPHA_MODE=1`.
- Запрещены CDN, внешние шрифты, CSS `@keyframes` и независимые часы анимации.
- Бандл `<app_dir>/tools/hyperframes` read-only. Кэши и профили размещай в `USER_DATA_DIR/cache/hyperframes`.
- Запрашивай строгий JSON через `core/ai.py`, логируй причины с `[HyperFrames AI]` и используй ASS fallback при сбое.
- `safe_zone_rects` обязан учитывать баннер, split-стык и лицо. Хук, субтитры и плашки не перекрывают эти зоны.
- `unslop` относится только к хрому интерфейса. Видео-графика HyperFrames должна быть живой, сочной, контрастной и читаемой.

## Интерфейс

- Используй нейтральную Obsidian/Carbon палитру `#070708`, `#111114`, `#18181C`, `#222228` без синего подтона.
- Главный CTA белый с тёмным текстом. Цветные статусы оставляй только для семантики.
- Используй единые SVG-иконки, `tabular-nums`, видимый фокус и подписи действий.
- Не добавляй эмодзи вместо иконок, glow-тени, градиенты и произвольные hex-классы.
- Для готового проекта оставляй крупную сетку клипов и компактную верхнюю панель.
- Проверяй пустое состояние, загрузку, ошибку и заполненный проект без обрезки управления.
- Главный JS-чанк должен быть меньше `500 кБ` до gzip. После правок пересобирай `studio/web/dist`.

## Обязательные проверки из корня PowerShell

Всегда используй `.venv` и локальный браузер. Автопоиск `HEADLESS` проверяет Edge, Chrome и headless shell.

```powershell
$env:HF_HUB_OFFLINE = "1"
$env:TRANSFORMERS_OFFLINE = "1"
$env:BOCUT_REAL_YTDLP = "0"
$env:BOCUT_NO_DESKTOP = "1"
$env:npm_config_offline = "true"
if (-not $env:HEADLESS) {$env:HEADLESS = @(
  "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
  "${env:ProgramFiles}\Microsoft\Edge\Application\msedge.exe",
  "${env:ProgramFiles}\Google\Chrome\Application\chrome.exe",
  "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
  "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe",
  "$env:LOCALAPPDATA\Microsoft\Edge\Application\msedge.exe",
  "$env:LOCALAPPDATA\chrome-headless-shell\chrome-headless-shell.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1}
Push-Location studio/web; npx tsc --noEmit; npm run build; Pop-Location
.venv\Scripts\python.exe -X utf8 scripts/verify_web_dist.py studio/web/dist
.venv\Scripts\python.exe -X utf8 scripts/verify_release_deps.py
.venv\Scripts\ruff.exe check core studio bot utils
.venv\Scripts\ruff.exe check --select E9,F821,F823,F811 core studio bot utils
.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests
node tests/web_matrix.cjs
.venv\Scripts\python.exe -X utf8 scripts/audit_public_export.py
```

Проверяй exit code каждой команды. Для UI дополнительно запускай CDP-аудит на `1280×720` и `1366×768` при `100%` и `120%`. Временные кадры храни вне репозитория и удаляй после просмотра.
