"""Автономный загрузчик медиа (видео, MP3 с обложкой, превью) для вкладки «Загрузчик».

Работает поверх встроенных в boCut `yt-dlp`, `ffmpeg` и `network.resolve_active_proxy`.
Изолирует временные `.part`/`.tmp` файлы в отдельной подпапке на задачу, чтобы
отмена одной загрузки очищала её мусор без влияния на остальные.
"""
from __future__ import annotations

import json
import re
import secrets
import shutil
import subprocess
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core import downloader, network, paths, runtime
from utils.system_check import check_system

VALID_MODES = frozenset({"video", "audio", "thumbnail"})
STANDARD_HEIGHTS: tuple[int, ...] = (2160, 1440, 1080, 720, 480, 360)

_TASKS_LOCK = threading.Lock()
_TASKS: dict[str, dict[str, Any]] = {}
_TASK_ORDER: list[str] = []
_TASK_THREADS: dict[str, threading.Thread] = {}
_ACTIVE_PROCS: dict[str, subprocess.Popen] = {}
_CANCEL_EVENTS: dict[str, threading.Event] = {}
_TEMP_ROOTS: dict[str, Path] = {}

_PROGRESS_RE = re.compile(
    r"\[download\]\s+(?P<pct>\d+(?:\.\d+)?)%"
    r"(?:\s+of\s+~?\s*(?P<total>[\d.]+)(?P<tunit>[KMGTP]?i?B))?"
    r"(?:.*?\bat\s+(?P<speed>[\d.]+)(?P<sunit>[KMGTP]?i?B/s))?"
    r"(?:.*?\bETA\s+(?P<eta>[0-9:]+))?",
    re.I,
)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def validate_media_url(url: str) -> str:
    clean = (url or "").strip()
    if not clean or clean.startswith("-"):
        raise ValueError("Введите корректную http(s) ссылку")
    low = clean.lower()
    if not (low.startswith("https://") or low.startswith("http://")):
        raise ValueError("Ссылка должна начинаться с http:// или https://")
    return downloader.normalize_platform_url(clean)


def parse_timecode_sec(raw: str | None) -> float | None:
    """Парсит таймкод вида SS, MM:SS или HH:MM:SS(.ms) в секунды."""
    txt = (raw or "").strip()
    if not txt:
        return None
    parts = txt.split(":")
    try:
        if len(parts) == 1:
            val = float(txt)
        elif len(parts) == 2:
            val = int(parts[0]) * 60 + float(parts[1])
        elif len(parts) == 3:
            val = int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
        else:
            raise ValueError
    except (ValueError, TypeError) as exc:
        raise ValueError(f"Неверный формат времени: '{txt}' (ожидается ЧЧ:ММ:СС или ММ:СС)") from exc
    if val < 0:
        raise ValueError("Время не может быть отрицательным")
    return val


def normalize_quality(quality: str | None) -> str:
    raw = (quality or "max").strip().lower()
    if raw in ("", "max", "best", "максимальное"):
        return "max"
    m = re.match(r"^(\d{3,4})p?$", raw)
    if m:
        h = int(m.group(1))
        if h in STANDARD_HEIGHTS:
            return f"{h}p"
    return "max"


def sanitize_output_stem(filename: str | None) -> str:
    """Очищает пользовательское имя файла от путей/запрещённых символов, сохраняя кириллицу."""
    raw = (filename or "").strip()
    if not raw:
        return ""
    leaf = Path(raw.replace("\\", "/")).name
    if "." in leaf:
        stem_part = Path(leaf).stem
    else:
        stem_part = leaf
    return paths.sanitize_windows_name(stem_part, max_len=100, fallback="")


def _ffmpeg_location_arg() -> str | None:
    try:
        ff = check_system().ffmpeg
        if ff:
            return str(Path(ff).parent)
    except Exception:
        pass
    ff = runtime.find_ffmpeg()
    return str(Path(ff).parent) if ff else None


