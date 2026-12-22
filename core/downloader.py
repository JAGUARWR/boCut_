"""Скачивание видео по ссылке (YouTube, Twitch и др.) через yt-dlp в папку temp/.

Сетевые сбои (SSL EOF, обрывы, таймауты) переживают повторные попытки с
перебором клиентов YouTube: VPN/провайдер может рвать TLS к player API
одного клиента, но пропускать другой.
"""
from __future__ import annotations

import importlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

from core import network, runtime, runtime_rules, source_cache, youtube_auth
from core.fs_utils import safe_unlink
from core.youtube_auth import (  # noqa: F401
    detect_installed_browsers,
    format_netscape_cookies,
    has_youtube_auth_cookies,
    write_netscape_cookies,
)


class DownloadCancelled(RuntimeError):
    pass


class StalledDownload(RuntimeError):
    """Скорость упала почти до нуля - переподключаемся к источнику."""


class BrowserCookieError(RuntimeError):
    """Ошибка чтения/расшифровки куки напрямую из браузера (DPAPI / lock / missing DB)."""


class YouTubeBotCheckError(RuntimeError):
    """YouTube потребовал подтверждение / cookies."""
    code = "youtube_auth_required"


YOUTUBE_AUTH_HINT_MSG = (
    "YouTube ограничил загрузку (проверка на бота). Смените IP или прокси и повторите позже."
)


class YouTubeAuthRequiredError(YouTubeBotCheckError):
    """Все автоматические обходы антибота YouTube исчерпаны — нужен вход в 1 клик."""
    code = "youtube_auth_required"

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or YOUTUBE_AUTH_HINT_MSG)


YOUTUBE_BOT_CHECK_MSG = YOUTUBE_AUTH_HINT_MSG


# Watchdog: trickle-зависание (скорость есть, но почти нулевая)
# не ловится socket_timeout, поэтому следим за скоростью прямо в progress-хуке.
STALL_SPEED = 45 * 1024
STALL_SECONDS = 45.0
_direct_env_state = threading.local()


def _ensure_ffmpeg_path(ffmpeg_location: Path) -> None:
    ffmpeg_dir = str(ffmpeg_location)
    if ffmpeg_dir not in os.environ.get("PATH", "").split(os.pathsep):
        os.environ["PATH"] = ffmpeg_dir + os.pathsep + os.environ.get("PATH", "")


def _ffmpeg_bin(ffmpeg_location: Path) -> str:
    name = "ffmpeg.exe" if sys.platform.startswith("win") else "ffmpeg"
    return str(Path(ffmpeg_location) / name)


def _system_proxy() -> str | None:
    """Прокси из env или системных настроек Windows (единый резолвер core.network).

    yt-dlp НЕ читает системный прокси Windows сам: без этого он ходит напрямую,
    а прямые TLS-соединения к YouTube из РФ обрываются (SSL EOF). Браузер при
    этом работает, потому что системный прокси использует он.
    """
    if getattr(_direct_env_state, "strip_proxy_depth", 0) > 0:
        return None
    return network.resolve_active_proxy()


_NETWORK_MARKERS = (
    "SSL", "EOF", "timed out", "timeout", "Connection", "connection",
    "network", "Network", "Unable to download", "Remote end closed",
    "reset by peer", "Temporary failure",
    "Failed to resolve", "getaddrinfo failed", "NameResolutionError",
)

_DNS_ERROR_MARKERS = (
    "failed to resolve",
    "getaddrinfo failed",
    "nameresolutionerror",
    "temporary failure in name resolution",
    "name or service not known",
)

_BOT_CHECK_MARKERS = (
    "sign in to confirm",
    "not a bot",
    "confirm your age",
    "use --cookies",
    "cookies-from-browser",
    "login required",
)

# Клиенты YouTube по порядку попыток: сначала дефолтные клиенты yt-dlp (с куками),
# затем резервные клиенты на случай обрыва TLS/сети.
_CLIENT_ATTEMPTS = (
    None,
    {"player_client": ["android", "tv"]},
    {"player_client": ["ios"]},
    {"player_client": ["mweb"]},
)

# Ошибки, после которых имеет смысл сменить клиента/формат, а не падать сразу.
# new_player_ytcfg и "cannot access local variable" — баг экстрактора yt-dlp на
# клиенте web; ios ломается на "Requested format is not available"; 403 и
# "Sign in to confirm" лечатся сменой клиента.
_YOUTUBE_CLIENT_FAILURE_MARKERS = (
    "new_player_ytcfg",
    "cannot access local variable",
    "requested format is not available",
    "http error 403",
    "unable to download video data",
    "nsig",
    "invalid player client",
    "unsupported client",
    "failed to extract any player response",
)
# "Sign in to confirm" намеренно НЕ здесь: его обрабатывает отдельный контур
# _run_with_youtube_levels (куки/браузер/антибот), иначе теряется русская подсказка.

# Цепочка фолбэков для ВИДЕО на YouTube (аудит пользовательских жалоб):
# 1) tv_embedded+android_vr, 2) android+mweb, 3) нативный дефолт без -f.
# web и ios намеренно исключены: на них ловим new_player_ytcfg и
# "Requested format is not available".
_YOUTUBE_VIDEO_CHAIN = (
    {"player_client": ["tv", "android_vr"], "format": "bv*+ba/b"},
    {"player_client": ["android_vr"], "format": "bv*+ba/b"},
    {"player_client": ["web_safari"], "format": "bv*+ba/b"},
    {"player_client": ["web", "default"], "format": "bv*+ba/b"},
    # Последний шаг тоже мерджит видео+аудио: одиночный "best" отдавал 360p (format 18).
    {"player_client": None, "format": "bv*+ba/b"},
)


class _LowQualityError(RuntimeError):
    """Скачался поток ниже 480p при запросе 720p+ — пробуем следующий шаг цепочки."""


def _is_youtube_client_failure(message: str) -> bool:
    low = (message or "").lower()
    return any(marker in low for marker in _YOUTUBE_CLIENT_FAILURE_MARKERS)


def _min_expected_height(max_quality: str | None) -> int:
    """Минимально допустимая высота для запрошенного качества (0 = не проверять)."""
    try:
        from core import source_cache

        requested = source_cache.parse_quality_height(max_quality)
    except Exception:
        requested = 0
    return requested if requested >= 720 else 0


def _video_height(path: Path | str | None, ffprobe: str | None = None) -> int:
    """Короткая сторона видеопотока через ffprobe (учитывает вертикальные Shorts; 0 при сбое)."""
    if not path:
        return 0
    probe_bin = ffprobe or runtime.find_ffprobe()
    if not probe_bin:
        return 0
    try:
        from utils.system_check import run_hidden

        proc = run_hidden(
            [
                probe_bin, "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height", "-of", "csv=p=0", str(path),
            ],
            capture_output=True, text=True, timeout=15,
        )
        if proc.returncode != 0:
            return 0
        for line in (proc.stdout or "").strip().splitlines():
            nums = [int(tok) for tok in line.replace(",", " ").split() if tok.isdigit() and int(tok) > 0]
            if len(nums) >= 2:
                return min(nums[0], nums[1])
            if len(nums) == 1:
                return nums[0]
    except Exception:
        pass
    return 0


def _youtube_video_attempts(quality_format: str | None = None) -> tuple[dict, ...]:
    """Цепочка фолбэков для видео: клиент + формат (см. _YOUTUBE_VIDEO_CHAIN).

    Если задан max_quality, его селектор подставляется во все шаги, включая
    последний: раньше там стоял одиночный «best», который отдавал 360p.
    """
    out: list[dict] = []
    for attempt in _YOUTUBE_VIDEO_CHAIN:
        item = dict(attempt)
        if quality_format and item.get("format") == "bv*+ba/b":
            item["format"] = quality_format
        out.append(item)
    return tuple(out)


def _attempt_clients(attempt: dict) -> dict | None:
    pc = attempt.get("player_client")
    return {"player_client": list(pc)} if pc else None


def _apply_attempt(cur_opts: dict, attempt: dict) -> dict:
    """Копия opts с клиентом/форматом конкретной попытки (этап 3 — без -f)."""
    clients = _attempt_clients(attempt)
    if clients:
        cur_opts["extractor_args"] = {"youtube": clients}
    fmt = attempt.get("format")
    if fmt:
        cur_opts["format"] = fmt
    return cur_opts


def _python_ytdlp_available() -> bool:
    try:
        import importlib.util

        return importlib.util.find_spec("yt_dlp") is not None
    except Exception:
        return False


def _is_network_error(message: str) -> bool:
    return any(marker in message for marker in _NETWORK_MARKERS)


def _is_dns_error(message: str) -> bool:
    low = (message or "").lower()
    return any(marker in low for marker in _DNS_ERROR_MARKERS)


def _effective_client_attempts() -> tuple[dict | None, ...]:
    """Клиенты YouTube с учётом удалённых runtime_rules.json."""
    try:
        rules = runtime_rules.load_runtime_rules(force_refresh=False)
        yt_clients = (rules.get("ytdlp") or {}).get("youtube_player_clients") or ["android", "tv"]
    except Exception:
        yt_clients = ["android", "tv"]
    return (
        None,
        {"player_client": list(yt_clients)},
        {"player_client": ["ios"]},
        {"player_client": ["mweb"]},
    )


def _should_use_twitch_ffmpeg() -> bool:
    try:
        rules = runtime_rules.load_runtime_rules(force_refresh=False)
        return str((rules.get("ytdlp") or {}).get("twitch_m3u8_downloader") or "native").lower() == "ffmpeg"
    except Exception:
        return False


def _is_format_unavailable_error(message: str) -> bool:
    return "requested format is not available" in (message or "").lower()