def _base_ytdlp_cli_opts(proxy: str | None) -> dict[str, Any]:
    opts = downloader.build_ytdlp_opts()
    if proxy:
        opts["proxy"] = proxy
    ff_loc = _ffmpeg_location_arg()
    if ff_loc:
        opts["ffmpeg_location"] = ff_loc
    return opts


def _extract_qualities(info: dict[str, Any]) -> list[dict[str, str]]:
    heights: set[int] = set()
    for fmt in info.get("formats") or []:
        if not isinstance(fmt, dict):
            continue
        vcodec = str(fmt.get("vcodec") or "").lower()
        if vcodec == "none":
            continue
        h = fmt.get("height")
        if isinstance(h, (int, float)) and h > 0:
            heights.add(int(h))

    max_h = max(heights) if heights else 2160
    opts: list[dict[str, str]] = [{"id": "max", "label": "Максимальное"}]
    available = [h for h in STANDARD_HEIGHTS if (not heights or h <= max_h)]
    if not available:
        available = list(STANDARD_HEIGHTS)
    for h in available:
        tag = f"{h}p"
        suffix = " (4K)" if h == 2160 else (" (2K)" if h == 1440 else "")
        opts.append({"id": tag, "label": f"{tag}{suffix}"})
    return opts


YOUTUBE_LOGIN_REQUIRED_MSG = (
    "YouTube ограничил загрузку (проверка на бота). Смените IP или прокси и повторите позже."
)


def _youtube_client_attempts(
    base_opts: dict[str, Any],
    *,
    quality: str | None = None,
) -> list[dict[str, Any]]:
    """Шаги цепочки: клиенты YouTube + (для max) смена формата при 403."""
    chain = list(tuple(getattr(downloader, "_YOUTUBE_VIDEO_CHAIN", ()) or ()))
    is_max = quality is not None and str(quality).strip().lower() in ("max", "")
    attempts: list[dict[str, Any]] = []
    tail: list[dict[str, Any]] = []
    if chain and isinstance(chain[-1], dict) and not chain[-1].get("player_client"):
        tail.append(chain.pop())
    for step in chain:
        opts = dict(base_opts)
        clients = step.get("player_client") if isinstance(step, dict) else None
        if clients:
            opts["extractor_args"] = {"youtube": {"player_client": list(clients)}}
        if is_max and isinstance(step, dict) and step.get("format"):
            opts["format"] = str(step["format"])
        attempts.append(opts)
    for _label, clients in getattr(downloader, "YOUTUBE_ANTIBOT_PROFILES", ()):
        if tuple(clients) == ("android_vr",) or any(
            tuple(a.get("player_client") or ()) == tuple(clients) for a in attempts
        ):
            continue
        opts = dict(base_opts)
        opts.pop("cookiefile", None)
        opts.pop("cookiesfrombrowser", None)
        opts["extractor_args"] = {"youtube": {"player_client": list(clients)}}
        attempts.append(opts)
    for step in tail:
        opts = dict(base_opts)
        if is_max and isinstance(step, dict) and step.get("format"):
            opts["format"] = str(step["format"])
        attempts.append(opts)
    if is_max:
        # Если конкретный max-селектор стабильно ловит 403 — пробуем самый
        # широкий селектор без явного ext=mp4 (merge_output_format всё равно mp4).
        relaxed = dict(base_opts)
        relaxed["format"] = "bestvideo+bestaudio/best"
        relaxed.pop("extractor_args", None)
        attempts.append(relaxed)
    return attempts or [dict(base_opts)]


def _cli_failure_text(returncode: int, stdout: str, stderr: str) -> str:
    text = downloader._clean_ytdlp_error((stderr or stdout or "").strip())
    return text or f"yt-dlp завершился с кодом {returncode}"