def decode_subprocess_bytes(raw: bytes | str | None) -> str:
    """Безопасно декодирует вывод yt-dlp на Windows (UTF-8 -> cp1251 -> cp866 -> replace)."""
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw
    for enc in ("utf-8", "cp1251", "cp866"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _maybe_retry_recoverable(
    exc: Exception,
    cur_opts: dict,
    log: Callable[[str], None],
    *,
    clients: dict | None = None,
    preserve_vcodec: bool = False,
    url: str = "",
) -> dict | None:
    """Возвращает обновлённые opts для немедленного повтора при HLS-разрыве, DNS-сбое или недоступном формате."""
    if _is_hls_init_fragment_error(exc) and not cur_opts.get("_hls_ffmpeg_retried"):
        log("HLS: повторный #EXT-X-MAP после медиа-фрагментов — переключаюсь на m3u8:ffmpeg…")
        nxt = _apply_hls_ffmpeg_downloader(cur_opts, cur_opts.get("ffmpeg_location"))
        nxt["_hls_ffmpeg_retried"] = True
        return nxt
    if _is_format_unavailable_error(str(exc)) and not cur_opts.get("_format_retried"):
        nxt = dict(cur_opts)
        nxt["_format_retried"] = True
        fmt_cur = str(nxt.get("format") or "")
        is_audio = ("audio" in str(nxt.get("outtmpl") or "").lower()) or (
            ("ba" in fmt_cur or "bestaudio" in fmt_cur) and "bestvideo" not in fmt_cur and "bv" not in fmt_cur
        )
        nxt["format"] = "bestaudio/best" if is_audio else (
            "bestvideo[vcodec!=none]+bestaudio/best[vcodec!=none]" if preserve_vcodec
            else "bestvideo+bestaudio/best[vcodec!=none]"
        )
        is_yt = bool(url and _is_youtube_url(url))
        fallback_pc = ["tv_embedded", "android_vr"] if is_yt else []
        if is_yt:
            ex_args = dict(nxt.get("extractor_args") or {})
            ex_args["youtube"] = {"player_client": fallback_pc}
            nxt["extractor_args"] = ex_args
        log(
            f"Формат недоступен — повторяю с универсальным '{nxt['format']}'"
            + (f" и клиентом {','.join(fallback_pc)}…" if fallback_pc else "…")
        )
        return nxt
    try:
        rules = runtime_rules.load_runtime_rules(force_refresh=False)
        allow_ipv4_retry = bool((rules.get("ytdlp") or {}).get("force_ipv4_on_dns_error", True))
    except Exception:
        allow_ipv4_retry = True
    if allow_ipv4_retry and _is_dns_error(str(exc)) and not cur_opts.get("_dns_retried"):
        nxt = dict(cur_opts)
        nxt["force_ipv4"] = True
        nxt["source_address"] = "0.0.0.0"
        nxt["_dns_retried"] = True
        if not nxt.get("proxy"):
            detected = network.resolve_active_proxy(probe_local=True)
            if detected:
                nxt["proxy"] = detected
                log(
                    f"DNS-сбой: обнаружен локальный прокси {network.mask_proxy_url(detected)}, "
                    "повторяю с --force-ipv4…"
                )
                return nxt
        log("DNS-сбой (Failed to resolve) — повторяю с --force-ipv4…")
        return nxt
    return None


def _format_final_network_error(url: str, last_error: Exception | None) -> str:
    err_str = str(last_error or "")
    if is_vk_url(url) and is_vk_auth_error(err_str):
        return vk_auth_message(err_str)
    if is_kick_url(url) and is_kick_block_error(err_str):
        return kick_block_message(err_str)
    if _is_dns_error(err_str):
        return (
            "Не удалось подключиться к серверу (ошибка DNS: Failed to resolve). "
            "Включите VPN в режиме TUN/системного прокси или укажите прокси в «Настройки → Сеть и прокси», "
            "либо скачайте видео через cobalt.tools и выберите как локальный «Файл»."
        )
    if "youtube.com" in url.lower() or "youtu.be" in url.lower():
        return (
            f"Загрузка с YouTube не удалась (сеть/VPN). Проверьте прокси в «Настройки → Сеть и прокси» "
            f"или скачайте через cobalt.tools и загрузите как «Файл». Последняя ошибка: {err_str[:240]}"
        )
    return f"Загрузка не удалась во всех попытках (сеть/VPN). Последняя ошибка: {err_str[:300]}"


def _is_bot_check_error(message: str) -> bool:
    low = (message or "").lower()
    return any(marker in low for marker in _BOT_CHECK_MARKERS)


_CHROMIUM_DPAPI_BROWSERS = frozenset({
    "chrome", "edge", "brave", "opera", "yandex", "vivaldi", "chromium",
})


def _log_url(url: str) -> str:
    """Путь и параметры подписанных ссылок могут содержать ключи доступа."""
    try:
        return urllib.parse.urlsplit(url).hostname or "источник"
    except ValueError:
        return "источник"


def _clean_ytdlp_error(raw: str, max_chars: int = 800) -> str:
    """Удаляет повторяющиеся подряд строки и дублирующиеся ERROR:-сообщения yt-dlp."""
    deduped: list[str] = []
    seen_errors: set[str] = set()
    prev_norm = ""
    for line in (raw or "").splitlines():
        s = line.strip()
        if not s:
            continue
        norm = s.lower()
        if norm == prev_norm:
            continue
        if norm.startswith("error:"):
            if norm in seen_errors:
                continue
            seen_errors.add(norm)
        deduped.append(s)
        prev_norm = norm
    text = "\n".join(deduped).strip()
    text = re.sub(r"(?i)(?:https?|socks[45]h?)://[^\s]+", lambda m: _log_url(m[0]), text)
    if len(text) > max_chars:
        # Не режем первую строку с причиной по середине слова: сохраняем
        # ERROR:-строки целиком и добавляем хвост технического вывода.
        lines = text.splitlines()
        err_lines = [ln for ln in lines if ln.strip().lower().startswith(("error:", "warning:"))]
        tail = text[-max_chars:].lstrip()
        head = "\n".join(err_lines[:3]).strip()
        if head and head not in tail:
            text = f"{head}\n{tail}".strip()
        else:
            text = tail
    return text


def _is_browser_cookie_error(message: str, opts: dict | None = None) -> bool:
    """Распознаёт сбои чтения куки из браузера (Chrome/Edge DPAPI, App-Bound, lock, missing DB)."""
    if opts is not None and not opts.get("cookiesfrombrowser"):
        return False
    low = (message or "").lower()
    if (
        "failed to decrypt with dpapi" in low
        or "dpapi" in low
        or "app-bound" in low
        or "appbound" in low
    ):
        return True
    if ("cookie" in low or "cookies" in low) and any(
        marker in low for marker in (
            "could not copy",
            "could not find",
            "cookie database",
            "cookies database",
            "permissionerror",
            "permission denied",
            "database is locked",
            "sqlite3.operationalerror",
            "failed to decrypt",
            "locked",
        )
    ):
        return True
    return False


def _reraise_if_fatal_ytdlp_error(exc: Exception, opts_run: dict) -> str:
    """Классифицирует ошибку yt-dlp (DPAPI/куки, антибот или несетевой сбой) и очищает дубли."""
    raw_msg = str(exc)
    clean_msg = _clean_ytdlp_error(raw_msg) or raw_msg
    if _is_browser_cookie_error(clean_msg, opts_run):
        raise BrowserCookieError(clean_msg) from exc
    if _is_bot_check_error(clean_msg):
        raise YouTubeBotCheckError(clean_msg) from exc
    if not _is_network_error(clean_msg):
        if clean_msg != raw_msg:
            raise RuntimeError(clean_msg) from exc
        raise exc
    return clean_msg


def detect_js_runtime() -> str | None:
    """Определяет доступный JS-рантайм ('deno' | 'node' | None)."""
    if runtime.find_deno():
        return "deno"
    if shutil.which("node"):
        return "node"
    return None


YTDLP_EXE_RELEASE_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe"
SLOW_SPEED_WARN_BPS = 300 * 1024
SLOW_SPEED_WARN_SECONDS = 20.0

_QUALITY_FORMAT_MAP = {
    "720p": (
        "bestvideo[vcodec!=none][height<=720]+bestaudio/"
        "best[vcodec!=none][height<=720]/"
        "bestvideo[vcodec!=none]+bestaudio/best[vcodec!=none]"
    ),
    "1080p": (
        "bestvideo[vcodec!=none][height<=1080]+bestaudio/"
        "best[vcodec!=none][height<=1080]/"
        "bestvideo[vcodec!=none]+bestaudio/best[vcodec!=none]"
    ),
    "max": (
        "bestvideo+bestaudio/bestvideo[vcodec!=none]+bestaudio/"
        "best[vcodec!=none]"
    ),
}


def normalize_max_quality(value: str | None) -> str:
    raw = (value or "").strip().lower()
    if raw in ("720", "720p"):
        return "720p"
    if raw in ("max", "макс", "best", "4k", "2160p"):
        return "max"
    return "1080p"


def format_for_quality(max_quality: str | None = None) -> str:
    q = normalize_max_quality(max_quality if max_quality is not None else os.environ.get("YTDLP_MAX_QUALITY"))
    return _QUALITY_FORMAT_MAP[q]


def build_ytdlp_opts(extra: dict | None = None) -> dict:
    """Единый билдер опций yt-dlp: прокси, cookies (.env), JS-рантайм, IPv4 и ускорение."""
    opts: dict = {
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "retries": 3,
        "fragment_retries": 5,
        "socket_timeout": 30,
        "continuedl": True,
        "concurrent_fragment_downloads": 8,
        "force_ipv4": True,
        "source_address": "0.0.0.0",
        "http_chunk_size": 10 * 1024 * 1024,
    }
    proxy = _system_proxy()
    if proxy:
        opts["proxy"] = proxy

    deno_bin = runtime.find_deno()
    if deno_bin:
        _ensure_ffmpeg_path(Path(deno_bin).parent)
    elif shutil.which("node"):
        opts["js_runtimes"] = {"node": {}}

    cfile = youtube_auth.active_youtube_cookies_file()
    cookies_browser = (os.environ.get("YTDLP_COOKIES_BROWSER") or "").strip().lower()
    if cfile is not None:
        opts["cookiefile"] = str(cfile)
    elif cookies_browser and cookies_browser not in ("выкл", "none", "off", "-"):
        opts["cookiesfrombrowser"] = (cookies_browser,)

    if extra:
        opts.update(extra)
    return opts


def _fmt_speed(bps: float) -> str:
    if bps <= 0:
        return ""
    if bps >= 1024 * 1024:
        return f"{bps / (1024 * 1024):.1f} МБ/с"
    return f"{bps / 1024:.0f} КБ/с"


def _fmt_eta(seconds: float | None) -> str:
    if seconds is None or seconds <= 0:
        return ""
    sec = round(seconds)
    if sec < 60:
        return f"~{sec} с"
    m, s = divmod(sec, 60)
    return f"~{m}м {s:02d}с"


def _parse_speed_bps(value_str: str | None, unit_str: str | None) -> float:
    if not value_str or not unit_str:
        return 0.0
    try:
        val = float(value_str)
    except (TypeError, ValueError):
        return 0.0
    if val <= 0:
        return 0.0
    u = unit_str.strip().lower()
    if u.startswith(("g",)):
        return val * 1024 * 1024 * 1024
    if u.startswith(("m",)):
        return val * 1024 * 1024
    if u.startswith(("k",)):
        return val * 1024
    return val


class _LowSpeedTracker:
    """Отслеживает стабильно низкую скорость (< 300 КБ/с дольше 20 с) для подсказки про VPN."""

    def __init__(
        self,
        threshold_bps: float = SLOW_SPEED_WARN_BPS,
        min_seconds: float = SLOW_SPEED_WARN_SECONDS,
    ) -> None:
        self.threshold_bps = float(threshold_bps)
        self.min_seconds = float(min_seconds)
        self.low_since: float | None = None

    def update(self, speed_bps: float, now: float | None = None) -> bool:
        t = time.monotonic() if now is None else now
        if speed_bps > 0 and speed_bps < self.threshold_bps:
            if self.low_since is None:
                self.low_since = t
            return (t - self.low_since) >= self.min_seconds
        if speed_bps >= self.threshold_bps:
            self.low_since = None
        return False


def _format_dl_status(label: str, d: dict, *, slow_warn: bool = False) -> tuple[str, float | None]:
    total = float(d.get("total_bytes") or d.get("total_bytes_estimate") or 0)
    got = float(d.get("downloaded_bytes") or 0)
    frac = min(got / total, 1.0) if total > 0 else None
    parts = [f"{label} {frac:.0%}" if frac is not None else label]
    spd = _fmt_speed(float(d.get("speed") or 0))
    if spd:
        parts.append(spd)
    if total > 0:
        parts.append(f"{got / (1024 * 1024):.1f}/{total / (1024 * 1024):.1f} МБ")
    elif got > 0:
        parts.append(f"{got / (1024 * 1024):.1f} МБ")
    eta = _fmt_eta(d.get("eta"))
    if eta:
        parts.append(eta)
    if slow_warn:
        parts.append("⚠ низкая скорость сети")
    return " · ".join(parts), frac


_CLI_PROGRESS_RE = re.compile(
    r"\[download\]\s+(?P<pct>\d+(?:\.\d+)?)%"
    r"(?:\s+of\s+~?\s*(?P<total>[\d.]+)(?P<tunit>[KMGTP]?i?B))?"
    r"(?:.*?\bat\s+(?P<speed>[\d.]+)(?P<sunit>[KMGTP]?i?B/s))?"
    r"(?:.*?\bETA\s+(?P<eta>[0-9:]+))?",
    re.I,
)


def _format_cli_progress(
    match: re.Match[str],
    label: str = "Загрузка:",
    *,
    slow_warn: bool = False,
) -> tuple[str, float, float]:
    pct = min(max(float(match.group("pct")) / 100.0, 0.0), 1.0)
    bps = _parse_speed_bps(match.group("speed"), match.group("sunit"))
    parts = [f"{label} {pct:.0%}"]
    spd_txt = _fmt_speed(bps)
    if spd_txt:
        parts.append(spd_txt)
    elif match.group("speed") and match.group("sunit"):
        parts.append(f"{match.group('speed')}{match.group('sunit')}")
    if match.group("total"):
        parts.append(f"{match.group('total')}{match.group('tunit')}")
    if match.group("eta"):
        parts.append(f"ETA {match.group('eta')}")
    if slow_warn:
        parts.append("⚠ низкая скорость сети")
    return " · ".join(parts), pct, bps


def _find_ytdlp_exe_or_none() -> str | None:
    from core import paths

    return paths.find_ytdlp()


def _require_ytdlp_exe() -> str:
    exe = _find_ytdlp_exe_or_none()
    if not exe:
        raise RuntimeError(
            "Не найден yt-dlp.exe (ни в %LocalAppData%\\boCut\\bin, ни рядом с приложением). "
            "Поместите yt-dlp.exe в папку bin или переустановите boCut Studio."
        )
    return exe


def _is_twitch_vod_url(url: str) -> bool:
    low = (url or "").strip().lower()
    return "twitch.tv/videos/" in low


# --- Twitch: обход региональной блокировки прокси -----------------------------
TWITCH_REGION_BLOCK_MARKERS = ("anonymizer_blocked", "content restricted in region")
TWITCH_PROXY_FALLBACK_MSG = (
    "Twitch заблокировал IP прокси — пробую подключиться напрямую без прокси…"
)
TWITCH_REGION_HINT_MSG = (
    "Twitch заблокировал ваш VPN/прокси (региональное ограничение). "
    "Отключите VPN для Twitch или смените сервер"
)

_PROXY_ENV_KEYS_LOWER = frozenset(
    {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}
)


def is_twitch_url(url: str) -> bool:
    """True для twitch.tv/twitch.com (включая клипы и VOD)."""
    low = (url or "").strip().lower()
    return "twitch.tv" in low or "twitch.com" in low


def is_twitch_region_blocked(message: str) -> bool:
    low = (message or "").lower()
    return any(marker in low for marker in TWITCH_REGION_BLOCK_MARKERS)


# --- VK Video и Kick: нормализация ссылок, авторизация и обход Cloudflare --------
_VK_HOST_RE = re.compile(r"^(?:(?:www|m|new|vksport)\.)?(?:vk\.com|vk\.ru|vkvideo\.ru)$")
_KICK_HOSTS = frozenset({"kick.com", "www.kick.com", "m.kick.com"})
_KICK_RESERVED = frozenset({
    "video", "videos", "categories", "search", "auth", "clips", "following",
    "browse", "settings", "dashboard", "login", "signup",
})
_VK_ID_RE = r"-?\d+_\d+"
_KICK_CLIP_RE = re.compile(r"^clip_[\w-]+$", re.I)
_KICK_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$"
)
_KICK_CHANNEL_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")

VK_AUTH_HINT_MSG = (
    "VK Video требует авторизацию или видео закрыто настройками приватности. "
    "Загрузите cookies.txt от vk.com в «Настройки → Обход проверки YouTube» "
    "(или включите VPN/прокси) и повторите загрузку."
)
KICK_BLOCK_HINT_MSG = (
    "Kick ограничил загрузку (Cloudflare/403). Включите VPN или смените прокси/сервер, "
    "обновите yt-dlp в настройках и повторите попытку."
)
_VK_AUTH_ERROR_MARKERS = (
    "login", "log in", "sign in", "signin", "auth", "access denied", "access closed",
    "private", "registered users", "unauthorized", "forbidden", "http error 403",
    "403", "video is unavailable", "deleted", "cookies", "cookie",
    "требуется авторизация", "доступ ограничен",
)
_KICK_BLOCK_ERROR_MARKERS = (
    "cloudflare", "just a moment", "cf-chl", "challenge-platform", "cf-ray",
    "http error 403", "403 forbidden", "status code 403", "error 403", "403",
)


def _clean_url_input(url: str) -> str | None:
    raw = str(url or "").strip()
    if not raw or any(ord(c) < 32 for c in raw) or "\\" in raw:
        return None
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https"):
        return None
    if parts.username is not None or parts.password is not None or parts.port is not None:
        return None
    if not parts.hostname:
        return None
    return raw


def _is_vk_host(host: str) -> bool:
    return bool(_VK_HOST_RE.match((host or "").lower()))


def _is_kick_host(host: str) -> bool:
    return (host or "").lower() in _KICK_HOSTS


def normalize_vk_url(url: str) -> str | None:
    """Приводит ссылки VK Video / vkvideo.ru / vk.ru / m.vk.com к https://vk.com/video-123_456."""
    raw = _clean_url_input(url)
    if not raw:
        return None
    parts = urllib.parse.urlsplit(raw)
    if not _is_vk_host(parts.hostname or ""):
        return None
    path = urllib.parse.unquote(parts.path or "")
    kind = ""
    video_id = ""
    match = re.match(rf"^/?(video|clip)({_VK_ID_RE})(?:/|$)", path, re.I)
    if match:
        kind = match.group(1).lower()
        video_id = match.group(2)
    elif re.search(r"/video_ext\.php/?$", path, re.I):
        qs = urllib.parse.parse_qs(parts.query)
        oid = (qs.get("oid") or [""])[0].strip()
        vid = (qs.get("id") or [""])[0].strip()
        if re.fullmatch(r"-?\d+", oid) and re.fullmatch(r"\d+", vid):
            kind, video_id = "video", f"{oid}_{vid}"
    if not kind:
        for raw_z in urllib.parse.parse_qs(parts.query, keep_blank_values=True).get("z", []):
            z = urllib.parse.unquote(raw_z)
            z_match = re.search(rf"(?:^|[/?&])(video|clip)({_VK_ID_RE})", z, re.I)
            if z_match:
                kind = z_match.group(1).lower()
                video_id = z_match.group(2)
                break
    if not kind or not video_id:
        return None
    return f"https://vk.com/{kind}{video_id}"


def normalize_kick_url(url: str) -> str | None:
    """Приводит ссылки Kick (канал, /videos/<uuid>, /clips/<id>) к каноническому виду."""
    raw = _clean_url_input(url)
    if not raw:
        return None
    parts = urllib.parse.urlsplit(raw)
    if not _is_kick_host(parts.hostname or ""):
        return None
    segments = [seg for seg in (parts.path or "").split("/") if seg]
    if not segments:
        return None
    channel = segments[0]
    if not _KICK_CHANNEL_RE.fullmatch(channel) or channel.lower() in _KICK_RESERVED:
        return None
    channel_low = channel.lower()
    if len(segments) == 1:
        clip_param = (urllib.parse.parse_qs(parts.query).get("clip") or [""])[0].strip()
        if clip_param:
            if not _KICK_CLIP_RE.fullmatch(clip_param):
                return None
            return f"https://kick.com/{channel_low}/clips/{clip_param}"
        return f"https://kick.com/{channel_low}"
    if len(segments) == 3 and segments[1].lower() == "videos":
        video_uuid = segments[2]
        if not _KICK_UUID_RE.fullmatch(video_uuid):
            return None
        return f"https://kick.com/{channel_low}/videos/{video_uuid.lower()}"
    if len(segments) == 3 and segments[1].lower() == "clips":
        clip_id = segments[2]
        if not _KICK_CLIP_RE.fullmatch(clip_id):
            return None
        return f"https://kick.com/{channel_low}/clips/{clip_id}"
    return None


def normalize_platform_url(url: str) -> str:
    """Нормализует известные VK/Kick-ссылки; остальные http(s)-ссылки возвращает как есть."""
    raw = str(url or "").strip()
    try:
        parts = urllib.parse.urlsplit(raw)
        host = (parts.hostname or "").lower()
    except ValueError:
        return raw
    if _is_vk_host(host):
        normalized = normalize_vk_url(raw)
        if not normalized:
            raise ValueError(
                "Нужна ссылка на видео VK Video вида https://vk.com/video-123_456 или /clip-123_456."
            )
        return normalized
    if _is_kick_host(host):
        normalized = normalize_kick_url(raw)
        if not normalized:
            raise ValueError(
                "Нужна ссылка Kick на канал, клип /clips/<id> или запись /videos/<uuid>."
            )
        return normalized
    return raw


def is_vk_url(url: str) -> bool:
    return normalize_vk_url(url) is not None


def is_kick_url(url: str) -> bool:
    return normalize_kick_url(url) is not None


def is_vk_auth_error(message: str) -> bool:
    low = (message or "").lower()
    return any(marker in low for marker in _VK_AUTH_ERROR_MARKERS)


def is_kick_block_error(message: str) -> bool:
    low = (message or "").lower()
    return any(marker in low for marker in _KICK_BLOCK_ERROR_MARKERS)


def kick_block_message(detail: str = "") -> str:
    clean = _clean_ytdlp_error(detail, 200) if detail else ""
    if clean.startswith(KICK_BLOCK_HINT_MSG):
        return clean
    return KICK_BLOCK_HINT_MSG + (f" Детали: {clean}" if clean else "")


def vk_auth_message(detail: str = "") -> str:
    clean = _clean_ytdlp_error(detail, 200) if detail else ""
    if clean.startswith(VK_AUTH_HINT_MSG):
        return clean
    return VK_AUTH_HINT_MSG + (f" Детали: {clean}" if clean else "")


def ytdlp_impersonate_target() -> str | None:
    """Возвращает поддерживаемый yt-dlp браузер для --impersonate или None.

    Без установленного curl_cffi (и без поддержки в текущей сборке yt-dlp)
    опция не передаётся, чтобы не ломать загрузку ошибкой неизвестного профиля.
    """
    try:
        module = importlib.import_module("yt_dlp.networking._curlcffi")
    except Exception:
        return None
    for obj in vars(module).values():
        if not isinstance(obj, type):
            continue
        targets_map = getattr(obj, "_SUPPORTED_IMPERSONATE_TARGET_MAP", None)
        if not isinstance(targets_map, dict) or not targets_map:
            continue
        preferred = {"chrome": 0, "firefox": 1, "safari": 2, "edge": 3}
        candidates: list[tuple[int, str]] = []
        for target in targets_map:
            client = str(getattr(target, "client", "") or str(target).split("-")[0]).lower()
            if client in preferred:
                candidates.append((preferred[client], client))
        if candidates:
            candidates.sort()
            return candidates[0][1]
        return str(next(iter(targets_map))).split("-")[0] or None
    return None


def vk_format_for_quality(max_quality: str | None = None) -> str:
    """Формат VK Video: каждый видео-вариант обязан явно требовать vcodec!=none."""
    q = normalize_max_quality(max_quality if max_quality is not None else os.environ.get("YTDLP_MAX_QUALITY"))
    limit = {"720p": "[height<=720]", "1080p": "[height<=1080]"}.get(q, "")
    limited = (
        f"bestvideo[vcodec!=none]{limit}+bestaudio/best[vcodec!=none]{limit}/"
        if limit else ""
    )
    return limited + (
        "bestvideo[vcodec!=none]+bestaudio/best[vcodec!=none]/"
        "bestvideo[height<=1080][vcodec!=none]+bestaudio/best[height<=1080][vcodec!=none]"
    )


def format_for_source(url: str, max_quality: str | None = None, *, force_video_selector: bool = False) -> str:
    if force_video_selector:
        return VIDEO_ONLY_FORMAT
    if is_vk_url(url):
        return vk_format_for_quality(max_quality)
    return format_for_quality(max_quality)


def _strip_proxy_env_vars(env: dict[str, str]) -> dict[str, str]:
    for key in list(env):
        if key.lower() in _PROXY_ENV_KEYS_LOWER:
            env.pop(key, None)
    return env


@contextmanager
def no_proxy_env():
    """Локальный контекст «без прокси» без мутации глобального os.environ.

    Очищенное окружение передаётся дочерним процессам через
    _cli_subprocess_env(); _system_proxy() внутри контекста возвращает None.
    """
    depth = int(getattr(_direct_env_state, "strip_proxy_depth", 0))
    _direct_env_state.strip_proxy_depth = depth + 1
    try:
        yield _strip_proxy_env_vars(os.environ.copy())
    finally:
        _direct_env_state.strip_proxy_depth = depth


def _run_twitch_direct(url: str, options: dict, log, call):
    """Один повтор без прокси, только для Twitch при региональной блокировке."""
    try:
        return call()
    except DownloadCancelled:
        raise
    except Exception as exc:
        if not (is_twitch_url(url) and is_twitch_region_blocked(str(exc))):
            raise
        log(TWITCH_PROXY_FALLBACK_MSG)
        options.pop("proxy", None)
        options.pop("external_downloader_args", None)
        with no_proxy_env():
            try:
                return call()
            except DownloadCancelled:
                raise
            except Exception as exc2:
                if is_twitch_region_blocked(str(exc2)):
                    raise RuntimeError(TWITCH_REGION_HINT_MSG) from exc2
                raise



def _is_hls_init_fragment_error(exc: BaseException | str) -> bool:
    low = str(exc or "").lower()
    return (
        "initialization fragment found after media fragments" in low
        or ("m3u8" in low and "fragment" in low)
        or "hls" in low and ("ext-x-map" in low or "unable to open segment" in low)
    )


def _ffmpeg_http_proxy(proxy: str | None) -> str | None:
    """FFmpeg -http_proxy принимает только http:// или https:// (socks5/socks5h не поддерживаются)."""
    clean = (proxy or "").strip()
    if clean.lower().startswith(("http://", "https://")):
        return clean
    return None


def _apply_hls_ffmpeg_downloader(opts: dict, ffmpeg_location: Path | str | None = None) -> dict:
    updated = dict(opts)
    ext_dl = dict(updated.get("external_downloader") or {}) if isinstance(updated.get("external_downloader"), dict) else {}
    ext_dl["m3u8"] = "ffmpeg"
    updated["external_downloader"] = ext_dl
    if ffmpeg_location and not updated.get("ffmpeg_location"):
        updated["ffmpeg_location"] = str(ffmpeg_location)
    elif not updated.get("ffmpeg_location"):
        ff = runtime.find_ffmpeg()
        if ff:
            updated["ffmpeg_location"] = str(Path(ff).parent)
    return updated


def _cli_subprocess_env(extra_dir: Path | None = None) -> dict[str, str]:
    """Гарантирует наличие USER_DATA_DIR/bin, bundle_dir/bin и APP_DIR/bin (deno, ffmpeg) в начале PATH."""
    env = runtime.clean_subprocess_env(keep_proxy_env=True)
    if getattr(_direct_env_state, "strip_proxy_depth", 0) > 0:
        _strip_proxy_env_vars(env)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    prep: list[str] = []
    for d in (
        extra_dir,
        runtime.user_data_dir() / "bin",
        runtime.bundle_dir() / "bin",
        runtime.app_dir() / "bin",
        runtime.app_dir() / "tools",
    ):
        if d is not None:
            ds = str(d)
            if ds and ds not in prep:
                prep.append(ds)
    cur = env.get("PATH", "")
    existing_parts = cur.split(os.pathsep) if cur else []
    merged = prep + [p for p in existing_parts if p and p not in prep]
    env["PATH"] = os.pathsep.join(merged)
    return env


def _section_range_cli(section_range: tuple[float, float | None]) -> str:
    sec_start, sec_end = section_range
    start_txt = f"{float(sec_start):.3f}"
    end_txt = "inf" if sec_end is None else f"{float(sec_end):.3f}"
    return f"*{start_txt}-{end_txt}"


def _section_range_py(section_range: tuple[float, float | None]) -> tuple[float, float]:
    sec_start, sec_end = section_range
    return (
        float(sec_start),
        float("inf") if sec_end is None else float(sec_end),
    )


def _build_cli_args(opts: dict, *, clients: dict | None = None, is_probe: bool = False) -> list[str]:
    args: list[str] = [
        "--no-playlist",
        "--no-warnings",
        "--retries", str(opts.get("retries", 3)),
        "--fragment-retries", str(opts.get("fragment_retries", 5)),
        "--socket-timeout", str(opts.get("socket_timeout", 30)),
    ]
    if opts.get("force_ipv4", True):
        args.append("--force-ipv4")
    if not is_probe:
        args.append("--continue")
        chunk_bytes = opts.get("http_chunk_size")
        if chunk_bytes:
            chunk_str = "10M" if int(chunk_bytes) == 10 * 1024 * 1024 else str(int(chunk_bytes))
            args += ["--http-chunk-size", chunk_str]
    if not is_probe and opts.get("sleep_interval_requests"):
        args += ["--sleep-requests", str(opts["sleep_interval_requests"])]
    if opts.get("proxy"):
        args += ["--proxy", str(opts["proxy"])]
    if opts.get("impersonate"):
        args += ["--impersonate", str(opts["impersonate"])]
    deno_bin = runtime.find_deno()
    if deno_bin:
        args += ["--js-runtimes", f"deno:{deno_bin}"]
    elif opts.get("js_runtimes"):
        for rt in opts["js_runtimes"]:
            args += ["--js-runtimes", str(rt)]
    if opts.get("cookiefile"):
        args += ["--cookies", str(opts["cookiefile"])]
    elif opts.get("cookiesfrombrowser"):
        args += ["--cookies-from-browser", str(opts["cookiesfrombrowser"][0])]
    if opts.get("ffmpeg_location"):
        args += ["--ffmpeg-location", str(opts["ffmpeg_location"])]
    ext_dl = opts.get("external_downloader")
    if isinstance(ext_dl, dict):
        for proto, dl_name in ext_dl.items():
            args += ["--downloader", f"{proto}:{dl_name}"]
    elif isinstance(ext_dl, str) and ext_dl:
        args += ["--downloader", ext_dl]
    if isinstance(opts.get("paths"), dict):
        for k, v in opts["paths"].items():
            args += ["--paths", f"{k}:{v}"]
    if opts.get("merge_output_format"):
        args += ["--merge-output-format", str(opts["merge_output_format"])]
    if opts.get("format"):
        args += ["-f", str(opts["format"])]
    if opts.get("outtmpl"):
        args += ["-o", str(opts["outtmpl"])]
    if opts.get("concurrent_fragment_downloads"):
        args += ["--concurrent-fragments", str(opts["concurrent_fragment_downloads"])]
    effective_clients = (opts.get("extractor_args") or {}).get("youtube") or clients
    if effective_clients and effective_clients.get("player_client"):
        args += ["--extractor-args", f"youtube:player_client={','.join(effective_clients['player_client'])}"]
    if not is_probe:
        try:
            rules = runtime_rules.load_runtime_rules(force_refresh=False)
            extra_args = runtime_rules.sanitize_extra_args((rules.get("ytdlp") or {}).get("extra_args"))
            if extra_args:
                args.extend(extra_args)
        except Exception:
            pass
    return args