def _run_with_cli_fallbacks(
    url: str,
    base_opts: dict[str, Any],
    call,
    *,
    log=None,
    attempts: list[dict[str, Any]] | None = None,
):
    """Повторяет call(opts) по цепочке клиентов YouTube и без cookies при DPAPI.

    Для Twitch дополнительно делает один прямой повтор без прокси
    (см. core.downloader._run_twitch_direct).
    """
    log = log or (lambda _msg: None)
    is_youtube = downloader._is_youtube_url(url)
    queue = list(attempts) if attempts is not None else (
        _youtube_client_attempts(base_opts) if is_youtube else [dict(base_opts)]
    )
    last_error = ""
    saw_bot_check = False
    saw_client_failure = False
    tried_without_cookies = False
    tried_kick_impersonate = False
    idx = 0
    while idx < len(queue):
        opts = queue[idx]

        def _call_bound(current=opts):
            return call(current)

        try:
            return downloader._run_twitch_direct(url, opts, log, _call_bound)
        except downloader.DownloadCancelled:
            raise
        except Exception as exc:
            message = str(exc) or exc.__class__.__name__
            last_error = message
            if downloader._is_browser_cookie_error(message, opts) and not tried_without_cookies:
                tried_without_cookies = True
                log("Cookies из браузера недоступны (DPAPI) — пробую без cookies…")
                stripped = {
                    k: v for k, v in opts.items()
                    if k not in ("cookiesfrombrowser", "cookiefile")
                }
                queue = _youtube_client_attempts(stripped) if is_youtube else [stripped]
                idx = 0
                continue
            if is_youtube and downloader._is_youtube_client_failure(message):
                saw_client_failure = True
                if idx + 1 < len(queue):
                    log(
                        "YouTube отклонил клиент/формат (403/nsig) — пробую следующий вариант "
                        f"({downloader._clean_ytdlp_error(message, 120)})…"
                    )
                    idx += 1
                    continue
                break
            if is_youtube and downloader._is_bot_check_error(message):
                saw_bot_check = True
                log(
                    "YouTube запросил проверку входа — пробую следующий клиент "
                    f"({downloader._clean_ytdlp_error(message, 120)})…"
                )
                idx += 1
                continue
            if is_youtube and downloader._is_network_error(message) and idx + 1 < len(queue):
                log(
                    "Сетевой сбой YouTube — пробую следующий клиент "
                    f"({downloader._clean_ytdlp_error(message, 120)})…"
                )
                idx += 1
                continue
            if not is_youtube:
                if downloader.is_vk_url(url) and downloader.is_vk_auth_error(message):
                    raise RuntimeError(downloader.vk_auth_message(message)) from exc
                if downloader.is_kick_url(url) and downloader.is_kick_block_error(message):
                    target = downloader.ytdlp_impersonate_target()
                    if target and not tried_kick_impersonate:
                        tried_kick_impersonate = True
                        log(f"Kick: Cloudflare/403 — пробую обход с --impersonate {target}…")
                        retry_opts = dict(opts)
                        retry_opts["impersonate"] = target
                        try:
                            return call(retry_opts)
                        except downloader.DownloadCancelled:
                            raise
                        except Exception as exc2:
                            raise RuntimeError(
                                downloader.kick_block_message(str(exc2))
                            ) from exc2
                    raise RuntimeError(downloader.kick_block_message(message)) from exc
            raise
    if is_youtube and saw_bot_check:
        raise RuntimeError(YOUTUBE_LOGIN_REQUIRED_MSG)
    if is_youtube and saw_client_failure:
        detail = downloader._clean_ytdlp_error(last_error, 200)
        raise RuntimeError(
            "Не удалось скачать видео с YouTube: все клиенты получили отказ "
            f"(403 Forbidden). Исходная ошибка: {detail or last_error}"
        )
    raise RuntimeError(last_error or "Не удалось получить данные о видео")