def _run_ytdlp_cli(
    ytdlp_exe: str,
    args: list[str],
    cancel_event=None,
    progress: Callable[[float], None] | None = None,
    status_cb: Callable[[str, float | None], None] | None = None,
    label: str = "Загрузка:",
    register_process: Callable[[subprocess.Popen], None] | None = None,
    unregister_process: Callable[[subprocess.Popen], None] | None = None,
) -> str:
    if cancel_event is not None and cancel_event.is_set():
        raise DownloadCancelled("Скачивание отменено пользователем")
    proc = subprocess.Popen(
        [ytdlp_exe, *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=False,
        env=_cli_subprocess_env(),
        **runtime.subprocess_hidden_kwargs(),
    )
    if register_process is not None:
        try:
            register_process(proc)
        except Exception:
            pass

    stop_watch = threading.Event()
    if cancel_event is not None:
        def _cancel_watcher() -> None:
            while not stop_watch.is_set() and proc.poll() is None:
                if cancel_event.is_set():
                    runtime.kill_process_tree(proc)
                    return
                if cancel_event.wait(0.2):
                    runtime.kill_process_tree(proc)
                    return

        threading.Thread(target=_cancel_watcher, daemon=True, name="ytdlp-cancel-watch").start()

    line_q: queue.Queue[bytes | None] = queue.Queue()

    def _read_stdout() -> None:
        try:
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                line_q.put(raw_line)
        except (OSError, ValueError):
            pass
        finally:
            line_q.put(None)

    reader = threading.Thread(target=_read_stdout, daemon=True, name="ytdlp-stdout-reader")
    reader.start()

    lines: list[str] = []
    last_emit = 0.0
    last_progress_t = time.monotonic()
    in_postprocess = False
    slow_tracker = _LowSpeedTracker()
    slow_since: float | None = None
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                runtime.kill_process_tree(proc)
                raise DownloadCancelled("Скачивание отменено пользователем")
            try:
                raw_line = line_q.get(timeout=0.4)
            except queue.Empty:
                now = time.monotonic()
                if slow_since is not None and (now - slow_since) > STALL_SECONDS:
                    runtime.kill_process_tree(proc)
                    raise StalledDownload(f"скорость ниже 45 КБ/с больше {STALL_SECONDS:.0f} с")
                # Слияние длинного VOD может долго не печатать прогресс.
                timeout = max(STALL_SECONDS, 1800.0 if in_postprocess else 60.0)
                if (now - last_progress_t) > timeout:
                    runtime.kill_process_tree(proc)
                    raise StalledDownload("передача данных yt-dlp зависла (нет прогресса)")
                continue

            if raw_line is None:
                break

            last_progress_t = time.monotonic()
            line = decode_subprocess_bytes(raw_line).strip()
            if not line:
                continue
            lines.append(line)
            low_line = line.lower()
            if low_line.startswith(("[merger]", "[fixup", "[extractaudio]", "[ffmpeg]")):
                in_postprocess = True
                slow_since = None
            m = _CLI_PROGRESS_RE.search(line)
            if m:
                bps = _parse_speed_bps(m.group("speed"), m.group("sunit"))
                now = time.monotonic()
                is_slow = slow_tracker.update(bps, now)
                status_text, pct, _ = _format_cli_progress(m, label=label, slow_warn=is_slow)
                if pct >= 0.99:
                    in_postprocess = True
                    slow_since = None
                elif 0 < bps < STALL_SPEED:
                    if slow_since is None:
                        slow_since = now
                    elif (now - slow_since) > STALL_SECONDS:
                        runtime.kill_process_tree(proc)
                        raise StalledDownload(f"скорость ниже 45 КБ/с больше {STALL_SECONDS:.0f} с")
                elif bps >= STALL_SPEED:
                    slow_since = None
                if progress:
                    progress(pct)
                if status_cb and (now - last_emit >= 0.35 or pct >= 1.0 or is_slow):
                    last_emit = now
                    status_cb(status_text, pct)
        rc = proc.wait()
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelled("Скачивание отменено пользователем")
    except BaseException:
        # Включая ошибки внешних progress/status_cb: процесс не должен пережить задачу.
        runtime.kill_process_tree(proc)
        raise
    finally:
        stop_watch.set()
        if proc.stdout is not None and hasattr(proc.stdout, "close"):
            try:
                proc.stdout.close()
            except OSError:
                pass
        reader.join(timeout=2.0)
        if unregister_process is not None:
            try:
                unregister_process(proc)
            except Exception:
                pass
    clean_out = _clean_ytdlp_error("\n".join(lines))
    if rc != 0:
        raise RuntimeError(clean_out or f"yt-dlp завершился с кодом {rc}")
    return "\n".join(lines)


_cached_ytdlp_version: str | None = None


def get_ytdlp_version(force_refresh: bool = False) -> str:
    global _cached_ytdlp_version
    if _cached_ytdlp_version and not force_refresh:
        return _cached_ytdlp_version
    if runtime.is_frozen():
        from core import paths

        exe = paths.find_ytdlp()
        if exe:
            from utils.system_check import run_hidden
            try:
                proc = run_hidden(
                    [exe, "--version"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
                )
                ver_str = (proc.stdout or "").strip()
                if ver_str:
                    _cached_ytdlp_version = ver_str
                    return _cached_ytdlp_version
            except Exception:
                pass
    try:
        import yt_dlp
        _cached_ytdlp_version = str(yt_dlp.version.__version__)
        return _cached_ytdlp_version
    except Exception:
        return ""


def _download_ytdlp_exe_to_user_bin() -> str:
    """Скачивает свежий yt-dlp.exe в USER_DATA_DIR/bin/yt-dlp.exe с проверкой --version."""
    import httpx

    from utils.system_check import run_hidden

    runtime.ensure_user_data_ready()
    bin_dir = runtime.user_data_dir() / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    dst = bin_dir / ("yt-dlp.exe" if sys.platform.startswith("win") else "yt-dlp")
    tmp = bin_dir / ("yt-dlp.new.exe" if sys.platform.startswith("win") else "yt-dlp.new")

    proxy = network.resolve_active_proxy(probe_local=True)
    client_kw: dict = {"follow_redirects": True, "timeout": 180.0}
    if proxy:
        client_kw["proxy"] = proxy
    try:
        with httpx.Client(**client_kw) as client:
            with client.stream("GET", YTDLP_EXE_RELEASE_URL, headers={"User-Agent": "boCut-Studio"}) as resp:
                resp.raise_for_status()
                with tmp.open("wb") as fh:
                    for chunk in resp.iter_bytes(chunk_size=1024 * 256):
                        if chunk:
                            fh.write(chunk)
        if not tmp.is_file() or tmp.stat().st_size <= 5_000_000:
            raise RuntimeError("Скачанный файл yt-dlp.exe повреждён или слишком мал (< 5 МБ)")
        ver_proc = run_hidden(
            [str(tmp), "--version"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
        )
        ver = (ver_proc.stdout or "").strip()
        if ver_proc.returncode != 0 or not ver:
            raise RuntimeError(
                f"Проверка yt-dlp.exe --version не пройдена: {(ver_proc.stderr or ver_proc.stdout or '')[:200]}"
            )
        tmp.replace(dst)
        return ver
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def update_ytdlp_binary() -> str:
    """Обновляет yt-dlp.exe напрямую по HTTP в USER_DATA_DIR/bin/yt-dlp.exe (без pip)."""
    global _cached_ytdlp_version

    ver = _download_ytdlp_exe_to_user_bin()
    _cached_ytdlp_version = ver
    return ver


def _is_youtube_url(url: str) -> bool:
    low = (url or "").lower()
    return "youtube.com" in low or "youtu.be" in low


# Жёсткий видео-селектор: yt-dlp никогда не должен скачивать Audio_Only под видом видео.
VIDEO_ONLY_FORMAT = (
    "bestvideo[vcodec!=none]+bestaudio/best[vcodec!=none]/"
    "bestvideo[vcodec!=none][height<=1080]+bestaudio/best[vcodec!=none][height<=1080]"
)

# Профили обхода YouTube anti-bot после cookies/браузера (шаг 1).
YOUTUBE_ANTIBOT_PROFILES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("android_vr", ("android_vr",)),
    ("tv_embedded/tv", ("tv_embedded", "tv")),
    ("mweb/ios", ("mweb", "ios")),
)
_YOUTUBE_CLIENT_CACHE_TTL = 900.0
_youtube_client_cache: dict[str, tuple[tuple[str, ...], float]] = {}
_youtube_client_cache_lock = threading.Lock()


def _youtube_url_cache_key(url: str) -> str:
    try:
        parsed = urllib.parse.urlsplit(url or "")
        host = (parsed.hostname or "").lower()
        if host in ("youtu.be", "www.youtu.be"):
            vid = parsed.path.strip("/").split("/")[0]
            if vid:
                return f"yt:{vid}"
        if "youtube.com" in host:
            qs = urllib.parse.parse_qs(parsed.query)
            if qs.get("v"):
                return f"yt:{qs['v'][0]}"
            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) >= 2 and parts[0] in ("shorts", "live", "embed"):
                return f"yt:{parts[1]}"
        return f"{host}{parsed.path}"
    except Exception:
        return (url or "")[:200]


def _remember_youtube_clients(url: str, clients) -> None:
    clean = tuple(str(c).strip().lower() for c in (clients or ()) if str(c).strip())
    if not clean:
        return
    key = _youtube_url_cache_key(url)
    now = time.monotonic()
    with _youtube_client_cache_lock:
        for old_key in [k for k, (_, exp) in _youtube_client_cache.items() if exp <= now]:
            _youtube_client_cache.pop(old_key, None)
        _youtube_client_cache[key] = (clean, now + _YOUTUBE_CLIENT_CACHE_TTL)
        if len(_youtube_client_cache) > 64:
            oldest = min(_youtube_client_cache, key=lambda k: _youtube_client_cache[k][1])
            _youtube_client_cache.pop(oldest, None)


def _cached_youtube_clients(url: str) -> list[str] | None:
    key = _youtube_url_cache_key(url)
    now = time.monotonic()
    with _youtube_client_cache_lock:
        item = _youtube_client_cache.get(key)
        if not item:
            return None
        clients, expires = item
        if expires <= now:
            _youtube_client_cache.pop(key, None)
            return None
        return list(clients)


def _clear_youtube_client_cache(url: str | None = None) -> None:
    """Сбрасывает кэш рабочего player_client (для тестов/смены сети)."""
    with _youtube_client_cache_lock:
        if url is None:
            _youtube_client_cache.clear()
        else:
            _youtube_client_cache.pop(_youtube_url_cache_key(url), None)


def _extract_youtube_clients(opts: dict) -> list[str]:
    yt = (opts.get("extractor_args") or {}).get("youtube") or {}
    raw = yt.get("player_client")
    if isinstance(raw, str):
        return [p.strip() for p in raw.split(",") if p.strip()]
    if isinstance(raw, (list, tuple)):
        return [str(p).strip() for p in raw if str(p).strip()]
    return []


def _profile_options(
    seed: dict,
    clients: list[str] | tuple[str, ...],
    *,
    cookies_file: Path | str | None = None,
    keep_cookie_source: bool = False,
) -> dict:
    opts = dict(seed)
    if not keep_cookie_source:
        opts.pop("cookiefile", None)
        opts.pop("cookiesfrombrowser", None)
    if cookies_file is not None:
        opts["cookiefile"] = str(cookies_file)
    ex_args = dict(opts.get("extractor_args") or {})
    ex_args["youtube"] = {"player_client": list(clients)}
    opts["extractor_args"] = ex_args
    return opts


def _find_local_cookies_txt() -> Path | None:
    """Ищет cookies.txt в DATA_DIR (новый загруженный или legacy youtube_cookies.txt)."""
    candidates: list[Path] = []
    try:
        candidates.append(runtime.cookies_txt_path())
    except Exception:
        pass
    try:
        candidates.append(runtime.youtube_cookies_path())
    except Exception:
        pass
    for path in candidates:
        try:
            if path.is_file() and path.stat().st_size > 0 and (
                youtube_auth.has_youtube_auth_cookies(path)
                or youtube_auth.count_netscape_cookies(path) > 0
            ):
                return path
        except OSError:
            continue
    return None


def _persist_working_browser(browser: str) -> None:
    try:
        from utils import env_file
        env_file.update_env_file({"YTDLP_COOKIES_BROWSER": browser}, sync_environ=True)
    except Exception:
        os.environ["YTDLP_COOKIES_BROWSER"] = browser


def _run_with_youtube_bypass(
    url: str,
    base_opts: dict,
    runner,
    log: Callable[[str], None],
    *,
    cancel_event=None,
):
    """Запускает runner(opts); обрабатывает DPAPI/ошибки куки браузера и лестницу обхода YouTube."""
    is_youtube = _is_youtube_url(url)
    seed_opts = dict(base_opts)
    original_seed_opts = dict(seed_opts)
    used_cached_client = False
    if is_youtube and not _extract_youtube_clients(seed_opts):
        cached = _cached_youtube_clients(url)
        if cached:
            ex_args = dict(seed_opts.get("extractor_args") or {})
            ex_args["youtube"] = {"player_client": list(cached)}
            seed_opts["extractor_args"] = ex_args
            used_cached_client = True
            log(f"YouTube: использую рабочий клиент {','.join(cached)} из кэша сессии…")

    def _log_failure(label: str, exc: Exception) -> None:
        detail = _clean_ytdlp_error(str(exc), 140) or str(exc) or exc.__class__.__name__
        log(f"{label} не прошёл: {detail[:160]}")

    def _run_youtube_levels(opts_seed: dict, err_cause: Exception, *, browser_failed: bool = False):
        def _attempt_profile(label: str, opts_try: dict, clients: list[str]):
            log(f"YouTube запросил проверку — пробую {label}…")
            try:
                res = runner(opts_try)
            except DownloadCancelled:
                raise
            except Exception as exc:
                _log_failure(label, exc)
                return False, None
            _remember_youtube_clients(url, clients)
            log(f"YouTube: профиль {label} сработал (клиент {','.join(clients)}).")
            return True, res

        cookies_used_step1 = False
        has_cookie_source = bool(
            opts_seed.get("cookiefile")
            or (opts_seed.get("cookiesfrombrowser") and not browser_failed)
        )
        if has_cookie_source:
            cookies_used_step1 = True
            opts_cookies = _profile_options(
                opts_seed, ["tv", "web"], keep_cookie_source=True
            )
            ok, res = _attempt_profile(
                "профиль 1 (cookies + tv,web)", opts_cookies, ["tv", "web"]
            )
            if ok:
                return res

        for label, clients in YOUTUBE_ANTIBOT_PROFILES:
            opts_profile = _profile_options(opts_seed, clients)
            ok, res = _attempt_profile(
                f"клиент {label} (без cookies)", opts_profile, list(clients)
            )
            if ok:
                return res

        if not cookies_used_step1:
            found_cookies = _find_local_cookies_txt()
            if found_cookies is not None:
                opts_step5 = _profile_options(
                    opts_seed, ["tv", "web"], cookies_file=found_cookies
                )
                ok, res = _attempt_profile(
                    f"профиль 5 (cookies.txt {found_cookies.name} + tv,web)",
                    opts_step5,
                    ["tv", "web"],
                )
                if ok:
                    return res

        # Уровень браузеров: только безопасные не-DPAPI браузеры (обычно Firefox).
        # Chrome/Edge/Brave/Opera/Yandex на Windows не подставляем автоматически из-за DPAPI.
        tried_browser = (opts_seed.get("cookiesfrombrowser") or ("",))[0]
        for browser in detect_installed_browsers():
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelled("Скачивание отменено пользователем")
            if browser == tried_browser:
                continue
            if sys.platform.startswith("win") and browser.lower() in _CHROMIUM_DPAPI_BROWSERS:
                continue
            lvl2 = {k: v for k, v in opts_seed.items() if k not in ("cookiefile", "extractor_args")}
            lvl2["cookiesfrombrowser"] = (browser,)
            lvl2["socket_timeout"] = 15
            log(f"Пробую куки из установленного браузера {browser} (уровень 2)…")
            try:
                res = runner(lvl2)
                _persist_working_browser(browser)
                log(f"Браузер {browser} сработал — сохранён в настройки.")
                return res
            except DownloadCancelled:
                raise
            except Exception as e2:
                _log_failure(f"Браузер {browser}", e2)

        raise YouTubeAuthRequiredError(YOUTUBE_AUTH_HINT_MSG) from err_cause

    def _finish_after_cookie_error(cookie_err: Exception, opts_now: dict):
        log(
            "Не удалось прочитать куки из браузера (защита Chrome/Edge DPAPI, App-Bound или "
            "заблокированная база) — пробую скачать без куки браузера…"
        )
        if used_cached_client and is_youtube:
            _clear_youtube_client_cache(url)
            opts_now.pop("extractor_args", None)
        no_browser_opts = {k: v for k, v in opts_now.items() if k != "cookiesfrombrowser"}
        try:
            res = runner(no_browser_opts)
            existing = _extract_youtube_clients(no_browser_opts)
            if is_youtube and existing:
                _remember_youtube_clients(url, existing)
            return res
        except DownloadCancelled:
            raise
        except Exception as no_err:
            if not is_youtube:
                if isinstance(no_err, BrowserCookieError):
                    raise RuntimeError(_clean_ytdlp_error(str(cookie_err))) from cookie_err
                if is_vk_url(url) and is_vk_auth_error(str(no_err)):
                    raise RuntimeError(vk_auth_message(str(no_err))) from no_err
                if is_kick_url(url) and is_kick_block_error(str(no_err)):
                    raise RuntimeError(kick_block_message(str(no_err))) from no_err
                raise
            if isinstance(no_err, BrowserCookieError):
                raise RuntimeError(_clean_ytdlp_error(str(cookie_err))) from cookie_err
            return _run_youtube_levels(no_browser_opts, no_err, browser_failed=True)

    try:
        res = runner(seed_opts)
        if is_youtube:
            existing = _extract_youtube_clients(seed_opts)
            if existing:
                _remember_youtube_clients(url, existing)
        return res
    except DownloadCancelled:
        raise
    except BrowserCookieError as cookie_err:
        if used_cached_client:
            _clear_youtube_client_cache(url)
            return _run_with_youtube_bypass(
                url, original_seed_opts, runner, log, cancel_event=cancel_event
            )
        return _finish_after_cookie_error(cookie_err, seed_opts)
    except Exception as first_err:
        if used_cached_client:
            _clear_youtube_client_cache(url)
            return _run_with_youtube_bypass(
                url, original_seed_opts, runner, log, cancel_event=cancel_event
            )
        if not is_youtube:
            message = str(first_err)
            if is_vk_url(url) and is_vk_auth_error(message):
                raise RuntimeError(vk_auth_message(message)) from first_err
            if is_kick_url(url) and is_kick_block_error(message):
                target = ytdlp_impersonate_target()
                if target:
                    log(f"Kick: Cloudflare/403 — пробую обход с --impersonate {target}…")
                    retry_opts = dict(seed_opts)
                    retry_opts["impersonate"] = target
                    try:
                        return runner(retry_opts)
                    except DownloadCancelled:
                        raise
                    except Exception as exc2:
                        raise RuntimeError(kick_block_message(str(exc2))) from exc2
                raise RuntimeError(kick_block_message(message)) from first_err
            raise
        if _is_browser_cookie_error(str(first_err), seed_opts):
            return _finish_after_cookie_error(first_err, seed_opts)
        if not (isinstance(first_err, YouTubeBotCheckError) or _is_bot_check_error(str(first_err))):
            raise
        return _run_youtube_levels(seed_opts, first_err)


def download_video(
    url: str,
    temp_dir: Path,
    ffmpeg_location: Path,
    progress: Callable[[float], None] | None = None,
    log: Callable[[str], None] | None = None,
    cancel_event=None,
    status_cb: Callable[[str, float | None], None] | None = None,
    register_process: Callable[[subprocess.Popen], None] | None = None,
    unregister_process: Callable[[subprocess.Popen], None] | None = None,
    max_quality: str | None = None,
    use_cache: bool = True,
    section_range: tuple[float, float] | None = None,
    force_video_selector: bool = False,
) -> Path:
    temp_dir.mkdir(parents=True, exist_ok=True)
    log = log or (lambda _msg: None)
    url = normalize_platform_url(url)
    _ensure_ffmpeg_path(ffmpeg_location)
    if force_video_selector:
        use_cache = False
    if section_range is not None:
        use_cache = False

    probe_bin = ffmpeg_location / ("ffprobe.exe" if os.name == "nt" else "ffprobe")
    probe_str = str(probe_bin) if probe_bin.is_file() else runtime.find_ffprobe()
    cache_key = source_cache.canonical_source_key(url)
    if use_cache:
        hit = source_cache.lookup_cached_video(url, max_quality=max_quality, ffprobe=probe_str)
        if hit is not None:
            log("Взято из кэша (скачивание пропущено)")
            if progress:
                progress(1.0)
            return hit.video_path

    options = build_ytdlp_opts({
        "format": format_for_source(url, max_quality, force_video_selector=force_video_selector),
        "outtmpl": str(
            temp_dir / (
                "%(id)s.video_retry.%(ext)s" if force_video_selector else "%(id)s.%(ext)s"
            )
        ),
        # Куски HLS/.part и внутренний temp yt-dlp - строго на диск хранения.
        "paths": {"home": str(temp_dir), "temp": str(temp_dir)},
        "merge_output_format": "mp4",
        "ffmpeg_location": str(ffmpeg_location),
        "concurrent_fragment_downloads": 8,
    })
    if _is_twitch_vod_url(url) and _should_use_twitch_ffmpeg():
        options = _apply_hls_ffmpeg_downloader(options, ffmpeg_location)
    if options.get("proxy"):
        log("Используется прокси")
    log(f"Скачивание: {_log_url(url)}")

    def _do_download() -> Path:
        min_h = _min_expected_height(max_quality) if _is_youtube_url(url) else 0
        lowq_state: dict = {"path": None, "orig_name": "", "height": 0}

        def _cleanup_temp_tails(cand: Path | None = None) -> None:
            """Удаляет бракованный файл и .part/.ytdl/фрагменты, чтобы --continue их не подхватил."""
            if cand is not None:
                stem = cand.stem
                try:
                    cand.unlink(missing_ok=True)
                except OSError:
                    pass
                for tail in temp_dir.glob(f"{stem}.*"):
                    if tail.is_file() and not tail.name.startswith(".lowq_fallback_"):
                        try:
                            tail.unlink(missing_ok=True)
                        except OSError:
                            pass
            for pat in ("*.part", "*.ytdl"):
                for leftover in temp_dir.glob(pat):
                    if leftover.is_file():
                        try:
                            leftover.unlink(missing_ok=True)
                        except OSError:
                            pass

        def _discard_lowq_fallback() -> None:
            fb = lowq_state.get("path")
            if isinstance(fb, Path):
                try:
                    fb.unlink(missing_ok=True)
                except OSError:
                    pass
                lowq_state["path"] = None

        def _restore_lowq_fallback() -> Path | None:
            fb = lowq_state.get("path")
            if not isinstance(fb, Path) or not fb.is_file():
                return None
            dest = temp_dir / (lowq_state.get("orig_name") or "fallback.mp4")
            try:
                if dest.exists():
                    dest.unlink(missing_ok=True)
                shutil.move(str(fb), str(dest))
                lowq_state["path"] = None
                return dest
            except OSError:
                return fb

        def _handle_quality(cand: Path) -> Path:
            """Проверяет качество; при <480p прячет резерв на случай 360p-only и чистит temp_dir."""
            if min_h <= 0:
                _discard_lowq_fallback()
                return cand
            height = _video_height(cand, ffprobe=probe_str)
            if height <= 0:
                _discard_lowq_fallback()
                return cand
            if height < 480:
                log(
                    f"⚠️ YouTube отдал {height}p вместо {min_h}p — пробую следующий вариант загрузки…"
                )
                prev_fb = lowq_state.get("path")
                if prev_fb is None or not Path(prev_fb).is_file() or height > int(lowq_state.get("height") or 0):
                    _discard_lowq_fallback()
                    fb_path = temp_dir / f".lowq_fallback_{os.getpid()}{cand.suffix or '.mp4'}"
                    try:
                        shutil.move(str(cand), str(fb_path))
                        lowq_state["path"] = fb_path
                        lowq_state["orig_name"] = cand.name
                        lowq_state["height"] = height
                    except OSError:
                        pass
                _cleanup_temp_tails(cand)
                raise _LowQualityError(f"низкое качество ({height}p): {cand.name}")
            log(f"Качество источника: {height}p")
            _discard_lowq_fallback()
            return cand

        ytdlp_exe = _find_ytdlp_exe_or_none() if runtime.is_frozen() else None
        if runtime.is_frozen() and not ytdlp_exe:
            log("yt-dlp.exe не найден — использую встроенный Python-модуль yt_dlp")
        if ytdlp_exe:

            def _frozen_attempt(opts_run: dict) -> Path:
                last_error: Exception | None = None
                had_other_error = False
                attempts = (None,) if (not _is_youtube_url(url) or (opts_run.get("extractor_args") or {}).get("youtube")) else _youtube_video_attempts(str(opts_run.get("format") or ""))
                try:
                    for round_no in range(2):
                        for attempt in attempts:
                            if cancel_event is not None and cancel_event.is_set():
                                raise DownloadCancelled("Скачивание отменено пользователем")
                            clients = _attempt_clients(attempt) if attempt else None
                            cur_opts = _apply_attempt(dict(opts_run), attempt) if attempt else dict(opts_run)
                            while True:
                                cli_args = _build_cli_args(cur_opts, clients=clients) + [
                                    "--newline", "--progress", "--print", "after_move:filepath", url,
                                ]
                                if section_range is not None:
                                    cli_args = _build_cli_args(cur_opts, clients=clients) + [
                                        "--download-sections", _section_range_cli(section_range),
                                        "--force-keyframes-at-cuts",
                                        "--newline", "--progress", "--print", "after_move:filepath", url,
                                    ]
                                try:
                                    out = _run_ytdlp_cli(
                                        ytdlp_exe, cli_args, cancel_event=cancel_event,
                                        progress=progress, status_cb=status_cb, label="Скачивание:",
                                        register_process=register_process,
                                        unregister_process=unregister_process,
                                    )
                                    for line in reversed(out.splitlines()):
                                        cand = Path(line.strip())
                                        if cand.is_file():
                                            return _handle_quality(cand)
                                    files = [
                                        p for p in temp_dir.glob("*")
                                        if p.is_file()
                                        and p.suffix not in (".part", ".ytdl")
                                        and not p.name.startswith(".lowq_fallback_")
                                    ]
                                    if files:
                                        best = max(files, key=lambda p: p.stat().st_mtime)
                                        return _handle_quality(best)
                                    raise RuntimeError("yt-dlp.exe завершился, но файл видео не найден")
                                except DownloadCancelled:
                                    raise
                                except StalledDownload as exc:
                                    had_other_error = True
                                    last_error = exc
                                    log(f"Загрузка видео зависла: {exc}. Переподключаюсь…")
                                    if cancel_event is not None:
                                        if cancel_event.wait(2.0):
                                            raise DownloadCancelled("Скачивание отменено пользователем")
                                    else:
                                        time.sleep(2.0)
                                    break
                                except _LowQualityError as exc:
                                    last_error = exc
                                    break
                                except Exception as exc:
                                    retry_opts = _maybe_retry_recoverable(
                                        exc, cur_opts, log, clients=clients,
                                        preserve_vcodec=is_vk_url(url), url=url
                                    )
                                    if retry_opts is not None:
                                        cur_opts = retry_opts
                                        continue
                                    had_other_error = True
                                    last_error = exc
                                    message = _clean_ytdlp_error(str(exc)) or str(exc)
                                    if _is_youtube_client_failure(message):
                                        label = ",".join(clients["player_client"]) if clients else "default"
                                        log(
                                            f"YouTube отклонил клиента {label} "
                                            f"({message[:140]}) — пробую следующий вариант…"
                                        )
                                        break
                                    message = _reraise_if_fatal_ytdlp_error(exc, cur_opts)
                                    label = ",".join(clients["player_client"]) if clients else "default"
                                    log(f"Сетевой сбой (клиент {label}): {message[:140]}")
                                    if round_no == 0:
                                        log("Пробую другой клиент YouTube…")
                                    if cancel_event is not None:
                                        if cancel_event.wait(2.0):
                                            raise DownloadCancelled("Скачивание отменено пользователем")
                                    else:
                                        time.sleep(2.0)
                                    break
                        # Все клиенты вернули только <480p без сетевых сбоев -> ролик реально 360p,
                        # не перекачиваем его во 2-м раунде и не пугаем ошибкой сети.
                        if not had_other_error and lowq_state.get("path") is not None:
                            restored = _restore_lowq_fallback()
                            if restored is not None:
                                log(
                                    f"⚠️ Видео доступно только в {lowq_state['height']}p — "
                                    "использую лучший доступный вариант"
                                )
                                return restored
                    if lowq_state.get("path") is not None:
                        restored = _restore_lowq_fallback()
                        if restored is not None:
                            log(
                                f"⚠️ Видео доступно только в {lowq_state['height']}p — "
                                "использую лучший доступный вариант"
                            )
                            return restored
                    raise RuntimeError(
                        "YouTube оборвал соединение (SSL/сеть) во всех попытках. Последняя ошибка: "
                        + str(last_error)[:300]
                    )
                finally:
                    _discard_lowq_fallback()

            try:
                return _run_with_youtube_bypass(url, options, _frozen_attempt, log, cancel_event=cancel_event)
            except Exception as exc:
                # Билд yt-dlp.exe может быть старее бага new_player_ytcfg, который в
                # свежем Python-пакете уже исправлен: пробуем альтернативный раннер.
                if not _is_youtube_client_failure(str(exc)) or not _python_ytdlp_available():
                    raise
                log(
                    "yt-dlp.exe не справился "
                    f"({_clean_ytdlp_error(str(exc), 140)}) — пробую встроенный Python yt_dlp…"
                )

        import yt_dlp

        # При работе через Python API yt-dlp проверяет наличие ffmpeg для
        # фрагментов/слияния только по PATH, игнорируя ffmpeg_location
        # (FFmpegFD.available создаёт FFmpegPostProcessor без параметров).
        def _make_video_hook(timings: dict):
            dl_hook = _make_hook(progress, cancel_event, timings, status_cb=status_cb, label="Скачивание:")

            def hook(d: dict) -> None:
                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCancelled("Скачивание отменено пользователем")
                if d.get("status") == "downloading":
                    dl_hook(d)
                elif d.get("status") == "finished":
                    log("Скачивание завершено, объединение потоков…")
                    if status_cb:
                        status_cb("Объединение видео и аудио…", 1.0)

            return hook

        options["progress_hooks"] = [_make_video_hook({"slow_since": None, "last_emit": 0.0})]

        def _py_attempt(opts_run: dict) -> Path:
            last_error: Exception | None = None
            had_other_error = False
            attempts = (None,) if (not _is_youtube_url(url) or (opts_run.get("extractor_args") or {}).get("youtube")) else _youtube_video_attempts(str(opts_run.get("format") or ""))
            try:
                for round_no in range(2):
                    for attempt in attempts:
                        if cancel_event is not None and cancel_event.is_set():
                            raise DownloadCancelled("Скачивание отменено пользователем")
                        timings = {"slow_since": None, "last_emit": 0.0}
                        clients = _attempt_clients(attempt) if attempt else None
                        cur_opts = _apply_attempt(dict(opts_run), attempt) if attempt else dict(opts_run)
                        cur_opts["progress_hooks"] = [_make_video_hook(timings)]
                        if section_range is not None:
                            from yt_dlp.utils import download_range_func

                            cur_opts["download_ranges"] = download_range_func(None, [_section_range_py(section_range)])
                            cur_opts["force_keyframes_at_cuts"] = True
                        while True:
                            try:
                                with yt_dlp.YoutubeDL(cur_opts) as ydl:
                                    info = ydl.extract_info(url, download=True)
                                downloads = info.get("requested_downloads") or []
                                if downloads and downloads[0].get("filepath"):
                                    cand = Path(downloads[0]["filepath"])
                                else:
                                    cand = Path(ydl.prepare_filename(info))
                                return _handle_quality(cand)
                            except DownloadCancelled:
                                raise
                            except StalledDownload as exc:
                                had_other_error = True
                                last_error = exc
                                log(f"Загрузка видео зависла: {exc}. Переподключаюсь…")
                                if cancel_event is not None:
                                    if cancel_event.wait(2.0):
                                        raise DownloadCancelled("Скачивание отменено пользователем")
                                else:
                                    time.sleep(2.0)
                                break
                            except _LowQualityError as exc:
                                last_error = exc
                                break
                            except Exception as exc:
                                retry_opts = _maybe_retry_recoverable(
                                    exc, cur_opts, log, clients=clients,
                                    preserve_vcodec=is_vk_url(url), url=url
                                )
                                if retry_opts is not None:
                                    cur_opts = retry_opts
                                    continue
                                had_other_error = True
                                last_error = exc
                                message = _clean_ytdlp_error(str(exc)) or str(exc)
                                if _is_youtube_client_failure(message):
                                    label = ",".join(clients["player_client"]) if clients else "default"
                                    log(
                                        f"YouTube отклонил клиента {label} "
                                        f"({message[:140]}) — пробую следующий вариант…"
                                    )
                                    break
                                message = _reraise_if_fatal_ytdlp_error(exc, cur_opts)
                                label = ",".join(clients["player_client"]) if clients else "default"
                                log(f"Сетевой сбой (клиент {label}): {message[:140]}")
                                if round_no == 0:
                                    log("Пробую другой клиент YouTube…")
                                if cancel_event is not None:
                                    if cancel_event.wait(2.0):
                                        raise DownloadCancelled("Скачивание отменено пользователем")
                                else:
                                    time.sleep(2.0)
                                break
                    if not had_other_error and lowq_state.get("path") is not None:
                        restored = _restore_lowq_fallback()
                        if restored is not None:
                            log(
                                f"⚠️ Видео доступно только в {lowq_state['height']}p — "
                                "использую лучший доступный вариант"
                            )
                            return restored
                if lowq_state.get("path") is not None:
                    restored = _restore_lowq_fallback()
                    if restored is not None:
                        log(
                            f"⚠️ Видео доступно только в {lowq_state['height']}p — "
                            "использую лучший доступный вариант"
                        )
                        return restored
                raise RuntimeError(
                    "YouTube оборвал соединение (SSL/сеть) во всех попытках. "
                    "Часто это VPN или провайдер: попробуйте ещё раз, другую сеть "
                    "или пустите YouTube мимо VPN. Последняя ошибка: "
                    + str(last_error)[:300]
                )
            finally:
                _discard_lowq_fallback()

        return _run_with_youtube_bypass(url, options, _py_attempt, log, cancel_event=cancel_event)

    if not use_cache:
        return _run_twitch_direct(url, options, log, _do_download)

    with source_cache.get_key_lock(cache_key):
        hit2 = source_cache.lookup_cached_video(url, max_quality=max_quality, ffprobe=probe_str)
        if hit2 is not None:
            log("Взято из кэша (скачивание пропущено)")
            if progress:
                progress(1.0)
            return hit2.video_path
        downloaded = _run_twitch_direct(url, options, log, _do_download)
        if downloaded.is_file() and downloaded.stat().st_size >= 1000:
            cached = source_cache.store_cached_video(
                url,
                downloaded,
                is_full=True,
                max_quality=max_quality,
                ffprobe=probe_str,
                move=True,
            )
            source_cache.cleanup_source_cache(active_keys={cache_key})
            return cached
        return downloaded


# --- Экономный режим стрима: сначала звук, затем только фрагменты клипов ------

def _make_hook(progress, cancel_event, timings: dict, status_cb=None, label: str = "Загрузка:"):
    def hook(d: dict) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelled("Скачивание отменено пользователем")
        if d["status"] != "downloading":
            return
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        got = d.get("downloaded_bytes", 0)
        pct = (got / total) if total else 0.0
        speed = float(d.get("speed") or 0)
        now = time.monotonic()
        if speed and speed < STALL_SPEED and pct < 0.95:
            if timings["slow_since"] is None:
                timings["slow_since"] = now
            elif now - timings["slow_since"] > STALL_SECONDS:
                raise StalledDownload(
                    f"скорость ниже 45 КБ/с больше {STALL_SECONDS:.0f} с")
        else:
            timings["slow_since"] = None
        tracker = timings.setdefault("low_tracker", _LowSpeedTracker())
        is_slow_warn = tracker.update(speed, now)
        if progress and total:
            progress(min(pct, 1.0))
        if status_cb and (now - timings.get("last_emit", 0.0) >= 0.35 or is_slow_warn):
            timings["last_emit"] = now
            msg, frac = _format_dl_status(label, d, slow_warn=is_slow_warn)
            status_cb(msg, frac)
    return hook


def _base_options(ffmpeg_location: Path, outtmpl: str, log) -> dict:
    _ensure_ffmpeg_path(ffmpeg_location)
    home = str(Path(outtmpl).parent)
    options = build_ytdlp_opts({
        "outtmpl": outtmpl,
        "paths": {"home": home, "temp": home},
        "merge_output_format": "mp4",
        "ffmpeg_location": str(ffmpeg_location),
        "concurrent_fragment_downloads": 8,
    })
    if options.get("proxy"):
        log("Используется прокси")
    return options


def _extract_with_retries_impl(url: str, options: dict, log, cancel_event, progress=None,
                          status_cb=None, label: str = "Загрузка:",
                          section_range: tuple[float, float] | None = None,
                          register_process: Callable[[subprocess.Popen], None] | None = None,
                          unregister_process: Callable[[subprocess.Popen], None] | None = None):
    """Перебор клиентов + переподключение при зависании скорости + автообход YouTube."""
    if _is_twitch_vod_url(url) and _should_use_twitch_ffmpeg():
        options = _apply_hls_ffmpeg_downloader(options, options.get("ffmpeg_location"))

    ytdlp_exe = _find_ytdlp_exe_or_none() if runtime.is_frozen() else None
    if runtime.is_frozen() and not ytdlp_exe:
        log("yt-dlp.exe не найден — использую встроенный Python-модуль yt_dlp")
    if ytdlp_exe:

        def _frozen_extract(opts_run: dict):
            last_error: Exception | None = None
            attempts = (None,) if (not _is_youtube_url(url) or (opts_run.get("extractor_args") or {}).get("youtube")) else _effective_client_attempts()
            for _round in range(2):
                for clients in attempts:
                    if cancel_event is not None and cancel_event.is_set():
                        raise DownloadCancelled("Скачивание отменено пользователем")
                    cur_opts = dict(opts_run)
                    while True:
                        cli_args = _build_cli_args(cur_opts, clients=clients)
                        if section_range is not None:
                            cli_args += ["--download-sections", _section_range_cli(section_range), "--force-keyframes-at-cuts"]
                        cli_args += ["--newline", "--progress", url]
                        try:
                            _run_ytdlp_cli(
                                ytdlp_exe, cli_args, cancel_event=cancel_event,
                                progress=progress, status_cb=status_cb, label=label,
                                register_process=register_process,
                                unregister_process=unregister_process,
                            )
                            return {}
                        except DownloadCancelled:
                            raise
                        except Exception as exc:
                            retry_opts = _maybe_retry_recoverable(
                                exc, cur_opts, log, preserve_vcodec=is_vk_url(url), url=url
                            )
                            if retry_opts is not None:
                                cur_opts = retry_opts
                                continue
                            last_error = exc
                            message = _reraise_if_fatal_ytdlp_error(exc, cur_opts)
                            cl_label = ",".join(clients["player_client"]) if clients else "default"
                            log(f"Сетевой сбой (клиент {cl_label}): {message[:140]}")
                            if cancel_event is not None:
                                if cancel_event.wait(2.0):
                                    raise DownloadCancelled("Скачивание отменено пользователем")
                            else:
                                time.sleep(2.0)
                            break
            raise RuntimeError(_format_final_network_error(url, last_error))

        return _run_with_youtube_bypass(url, options, _frozen_extract, log, cancel_event=cancel_event)

    import yt_dlp

    def _py_extract(opts_run: dict):
        last_error: Exception | None = None
        attempts = (None,) if (not _is_youtube_url(url) or (opts_run.get("extractor_args") or {}).get("youtube")) else _effective_client_attempts()
        for _round in range(2):
            for clients in attempts:
                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCancelled("Скачивание отменено пользователем")
                timings = {"slow_since": None, "last_emit": 0.0}
                cur_opts = dict(opts_run)
                cur_opts["progress_hooks"] = [_make_hook(progress, cancel_event, timings, status_cb=status_cb, label=label)]
                if section_range is not None:
                    from yt_dlp.utils import download_range_func

                    cur_opts["download_ranges"] = download_range_func(None, [_section_range_py(section_range)])
                    cur_opts["force_keyframes_at_cuts"] = True
                if clients:
                    cur_opts["extractor_args"] = {"youtube": clients}
                while True:
                    try:
                        with yt_dlp.YoutubeDL(cur_opts) as ydl:
                            return ydl.extract_info(url, download=True)
                    except DownloadCancelled:
                        raise
                    except StalledDownload as exc:
                        last_error = exc
                        log(f"Загрузка зависла: {exc}. Переподключаюсь…")
                        if cancel_event is not None:
                            if cancel_event.wait(2.0):
                                raise DownloadCancelled("Скачивание отменено пользователем")
                        else:
                            time.sleep(2.0)
                        break
                    except Exception as exc:
                        retry_opts = _maybe_retry_recoverable(
                            exc, cur_opts, log, preserve_vcodec=is_vk_url(url), url=url
                        )
                        if retry_opts is not None:
                            cur_opts = retry_opts
                            continue
                        last_error = exc
                        message = _reraise_if_fatal_ytdlp_error(exc, cur_opts)
                        cl_label = ",".join(clients["player_client"]) if clients else "default"
                        log(f"Сетевой сбой (клиент {cl_label}): {message[:140]}")
                        if cancel_event is not None:
                            if cancel_event.wait(2.0):
                                raise DownloadCancelled("Скачивание отменено пользователем")
                        else:
                            time.sleep(2.0)
                        break
        raise RuntimeError(_format_final_network_error(url, last_error))

    return _run_with_youtube_bypass(url, options, _py_extract, log, cancel_event=cancel_event)


def _extract_with_retries(url: str, options: dict, log, cancel_event, progress=None,
                          status_cb=None, label: str = "Загрузка:",
                          section_range: tuple[float, float] | None = None,
                          register_process: Callable[[subprocess.Popen], None] | None = None,
                          unregister_process: Callable[[subprocess.Popen], None] | None = None):
    """Как _extract_with_retries_impl, но с одним прямым повтором для Twitch."""
    return _run_twitch_direct(
        url,
        options,
        log,
        lambda: _extract_with_retries_impl(
            url, options, log, cancel_event, progress,
            status_cb=status_cb, label=label,
            section_range=section_range,
            register_process=register_process,
            unregister_process=unregister_process,
        ),
    )


def download_audio(
    url: str,
    temp_dir: Path,
    ffmpeg_location: Path,
    progress: Callable[[float], None] | None = None,
    log: Callable[[str], None] | None = None,
    cancel_event=None,
    status_cb: Callable[[str, float | None], None] | None = None,
    register_process: Callable[[subprocess.Popen], None] | None = None,
    unregister_process: Callable[[subprocess.Popen], None] | None = None,
    section_range: tuple[float, float] | None = None,
) -> Path:
    """Шаг 1 экономного режима: только аудиодорожка для Whisper и скоринга."""
    temp_dir.mkdir(parents=True, exist_ok=True)
    log = log or (lambda _msg: None)
    url = normalize_platform_url(url)
    options = _base_options(ffmpeg_location, str(temp_dir / "audio.%(ext)s"), log)
    options["format"] = "ba[abr<=64]/ba[abr<=96]/ba/b[height<=360]/bestaudio/best"
    if _is_twitch_vod_url(url) and _should_use_twitch_ffmpeg():
        options = _apply_hls_ffmpeg_downloader(options, ffmpeg_location)
    log(f"Скачивание только аудио (экономный режим): {_log_url(url)}")
    try:
        _extract_with_retries(
            url, options, log, cancel_event, progress,
            status_cb=status_cb, label="Аудио:",
            section_range=section_range,
            register_process=register_process,
            unregister_process=unregister_process,
        )
    except DownloadCancelled:
        raise
    except Exception as exc:
        if not _is_twitch_vod_url(url):
            raise
        log(f"Audio_Only на Twitch не прошёл ({_clean_ytdlp_error(str(exc), 120)}) — скачиваю минимальный поток с аудио и извлекаю дорожку…")
        for old_f in temp_dir.glob("audio.*"):
            old_f.unlink(missing_ok=True)
        fb_opts = _base_options(ffmpeg_location, str(temp_dir / "audio_src.%(ext)s"), log)
        fb_opts = _apply_hls_ffmpeg_downloader(fb_opts, ffmpeg_location)
        fb_opts["format"] = "worst[acodec!=none]/bestaudio/best"
        _extract_with_retries(
            url, fb_opts, log, cancel_event, progress,
            status_cb=status_cb, label="Аудио (поток):",
            section_range=section_range,
            register_process=register_process,
            unregister_process=unregister_process,
        )
        src_cands = [p for p in temp_dir.glob("audio_src.*") if p.suffix not in (".part", ".ytdl")]
        if not src_cands:
            raise RuntimeError("Не удалось скачать поток Twitch VOD для извлечения аудио.") from exc
        src_media = max(src_cands, key=lambda p: p.stat().st_size)
        out_m4a = temp_dir / "audio.m4a"
        ff_bin = _ffmpeg_bin(ffmpeg_location)

        def extract_audio(codec: list[str]) -> tuple[int, str]:
            cmd = [ff_bin, "-y", "-nostdin", "-v", "error", "-i", str(src_media), "-vn",
                   "-c:a", *codec, str(out_m4a)]
            if cancel_event is not None or register_process is not None or unregister_process is not None:
                return _run_ffmpeg_cancellable(
                    cmd, timeout_sec=300, cancel_event=cancel_event,
                    register_process=register_process, unregister_process=unregister_process,
                )
            proc = subprocess.run(
                cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=300, env=_cli_subprocess_env(), **runtime.subprocess_hidden_kwargs(),
            )
            return proc.returncode, proc.stderr

        try:
            rc, stderr = extract_audio(["copy"])
            if rc != 0 or not out_m4a.is_file() or out_m4a.stat().st_size < 1024:
                safe_unlink(out_m4a)
                rc, stderr = extract_audio(["aac", "-b:a", "128k"])
            if rc != 0 or not out_m4a.is_file() or out_m4a.stat().st_size == 0:
                raise RuntimeError(f"FFmpeg не смог извлечь аудио из Twitch VOD: {stderr[:200]}") from exc
            return out_m4a
        except BaseException:
            safe_unlink(out_m4a)
            raise
        finally:
            for sf in src_cands:
                safe_unlink(sf)

    candidates = [p for p in temp_dir.glob("audio.*")
                  if p.suffix not in (".part", ".ytdl")]
    if not candidates:
        raise RuntimeError("Не удалось скачать аудио стрима.")
    return max(candidates, key=lambda p: p.stat().st_size)


def _run_ffmpeg_cancellable(
    cmd: list[str],
    *,
    timeout_sec: float,
    cancel_event=None,
    register_process: Callable[[subprocess.Popen], None] | None = None,
    unregister_process: Callable[[subprocess.Popen], None] | None = None,
    thread_name: str = "ffmpeg-stderr",
) -> tuple[int, str]:
    """Запускает FFmpeg с поддержкой мгновенной отмены по cancel_event и таймаута."""
    if cancel_event is not None and cancel_event.is_set():
        raise DownloadCancelled("Скачивание отменено пользователем")

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        env=_cli_subprocess_env(),
        **runtime.subprocess_hidden_kwargs(),
    )
    if register_process is not None:
        try:
            register_process(proc)
        except Exception:
            pass

    stderr_chunks: list[str] = []

    def _drain_stderr() -> None:
        if proc.stderr is None:
            return
        try:
            for raw_line in proc.stderr:
                stderr_chunks.append(decode_subprocess_bytes(raw_line))
        except (OSError, ValueError):
            pass

    stderr_reader = threading.Thread(target=_drain_stderr, daemon=True, name=thread_name)
    stderr_reader.start()

    deadline = time.monotonic() + max(1.0, float(timeout_sec))
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                runtime.kill_process_tree(proc)
                raise DownloadCancelled("Скачивание отменено пользователем")
            rc = proc.poll()
            if rc is not None:
                break
            if time.monotonic() >= deadline:
                runtime.kill_process_tree(proc)
                raise RuntimeError(f"FFmpeg превысил таймаут ({timeout_sec:.0f} с)")
            if cancel_event is not None:
                if cancel_event.wait(0.2):
                    runtime.kill_process_tree(proc)
                    raise DownloadCancelled("Скачивание отменено пользователем")
            else:
                time.sleep(0.2)

        stderr_reader.join(timeout=5.0)
        return rc, "".join(stderr_chunks)
    except BaseException:
        runtime.kill_process_tree(proc)
        raise
    finally:
        if proc.stderr is not None:
            try:
                proc.stderr.close()
            except OSError:
                pass
        if unregister_process is not None:
            try:
                unregister_process(proc)
            except Exception:
                pass