def probe_media(url: str) -> dict[str, Any]:
    """Получает название, длительность, превью и доступные качества по URL через yt-dlp."""
    clean_url = validate_media_url(url)
    ytdlp_exe = downloader._require_ytdlp_exe()
    proxy = network.resolve_active_proxy(probe_local=True)
    base_opts = _base_ytdlp_cli_opts(proxy)

    def _call(opts: dict[str, Any]) -> dict[str, Any]:
        args = downloader._build_cli_args(opts, is_probe=True)
        if downloader._is_youtube_url(clean_url):
            args.append("--no-cache-dir")
        args += ["--dump-single-json", "--skip-download", "--", clean_url]
        proc = subprocess.run(
            [ytdlp_exe, *args],
            capture_output=True,
            text=False,
            timeout=45.0,
            env=downloader._cli_subprocess_env(),
            **runtime.subprocess_hidden_kwargs(),
        )
        stdout = downloader.decode_subprocess_bytes(proc.stdout)
        stderr = downloader.decode_subprocess_bytes(proc.stderr)
        if proc.returncode != 0:
            raise RuntimeError(_cli_failure_text(proc.returncode, stdout, stderr))
        lines = (stdout or "").strip().splitlines()
        if not lines:
            raise RuntimeError("yt-dlp не вернул метаданные ссылки")
        return json.loads(lines[-1])

    payload = _run_with_cli_fallbacks(clean_url, base_opts, _call)

    thumb = str(payload.get("thumbnail") or "").strip()
    if not thumb and isinstance(payload.get("thumbnails"), list) and payload["thumbnails"]:
        last_t = payload["thumbnails"][-1]
        if isinstance(last_t, dict):
            thumb = str(last_t.get("url") or "").strip()

    return {
        "url": clean_url,
        "title": str(payload.get("title") or "Без названия").strip(),
        "uploader": str(payload.get("uploader") or payload.get("channel") or "").strip(),
        "duration": float(payload.get("duration") or 0.0),
        "thumbnail": thumb,
        "qualities": _extract_qualities(payload),
    }


def _build_download_request(
    url: str,
    stage_dir: Path,
    *,
    mode: str = "video",
    quality: str = "max",
    start_time: str | None = None,
    end_time: str | None = None,
    filename: str | None = None,
    proxy: str | None = None,
) -> dict[str, Any]:
    """Валидирует параметры и собирает базовые opts yt-dlp (без клиентов/прокси-повторов)."""
    clean_url = validate_media_url(url)
    eff_mode = (mode or "video").strip().lower()
    if eff_mode not in VALID_MODES:
        raise ValueError(f"Неподдерживаемый режим скачивания: {mode}")
    eff_quality = normalize_quality(quality)

    start_sec = parse_timecode_sec(start_time)
    end_sec = parse_timecode_sec(end_time)
    if start_sec is not None and end_sec is not None and end_sec <= start_sec:
        raise ValueError("Время окончания должно быть больше времени начала")

    safe_stem = sanitize_output_stem(filename)
    out_tmpl = str(stage_dir / (f"{safe_stem}.%(ext)s" if safe_stem else "%(title).90s.%(ext)s"))

    opts = _base_ytdlp_cli_opts(proxy)
    opts["outtmpl"] = out_tmpl

    if eff_mode == "video":
        if downloader.is_vk_url(clean_url):
            opts["format"] = downloader.vk_format_for_quality(eff_quality)
        elif eff_quality == "max":
            opts["format"] = "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best[vcodec!=none]"
        else:
            max_h = int(eff_quality.rstrip("p"))
            opts["format"] = (
                f"bestvideo[height<={max_h}][ext=mp4]+bestaudio[ext=m4a]/"
                f"bestvideo[height<={max_h}]+bestaudio/best[height<={max_h}][vcodec!=none]/best[vcodec!=none]"
            )
        opts["merge_output_format"] = "mp4"
    elif eff_mode == "audio":
        opts["format"] = "bestaudio/best"

    return {
        "url": clean_url,
        "mode": eff_mode,
        "quality": eff_quality,
        "start": start_sec,
        "end": end_sec,
        "opts": opts,
    }