def _ffprobe_bin_for(ffmpeg_location: Path) -> str:
    probe_bin = Path(ffmpeg_location) / ("ffprobe.exe" if os.name == "nt" else "ffprobe")
    return str(probe_bin) if probe_bin.is_file() else (runtime.find_ffprobe() or "ffprobe")


def _probe_duration_seconds(ffprobe: str, path: Path | str) -> float:
    try:
        from utils.system_check import run_hidden

        proc = run_hidden(
            [
                ffprobe, "-v", "error", "-show_entries", "format=duration",
                "-of", "csv=p=0", str(path),
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
        )
        return float((proc.stdout or "0").strip() or 0)
    except Exception:
        return 0.0


def _probe_section_valid(
    ffprobe: str,
    path: Path | str,
    *,
    require_video: bool = True,
) -> bool:
    """Проверяет, что секционный файл не пустой и содержит потоки."""
    p = Path(path)
    try:
        if not p.is_file() or p.stat().st_size <= 0:
            return False
        if p.stat().st_size <= 10000:
            return False
        from utils.system_check import run_hidden

        proc = run_hidden(
            [
                ffprobe, "-v", "error",
                "-show_entries", "format=duration:stream=codec_type",
                "-of", "json", str(p),
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
        )
        if proc.returncode != 0:
            return False
        data = json.loads(proc.stdout or "{}")
        duration = float(((data.get("format") or {}).get("duration") or 0) or 0)
        if duration <= 0:
            return False
        if require_video:
            streams = data.get("streams") or []
            if not any(str(s.get("codec_type") or "").lower() == "video" for s in streams if isinstance(s, dict)):
                return False
        return True
    except Exception:
        return False


def cut_local_section(
    input_path: Path | str,
    out_path: Path,
    start: float,
    end: float | None,
    ffmpeg_location: Path,
    *,
    audio_only: bool = False,
    cancel_event=None,
    register_process: Callable[[subprocess.Popen], None] | None = None,
    unregister_process: Callable[[subprocess.Popen], None] | None = None,
) -> Path:
    """Вырезает диапазон локального файла; таймкоды результата начинаются с 0."""
    if cancel_event is not None and cancel_event.is_set():
        raise DownloadCancelled("Скачивание отменено пользователем")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    start = max(0.0, float(start))
    if end is not None:
        end = float(end)
        if end <= start:
            raise ValueError(
                f"Конец диапазона ({end:.3f} с) должен быть больше начала ({start:.3f} с)"
            )
    ffprobe = _ffprobe_bin_for(ffmpeg_location)
    total = _probe_duration_seconds(ffprobe, input_path)
    if total > 0 and start >= total:
        raise ValueError(
            f"Начало диапазона ({start:.1f} с) не меньше длительности видео ({total:.1f} с)"
        )
    if end is None:
        if total <= 0:
            raise ValueError(
                "Не удалось определить длительность источника для нарезки до конца"
            )
        end_value = total
    else:
        end_value = min(end, total) if total > 0 else end
    if end_value <= start:
        raise ValueError(
            f"Итоговый диапазон пуст: начало {start:.3f} с, конец {end_value:.3f} с"
        )
    duration = end_value - start
    ffmpeg = _ffmpeg_bin(ffmpeg_location)
    base = [ffmpeg, "-y", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{duration:.3f}", "-i", str(input_path)]
    timeout_sec = max(120.0, duration * 6)

    out_path.unlink(missing_ok=True)
    copy_cmd = [*base, "-c", "copy", "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", str(out_path)]
    rc, _stderr = _run_ffmpeg_cancellable(
        copy_cmd,
        timeout_sec=timeout_sec,
        cancel_event=cancel_event,
        register_process=register_process,
        unregister_process=unregister_process,
        thread_name="local-cut-copy-stderr",
    )
    if rc == 0 and out_path.is_file() and out_path.stat().st_size >= 10000:
        cut_duration = _probe_duration_seconds(ffprobe, out_path)
        if cut_duration <= 0 or abs(cut_duration - duration) <= 3.0:
            return out_path

    out_path.unlink(missing_ok=True)
    if audio_only:
        codec_args = [
            "-vn", "-c:a", "aac", "-b:a", "160k",
            "-af", "aresample=async=1:first_pts=0",
        ]
    else:
        codec_args = [
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            # CFR + выравнивание звука: VFR-исходник иначе даёт замирание
            # последних секунд, когда аудио ещё продолжается.
            "-fps_mode", "cfr",
            "-c:a", "aac", "-b:a", "160k",
            "-af", "aresample=async=1:first_pts=0",
        ]
    encode_cmd = [*base, *codec_args, "-movflags", "+faststart", str(out_path)]
    rc, stderr_data = _run_ffmpeg_cancellable(
        encode_cmd,
        timeout_sec=timeout_sec,
        cancel_event=cancel_event,
        register_process=register_process,
        unregister_process=unregister_process,
        thread_name="local-cut-enc-stderr",
    )
    if rc != 0 or not out_path.is_file() or out_path.stat().st_size < 10000:
        raise RuntimeError("Не удалось вырезать диапазон: " + stderr_data[-300:])
    return out_path


def _cut_direct_section(
    url: str,
    out_path: Path,
    start: float,
    end: float,
    ffmpeg_location: Path,
    cancel_event=None,
    register_process: Callable[[subprocess.Popen], None] | None = None,
    unregister_process: Callable[[subprocess.Popen], None] | None = None,
) -> None:
    """Прямая ссылка на файл: сначала быстрый stream copy, при ошибке — перекодирование."""
    if cancel_event is not None and cancel_event.is_set():
        raise DownloadCancelled("Скачивание отменено пользователем")

    start = max(0.0, float(start))
    end = float(end)
    if end <= start:
        raise ValueError(
            f"Конец диапазона ({end:.3f} с) должен быть больше начала ({start:.3f} с)"
        )
    duration = end - start
    proxy = _ffmpeg_http_proxy(_system_proxy())
    base = [_ffmpeg_bin(ffmpeg_location), "-y", "-v", "error", "-rw_timeout", "30000000"]
    if proxy and url.lower().startswith(("http://", "https://")):
        base += ["-http_proxy", proxy]
    base += ["-ss", f"{start:.3f}", "-t", f"{duration:.3f}", "-i", url]
    timeout_sec = max(120.0, duration * 6)

    copy_cmd = [*base, "-c", "copy", "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", "-f", "mp4", str(out_path)]
    rc, stderr_data = _run_ffmpeg_cancellable(
        copy_cmd,
        timeout_sec=timeout_sec,
        cancel_event=cancel_event,
        register_process=register_process,
        unregister_process=unregister_process,
        thread_name="direct-cut-copy-stderr",
    )
    if rc == 0 and out_path.exists() and out_path.stat().st_size >= 10000:
        return

    out_path.unlink(missing_ok=True)
    encode_cmd = [
        *base,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-fps_mode", "cfr",
        "-c:a", "aac", "-b:a", "160k",
        "-af", "aresample=async=1:first_pts=0",
        "-movflags", "+faststart", "-f", "mp4", str(out_path),
    ]
    rc, stderr_data = _run_ffmpeg_cancellable(
        encode_cmd,
        timeout_sec=timeout_sec,
        cancel_event=cancel_event,
        register_process=register_process,
        unregister_process=unregister_process,
        thread_name="direct-cut-enc-stderr",
    )
    if rc != 0 or not out_path.exists() or out_path.stat().st_size < 10000:
        raise RuntimeError("Не удалось вырезать фрагмент: " + stderr_data[-300:])


def download_sections(
    url: str,
    temp_dir: Path,
    ffmpeg_location: Path,
    ranges: list[tuple[float, float]],
    progress: Callable[[float], None] | None = None,
    log: Callable[[str], None] | None = None,
    cancel_event=None,
    status_cb: Callable[[str, float | None], None] | None = None,
    register_process: Callable[[subprocess.Popen], None] | None = None,
    unregister_process: Callable[[subprocess.Popen], None] | None = None,
    max_quality: str | None = None,
    force_video_selector: bool = False,
) -> list[Path]:
    """Шаг 2 экономного режима: по файлу на клип через download_ranges.

    force_keyframes_at_cuts=True делает стыки точными, поэтому таймкод 0
    каждого файла совпадает с началом запрошенного диапазона.
    """
    temp_dir.mkdir(parents=True, exist_ok=True)
    log = log or (lambda _msg: None)
    url = normalize_platform_url(url)
    ffprobe_bin = _ffprobe_bin_for(ffmpeg_location)
    direct = bool(re.search(r"\.(mp4|mov|webm|mkv|m4v)(\?|$)", url, re.I))
    paths: list[Path] = []
    for i, (start, end) in enumerate(ranges):
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelled("Скачивание отменено пользователем")
        existing_sec: list[Path] = []
        for p in temp_dir.glob(f"section_{i:03d}.*"):
            if p.suffix.lower() in (".part", ".ytdl", ".tmp"):
                continue
            if not p.is_file() or p.stat().st_size <= 10000:
                continue
            if _probe_section_valid(ffprobe_bin, p, require_video=True):
                existing_sec.append(p)
            else:
                log(f"Фрагмент {i + 1}/{len(ranges)}: битый section-файл {p.name} проигнорирован")
        if existing_sec:
            chosen_sec = max(existing_sec, key=lambda p: p.stat().st_size)
            log(f"Фрагмент {i + 1}/{len(ranges)}: найден на диске ({chosen_sec.name}), пропускаю скачивание")
            paths.append(chosen_sec)
            continue
        log(f"Фрагмент {i + 1}/{len(ranges)}: {start:.1f}-{end:.1f} с")
        out_mp4 = temp_dir / f"section_{i:03d}.mp4"
        if direct:
            tmp_mp4 = out_mp4.with_name(out_mp4.name + ".part")
            tmp_mp4.unlink(missing_ok=True)
            try:
                _cut_direct_section(
                    url,
                    tmp_mp4,
                    start,
                    end,
                    ffmpeg_location,
                    cancel_event=cancel_event,
                    register_process=register_process,
                    unregister_process=unregister_process,
                )
                if not _probe_section_valid(ffprobe_bin, tmp_mp4, require_video=True):
                    raise RuntimeError(
                        f"Фрагмент {i + 1}: ffprobe не подтвердил видео/длительность"
                    )
                os.replace(tmp_mp4, out_mp4)
            finally:
                tmp_mp4.unlink(missing_ok=True)
            paths.append(out_mp4)
            continue
        options = _base_options(ffmpeg_location, str(temp_dir / f"section_{i:03d}.%(ext)s"), log)
        options["format"] = format_for_source(url, max_quality, force_video_selector=force_video_selector)
        if not (runtime.is_frozen() and _find_ytdlp_exe_or_none()):
            from yt_dlp.utils import download_range_func
            options["download_ranges"] = download_range_func(None, [(start, end)])
        options["force_keyframes_at_cuts"] = True
        options["concurrent_fragment_downloads"] = 8

        def frag_progress(f: float, i: int = i) -> None:
            if progress:
                progress((i + f) / len(ranges))

        def frag_status(msg: str, frac: float | None, i: int = i) -> None:
            if status_cb:
                overall = (i + (frac or 0.0)) / len(ranges)
                status_cb(f"Фрагмент {i + 1}/{len(ranges)} · {msg}", overall)

        _extract_with_retries(url, options, log, cancel_event, frag_progress,
                              status_cb=frag_status, label="",
                              section_range=(start, end),
                              register_process=register_process,
                              unregister_process=unregister_process)
        candidates: list[Path] = []
        for p in sorted(temp_dir.glob(f"section_{i:03d}.*"), key=lambda x: x.stat().st_size, reverse=True):
            if p.suffix.lower() in (".part", ".ytdl", ".tmp") or not p.is_file():
                continue
            if _probe_section_valid(ffprobe_bin, p, require_video=True):
                candidates.append(p)
            else:
                log(f"Фрагмент {i + 1}/{len(ranges)}: битый {p.name} удалён")
                p.unlink(missing_ok=True)
        if not candidates:
            raise RuntimeError(f"Не удалось скачать фрагмент {i + 1}.")
        paths.append(candidates[0])
    return paths


_PROBE_META_TTL_SEC = 90.0
_probe_meta_lock = threading.Lock()
_probe_meta_cache: dict[str, tuple[float, dict]] = {}


def probe_media_metadata(url: str, timeout: float = 8.0) -> dict:
    """Быстро получает метаданные (title, uploader, channel) по URL без скачивания видео (с TTL-кэшем)."""
    src = (url or "").strip()
    if not src or not src.lower().startswith(("http://", "https://")):
        return {}
    try:
        src = normalize_platform_url(src)
    except ValueError:
        return {}
    cache_key = source_cache.canonical_source_key(src) or src
    now_m = time.monotonic()
    with _probe_meta_lock:
        hit = _probe_meta_cache.get(cache_key)
        if hit is not None and (now_m - hit[0]) < _PROBE_META_TTL_SEC:
            return dict(hit[1])
    options = build_ytdlp_opts({
        "skip_download": True,
        "ignore_no_formats_error": True,
        "socket_timeout": max(3, round(timeout)),
    })
    def _extract_probe(opts_run: dict):
        exe = _find_ytdlp_exe_or_none() if runtime.is_frozen() else None
        if exe:
            from utils.system_check import run_hidden
            cli_args = _build_cli_args(opts_run, is_probe=True) + [
                "--dump-single-json", "--skip-download", "--ignore-no-formats-error", src,
            ]
            proc = run_hidden(
                [exe, *cli_args],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                env=_cli_subprocess_env(),
                timeout=max(5.0, float(timeout)),
            )
            if proc.returncode != 0 or not (proc.stdout or "").strip():
                detail = _clean_ytdlp_error(f"{proc.stderr or ''}\n{proc.stdout or ''}", 300)
                raise RuntimeError(detail or f"yt-dlp завершился с кодом {proc.returncode}")
            return json.loads(proc.stdout)
        import yt_dlp

        with yt_dlp.YoutubeDL(opts_run) as ydl:
            return ydl.extract_info(src, download=False)

    try:
        info = _run_with_youtube_bypass(src, options, _extract_probe, lambda _m: None)
        if not isinstance(info, dict):
            return {}
        try:
            dur = max(0.0, float(info.get("duration") or 0.0))
        except (TypeError, ValueError):
            dur = 0.0
        meta = {
            "title": str(info.get("title") or info.get("fulltitle") or "").strip(),
            "uploader": str(info.get("uploader") or "").strip(),
            "channel": str(info.get("channel") or "").strip(),
            "creator": str(info.get("creator") or "").strip(),
            "duration": dur,
        }
        if meta["title"] or meta["uploader"] or meta["channel"] or meta["creator"] or dur > 0.0:
            with _probe_meta_lock:
                if len(_probe_meta_cache) >= 64:
                    oldest_k = min(_probe_meta_cache, key=lambda k: _probe_meta_cache[k][0])
                    _probe_meta_cache.pop(oldest_k, None)
                _probe_meta_cache[cache_key] = (time.monotonic(), dict(meta))
        return meta
    except Exception:
        return {}


def select_probe_format(info: dict) -> dict | None:
    """Выбирает прямой видеопоток (предпочтительно 480p–720p) из info['formats'].

    Исключает сториборды (mhtml) и аудио-only потоки без видеодорожки.
    """
    formats = info.get("formats") or []
    candidates: list[dict] = []
    for f in formats:
        url = f.get("url")
        if not url:
            continue
        vcodec = (f.get("vcodec") or "none").lower()
        ext = (f.get("ext") or "").lower()
        proto = (f.get("protocol") or "").lower()
        note = (f.get("format_note") or "").lower()
        if vcodec == "none" or ext == "mhtml" or proto == "mhtml" or "storyboard" in note:
            continue
        candidates.append(f)

    if candidates:
        def rank(f: dict) -> tuple:
            h = int(f.get("height") or 0)
            proto = (f.get("protocol") or "").lower()
            is_http = 1 if proto in ("https", "http") else 0
            in_sweet_spot = 1 if 480 <= h <= 720 else 0
            under_1080 = 1 if 0 < h <= 1080 else 0
            res_score = h if in_sweet_spot else (-abs(h - 640) if h > 0 else -10000)
            is_mp4 = 1 if (f.get("ext") or "").lower() == "mp4" else 0
            return (in_sweet_spot, is_http, under_1080, is_mp4, res_score)

        return max(candidates, key=rank)

    if info.get("url") and (info.get("vcodec") or "none").lower() != "none":
        return info
    return None


def _extract_fallback_image_url(info: dict) -> str | None:
    """Запасной URL сториборда/превью, если видеопоток не отдался."""
    for f in (info.get("formats") or []):
        note = (f.get("format_note") or "").lower()
        if ("storyboard" in note or f.get("ext") == "mhtml") and f.get("fragments"):
            frags = f["fragments"]
            mid = frags[len(frags) // 2]
            if mid.get("url"):
                return mid["url"]
    thumbs = [t for t in (info.get("thumbnails") or []) if t.get("url")]
    if thumbs:
        best = max(thumbs, key=lambda t: (t.get("width") or 0, t.get("preference") or 0))
        return best["url"]
    return info.get("thumbnail")


def _download_image_frame(image_url: str, out_png: Path, ffmpeg: str) -> Path | None:
    """Скачивает стоп-кадр/превью по URL и конвертирует в PNG через ffmpeg."""
    from utils.system_check import run_hidden

    proxy = _system_proxy()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"https": proxy, "http": proxy} if proxy else {})
    )
    req = urllib.request.Request(image_url, headers={"User-Agent": "Mozilla/5.0"})
    tmp_raw = out_png.with_suffix(".probe_img")
    try:
        with opener.open(req, timeout=20) as resp:
            tmp_raw.write_bytes(resp.read())
        proc = run_hidden(
            [ffmpeg, "-y", "-v", "error", "-i", str(tmp_raw), "-frames:v", "1", str(out_png)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        if proc.returncode == 0 and out_png.is_file() and out_png.stat().st_size > 0:
            return out_png
    except Exception:
        return None
    finally:
        tmp_raw.unlink(missing_ok=True)
    return None


def _probe_video_source(url: str, log) -> dict:
    """Возвращает {url, headers, duration, fallback_image, error} без скачивания видео."""
    url = normalize_platform_url(url)
    options = build_ytdlp_opts({
        "skip_download": True,
        "ignore_no_formats_error": True,
    })
    last_err = ""

    exe = _find_ytdlp_exe_or_none() if runtime.is_frozen() else None
    if exe:
        from utils.system_check import run_hidden
        ytdlp_exe = exe

        def _frozen_probe(opts_run: dict):
            nonlocal last_err
            attempts = (None,) if (not _is_youtube_url(url) or (opts_run.get("extractor_args") or {}).get("youtube")) else _effective_client_attempts()
            for clients in attempts:
                cli_args = _build_cli_args(opts_run, clients=clients, is_probe=True) + [
                    "--dump-single-json", "--skip-download", "--ignore-no-formats-error", url,
                ]
                proc = run_hidden(
                    [ytdlp_exe, *cli_args],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    env=_cli_subprocess_env(),
                    timeout=90,
                )
                if proc.returncode == 0 and (proc.stdout or "").strip():
                    try:
                        return json.loads(proc.stdout)
                    except ValueError:
                        pass
                msg = _clean_ytdlp_error(proc.stderr or proc.stdout or "")
                last_err = msg
                if _is_browser_cookie_error(msg, opts_run):
                    raise BrowserCookieError(msg)
                if _is_bot_check_error(msg):
                    raise YouTubeBotCheckError(msg)
                if not _is_network_error(msg):
                    log(f"Прямой URL кадра не получен: {msg[:140]}")
                    break
            return None

        info = _run_with_youtube_bypass(url, options, _frozen_probe, log)
    else:
        import yt_dlp

        def _py_probe(opts_run: dict):
            nonlocal last_err
            attempts = (None,) if (not _is_youtube_url(url) or (opts_run.get("extractor_args") or {}).get("youtube")) else _effective_client_attempts()
            for clients in attempts:
                opts = dict(opts_run)
                if clients:
                    opts["extractor_args"] = {"youtube": clients}
                try:
                    with yt_dlp.YoutubeDL(opts) as ydl:
                        res = ydl.extract_info(url, download=False)
                    if res:
                        return res
                except Exception as exc:
                    msg = _clean_ytdlp_error(str(exc))
                    last_err = msg
                    if _is_browser_cookie_error(msg, opts_run):
                        raise BrowserCookieError(msg) from exc
                    if _is_bot_check_error(msg):
                        raise YouTubeBotCheckError(msg) from exc
                    if not _is_network_error(msg):
                        log(f"Прямой URL кадра не получен: {msg[:140]}")
                        break
            return None

        info = _run_with_youtube_bypass(url, options, _py_probe, log)

    if not info:
        return {"url": None, "headers": "", "duration": 0.0,
                "fallback_image": None, "error": last_err}

    pick = select_probe_format(info)
    try:
        duration = max(0.0, float(info.get("duration") or 0.0))
    except (TypeError, ValueError):
        duration = 0.0
    fallback_image = _extract_fallback_image_url(info)
    if not pick:
        return {"url": None, "headers": "", "duration": duration,
                "fallback_image": fallback_image, "error": last_err}
    headers = "".join(f"{k}: {v}\r\n" for k, v in (pick.get("http_headers") or {}).items())
    return {"url": pick["url"], "headers": headers, "duration": duration,
            "fallback_image": fallback_image, "error": last_err}


def _direct_video_info(url: str, log) -> tuple[str | None, str, float]:
    """Прямой URL видеоформата, заголовки и длительность (сек) без загрузки."""
    res = _probe_video_source(url, log)
    return res["url"], res["headers"], res["duration"]


def _direct_video_url(url: str, log) -> tuple[str | None, str]:
    """Прямой URL видеоформата для покадрового чтения ffmpeg без загрузки."""
    direct_url, headers, _ = _direct_video_info(url, log)
    return direct_url, headers


def grab_frame(
    source,
    t: float,
    out_png: Path,
    ffmpeg_location: Path,
    log: Callable[[str], None] | None = None,
    cancel_event=None,
    register_process: Callable[[subprocess.Popen], None] | None = None,
    unregister_process: Callable[[subprocess.Popen], None] | None = None,
) -> Path:
    """Один кадр в момент t без скачивания всего видео.

    Локальный файл - ffmpeg -ss; ссылка - прямой URL подходящего формата
    (с куками и JS-рантаймом из build_ytdlp_opts). При отсутствии потока
    пробует 1-сек фрагмент или превью, а при антиботе YouTube сообщает об этом.
    """
    if cancel_event is not None and cancel_event.is_set():
        raise DownloadCancelled("Получение кадра отменено пользователем")

    log = log or (lambda _msg: None)
    out_png = Path(out_png)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = _ffmpeg_bin(ffmpeg_location)
    src = str(source)
    is_url = src.lower().startswith(("http://", "https://"))
    last_err = ""
    probe: dict | None = None
    if is_url:
        probe = _probe_video_source(src, log)

    proxy = _ffmpeg_http_proxy(_system_proxy())
    frame_timeout = 30.0 if is_url else 60.0
    for tt in dict.fromkeys([max(0.0, t), 10.0]):
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelled("Получение кадра отменено пользователем")
        if is_url:
            direct_url = probe["url"] if probe else None
            headers = probe["headers"] if probe else ""
            if not direct_url:
                break
            cmd = [ffmpeg, "-y", "-v", "error", "-rw_timeout", "15000000"]
            if proxy:
                cmd += ["-http_proxy", proxy]
            cmd += ["-ss", f"{tt:.3f}"]
            if headers:
                cmd += ["-headers", headers]
            cmd += ["-i", direct_url, "-frames:v", "1", str(out_png)]
        else:
            cmd = [ffmpeg, "-y", "-v", "error", "-ss", f"{tt:.3f}",
                   "-i", src, "-frames:v", "1", str(out_png)]
        try:
            rc, stderr_txt = _run_ffmpeg_cancellable(
                cmd,
                timeout_sec=frame_timeout,
                cancel_event=cancel_event,
                register_process=register_process,
                unregister_process=unregister_process,
                thread_name="grab-frame-stderr",
            )
            if rc == 0 and out_png.exists() and out_png.stat().st_size > 0:
                return out_png
            last_err = stderr_txt[-300:]
        except DownloadCancelled:
            raise
        except Exception as exc:
            last_err = str(exc)[-300:]

    if is_url:
        try:
            sections = download_sections(
                src, out_png.parent, ffmpeg_location, [(10.0, 11.0)],
                log=log, cancel_event=cancel_event,
                register_process=register_process, unregister_process=unregister_process,
            )
            rc, stderr_txt = _run_ffmpeg_cancellable(
                [ffmpeg, "-y", "-v", "error", "-i", str(sections[0]), "-frames:v", "1", str(out_png)],
                timeout_sec=30.0,
                cancel_event=cancel_event,
                register_process=register_process,
                unregister_process=unregister_process,
                thread_name="grab-frame-sec-stderr",
            )
            if rc == 0 and out_png.exists() and out_png.stat().st_size > 0:
                return out_png
            last_err = stderr_txt[-300:]
        except (DownloadCancelled, YouTubeBotCheckError):
            raise
        except Exception as exc:
            last_err = str(exc)[:300]

        if probe and probe.get("fallback_image"):
            log("Видеопоток недоступен — пробую сториборд/превью…")
            img_path = _download_image_frame(probe["fallback_image"], out_png, ffmpeg)
            if img_path is not None:
                return img_path

        if _is_youtube_url(src):
            raise YouTubeAuthRequiredError()

    raise RuntimeError("Не удалось получить кадр для выделения вебки: " + (last_err or "поток недоступен"))