def _download_args_from_opts(req: dict[str, Any], opts: dict[str, Any]) -> list[str]:
    eff_mode = str(req["mode"])
    start_sec = req["start"]
    end_sec = req["end"]
    args = downloader._build_cli_args(opts, is_probe=False)
    if downloader._is_youtube_url(str(req["url"])):
        # Кэш yt-dlp может хранить протухшие 403-ответы между попытками клиентов.
        args.append("--no-cache-dir")
    args += ["--newline", "--progress"]

    if eff_mode == "audio":
        args += [
            "-x",
            "--audio-format", "mp3",
            "--audio-quality", "0",
            "--embed-thumbnail",
            "--add-metadata",
        ]
    elif eff_mode == "thumbnail":
        args += [
            "--write-thumbnail",
            "--skip-download",
            "--convert-thumbnails", "jpg",
        ]

    if eff_mode in ("video", "audio") and (start_sec is not None or end_sec is not None):
        s_val = f"{start_sec:.3f}" if start_sec is not None else "0"
        e_val = f"{end_sec:.3f}" if end_sec is not None else "inf"
        args += ["--download-sections", f"*{s_val}-{e_val}", "--force-keyframes-at-cuts"]

    if eff_mode in ("video", "audio"):
        args += ["--print", "after_move:filepath"]

    args += ["--", str(req["url"])]
    return args


def build_download_args(
    url: str,
    stage_dir: Path,
    *,
    mode: str = "video",
    quality: str = "max",
    start_time: str | None = None,
    end_time: str | None = None,
    filename: str | None = None,
    proxy: str | None = None,
) -> list[str]:
    """Собирает CLI-аргументы `yt-dlp` для режимов video / audio (MP3) / thumbnail."""
    req = _build_download_request(
        url,
        stage_dir,
        mode=mode,
        quality=quality,
        start_time=start_time,
        end_time=end_time,
        filename=filename,
        proxy=proxy,
    )
    return _download_args_from_opts(req, req["opts"])


def _unique_dest_file(dest_dir: Path, src_file: Path) -> Path:
    safe_stem = paths.sanitize_windows_name(src_file.stem, max_len=100, fallback="media")
    ext = src_file.suffix or ".bin"
    cand = dest_dir / f"{safe_stem}{ext}"
    resolved_dir = dest_dir.resolve()
    idx = 2
    while cand.exists():
        cand = dest_dir / f"{safe_stem} ({idx}){ext}"
        idx += 1
    resolved_cand = cand.resolve()
    if not resolved_cand.is_relative_to(resolved_dir):
        raise ValueError("Недопустимый путь сохранения")
    return cand


def _cleanup_stage_dir(stage_dir: Path | None) -> None:
    if stage_dir is not None and stage_dir.exists():
        shutil.rmtree(stage_dir, ignore_errors=True)


def _update_task(task_id: str, **patch: Any) -> None:
    with _TASKS_LOCK:
        t = _TASKS.get(task_id)
        if t is not None:
            t.update(patch)


def list_tasks() -> list[dict[str, Any]]:
    with _TASKS_LOCK:
        return [dict(_TASKS[tid]) for tid in reversed(_TASK_ORDER) if tid in _TASKS]


def get_task(task_id: str) -> dict[str, Any] | None:
    with _TASKS_LOCK:
        t = _TASKS.get(task_id)
        return dict(t) if t is not None else None


def cancel_task(task_id: str) -> dict[str, Any] | None:
    with _TASKS_LOCK:
        task = _TASKS.get(task_id)
        if task is None:
            return None
        ev = _CANCEL_EVENTS.get(task_id)
        if ev is not None:
            ev.set()
        proc = _ACTIVE_PROCS.get(task_id)
        stage_dir = _TEMP_ROOTS.get(task_id)
        if task.get("status") in ("queued", "running"):
            task["status"] = "cancelled"
            task["stage"] = "Отменено пользователем"
            task["error"] = ""
        snapshot = dict(task)

    if proc is not None:
        runtime.kill_process_tree(proc)
    if stage_dir is not None:
        _cleanup_stage_dir(stage_dir)
    return snapshot


def stop_all_downloads(wait_timeout: float = 0.0) -> None:
    with _TASKS_LOCK:
        tids = list(_TASK_ORDER)
    for tid in tids:
        cancel_task(tid)
    if wait_timeout > 0:
        with _TASKS_LOCK:
            threads = list(_TASK_THREADS.values())
        deadline = time.monotonic() + float(wait_timeout)
        for th in threads:
            if th is threading.current_thread():
                continue
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            th.join(timeout=rem)


def has_active_downloads() -> bool:
    """True, если есть queued/running задачи или живой поток загрузчика."""
    with _TASKS_LOCK:
        if _ACTIVE_PROCS:
            return True
        for tid in _TASK_ORDER:
            task = _TASKS.get(tid)
            if task and task.get("status") in ("queued", "running"):
                return True
            th = _TASK_THREADS.get(tid)
            if th is not None and th.is_alive():
                return True
    return False


def _pick_final_media_file(stage_dir: Path, printed_lines: list[str], mode: str) -> Path | None:
    for line in reversed(printed_lines):
        cand = Path(line.strip())
        if cand.is_file() and cand.suffix.lower() not in (".part", ".ytdl", ".tmp"):
            return cand

    ignored_exts = {".part", ".ytdl", ".tmp"}
    if mode == "thumbnail":
        allowed = (".jpg", ".jpeg", ".png", ".webp")
        files = [
            p for p in stage_dir.rglob("*")
            if p.is_file() and p.suffix.lower() in allowed and p.suffix.lower() not in ignored_exts
        ]
    else:
        files = [
            p for p in stage_dir.rglob("*")
            if p.is_file() and p.suffix.lower() not in ignored_exts
        ]
    if not files:
        return None
    files.sort(key=lambda p: p.stat().st_size, reverse=True)
    return files[0]


def _stream_download_process(
    task_id: str,
    args: list[str],
    cancel_ev: threading.Event,
) -> tuple[int, list[str]]:
    """Запускает yt-dlp, стримит прогресс в задачу, возвращает (rc, строки вывода)."""
    ytdlp_exe = downloader._require_ytdlp_exe()
    proc = subprocess.Popen(
        [ytdlp_exe, *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=False,
        env=downloader._cli_subprocess_env(),
        **runtime.subprocess_hidden_kwargs(),
    )
    with _TASKS_LOCK:
        _ACTIVE_PROCS[task_id] = proc

    output_lines: list[str] = []
    try:
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            if cancel_ev.is_set():
                runtime.kill_process_tree(proc)
                break
            line = downloader.decode_subprocess_bytes(raw_line).strip()
            if not line:
                continue
            output_lines.append(line)
            m = _PROGRESS_RE.search(line)
            if m:
                pct = max(0.0, min(99.0, float(m.group("pct"))))
                spd = f"{m.group('speed')}{m.group('sunit')}" if m.group("speed") and m.group("sunit") else ""
                eta = str(m.group("eta") or "")
                _update_task(
                    task_id,
                    progress_pct=round(pct, 1),
                    speed=spd,
                    eta=eta,
                    stage="Скачивание…",
                )
            else:
                low = line.lower()
                if low.startswith("[extractaudio]"):
                    _update_task(task_id, progress_pct=96.0, stage="Конвертация в MP3…")
                elif low.startswith("[embedthumbnail]"):
                    _update_task(task_id, progress_pct=98.0, stage="Вшивание обложки в MP3…")
                elif low.startswith("[merger]"):
                    _update_task(task_id, progress_pct=97.0, stage="Сборка MP4…")
                elif low.startswith("[thumbnailsconvertor]"):
                    _update_task(task_id, progress_pct=95.0, stage="Сохранение превью…")
        rc = proc.wait()
    finally:
        with _TASKS_LOCK:
            if _ACTIVE_PROCS.get(task_id) is proc:
                _ACTIVE_PROCS.pop(task_id, None)
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except OSError:
                pass
    return rc, output_lines


def _run_download_worker(task_id: str, payload: dict[str, Any], stage_dir: Path, dest_dir: Path) -> None:
    with _TASKS_LOCK:
        cancel_ev = _CANCEL_EVENTS.get(task_id)
    if cancel_ev is None:
        cancel_ev = threading.Event()
    try:
        _update_task(task_id, status="running", stage="Подключение к источнику…", progress_pct=1.0)
        proxy = network.resolve_active_proxy(probe_local=True)
        req = _build_download_request(
            payload["url"],
            stage_dir,
            mode=payload["mode"],
            quality=payload["quality"],
            start_time=payload.get("start_time"),
            end_time=payload.get("end_time"),
            filename=payload.get("filename"),
            proxy=proxy,
        )

        if cancel_ev.is_set():
            _update_task(task_id, status="cancelled", stage="Отменено пользователем")
            return

        base_opts = req["opts"]
        attempts = (
            _youtube_client_attempts(base_opts, quality=payload["quality"])
            if downloader._is_youtube_url(req["url"])
            else [base_opts]
        )
        all_output: list[str] = []

        def _call(opts: dict[str, Any]) -> bool:
            args = _download_args_from_opts(req, opts)
            rc, lines = _stream_download_process(task_id, args, cancel_ev)
            all_output.extend(lines)
            if cancel_ev.is_set():
                raise downloader.DownloadCancelled("Скачивание отменено пользователем")
            if rc != 0:
                raise RuntimeError(_cli_failure_text(rc, "\n".join(lines[-15:]), ""))
            return True

        _run_with_cli_fallbacks(
            req["url"],
            base_opts,
            _call,
            log=lambda msg: _update_task(task_id, stage=msg),
            attempts=attempts,
        )

        if cancel_ev.is_set():
            _update_task(task_id, status="cancelled", stage="Отменено пользователем", speed="", eta="")
            return

        src_file = _pick_final_media_file(stage_dir, all_output, payload["mode"])
        if src_file is None or not src_file.is_file():
            _update_task(
                task_id,
                status="error",
                stage="Файл не найден",
                error="yt-dlp завершился без итогового файла",
                speed="",
                eta="",
            )
            return

        dest_dir.mkdir(parents=True, exist_ok=True)
        final_path = _unique_dest_file(dest_dir, src_file)
        shutil.move(str(src_file), str(final_path))
        _update_task(
            task_id,
            status="done",
            progress_pct=100.0,
            stage="Готово",
            output_path=str(final_path),
            title=payload.get("title") or final_path.stem,
            speed="",
            eta="",
            error="",
        )
    except Exception as exc:
        if cancel_ev.is_set():
            _update_task(task_id, status="cancelled", stage="Отменено пользователем", speed="", eta="")
        else:
            _update_task(
                task_id,
                status="error",
                stage="Ошибка",
                error=str(exc) or exc.__class__.__name__,
                speed="",
                eta="",
            )
    finally:
        with _TASKS_LOCK:
            proc_ref = _ACTIVE_PROCS.pop(task_id, None)
            _TEMP_ROOTS.pop(task_id, None)
            th = _TASK_THREADS.get(task_id)
            if th is threading.current_thread():
                _TASK_THREADS.pop(task_id, None)
        if proc_ref is not None and proc_ref.stdout is not None:
            try:
                proc_ref.stdout.close()
            except OSError:
                pass
        _cleanup_stage_dir(stage_dir)


def start_download(
    *,
    url: str,
    mode: str = "video",
    quality: str = "max",
    start_time: str | None = None,
    end_time: str | None = None,
    filename: str | None = None,
    title: str | None = None,
    thumbnail: str | None = None,
) -> dict[str, Any]:
    """Валидирует параметры и запускает фоновую задачу скачивания."""
    clean_url = validate_media_url(url)
    eff_mode = (mode or "video").strip().lower()
    if eff_mode not in VALID_MODES:
        raise ValueError(f"Неизвестный режим: {mode}")
    eff_quality = normalize_quality(quality)

    start_sec = parse_timecode_sec(start_time)
    end_sec = parse_timecode_sec(end_time)
    if start_sec is not None and end_sec is not None and end_sec <= start_sec:
        raise ValueError("Время окончания должно быть больше времени начала")

    dest_dir = paths.downloads_dir()
    task_id = f"dl_{secrets.token_hex(6)}"
    stage_dir = dest_dir / f".tmp_{task_id}"
    stage_dir.mkdir(parents=True, exist_ok=True)

    task: dict[str, Any] = {
        "id": task_id,
        "url": clean_url,
        "title": (title or "").strip() or clean_url,
        "mode": eff_mode,
        "quality": eff_quality if eff_mode == "video" else ("MP3" if eff_mode == "audio" else "JPG"),
        "start_time": (start_time or "").strip(),
        "end_time": (end_time or "").strip(),
        "filename": sanitize_output_stem(filename),
        "thumbnail": (thumbnail or "").strip(),
        "status": "queued",
        "progress_pct": 0.0,
        "speed": "",
        "eta": "",
        "stage": "В очереди…",
        "output_path": "",
        "error": "",
        "created_at": _now_iso(),
    }
    payload = {
        "url": clean_url,
        "mode": eff_mode,
        "quality": eff_quality,
        "start_time": start_time,
        "end_time": end_time,
        "filename": filename,
        "title": title,
    }
    ev = threading.Event()
    worker_thread = threading.Thread(
        target=_run_download_worker,
        args=(task_id, payload, stage_dir, dest_dir),
        name=f"media-dl-{task_id}",
        daemon=True,
    )
    with _TASKS_LOCK:
        _TASKS[task_id] = task
        _TASK_ORDER.append(task_id)
        _CANCEL_EVENTS[task_id] = ev
        _TEMP_ROOTS[task_id] = stage_dir
        _TASK_THREADS[task_id] = worker_thread
        overflow = len(_TASK_ORDER) - 50
        if overflow > 0:
            for old_id in list(_TASK_ORDER):
                if overflow <= 0:
                    break
                if old_id == task_id or old_id in _ACTIVE_PROCS:
                    continue
                old_task = _TASKS.get(old_id)
                if old_task is not None and str(old_task.get("status") or "queued") in ("queued", "running"):
                    continue
                _TASK_ORDER.remove(old_id)
                _TASKS.pop(old_id, None)
                _CANCEL_EVENTS.pop(old_id, None)
                _TASK_THREADS.pop(old_id, None)
                _TEMP_ROOTS.pop(old_id, None)
                overflow -= 1
    try:
        worker_thread.start()
    except Exception as exc:
        with _TASKS_LOCK:
            _TASKS.pop(task_id, None)
            _CANCEL_EVENTS.pop(task_id, None)
            _TASK_THREADS.pop(task_id, None)
            _TEMP_ROOTS.pop(task_id, None)
            if task_id in _TASK_ORDER:
                _TASK_ORDER.remove(task_id)
        _cleanup_stage_dir(stage_dir)
        raise RuntimeError(f"Не удалось запустить фоновую загрузку: {exc}") from exc
    return dict(task)


def open_downloads_folder(target_file: str | None = None) -> str:
    """Открывает папку загрузок (или выделяет конкретный файл внутри неё)."""
    dest_dir = paths.downloads_dir()
    dest_dir.mkdir(parents=True, exist_ok=True)
    raw = (target_file or "").strip()
    if raw:
        cand = Path(raw)
        try:
            if cand.resolve().is_relative_to(dest_dir.resolve()) and cand.is_file():
                return runtime.reveal_file_native(cand)
        except OSError:
            pass
    return runtime.open_folder_native(dest_dir)
