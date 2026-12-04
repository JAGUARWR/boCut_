"""Скачивание видео по ссылке (YouTube, Twitch и др.) через yt-dlp в папку temp/.

Сетевые сбои (SSL EOF, обрывы, таймауты) переживают повторные попытки с
перебором клиентов YouTube: VPN/провайдер может рвать TLS к player API
одного клиента, но пропускать другой.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Callable

from core import runtime, youtube_auth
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


class YouTubeBotCheckError(RuntimeError):
    """YouTube потребовал подтверждение / cookies."""
    code = "youtube_auth_required"


class YouTubeAuthRequiredError(YouTubeBotCheckError):
    """Все автоматические обходы антибота YouTube исчерпаны — нужен вход в 1 клик."""
    code = "youtube_auth_required"

    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            message
            or "YouTube запросил проверку на бота. Войдите один раз — дальше приложение будет подтягивать всё само"
        )


YOUTUBE_BOT_CHECK_MSG = (
    "YouTube запросил проверку на бота — войдите в YouTube в Настройках "
    "или укажите cookies.txt / браузер (Firefox/Edge)"
)


# Watchdog: trickle-зависание (скорость есть, но почти нулевая)
# не ловится socket_timeout, поэтому следим за скоростью прямо в progress-хуке.
STALL_SPEED = 45 * 1024
STALL_SECONDS = 45.0


def _ensure_ffmpeg_path(ffmpeg_location: Path) -> None:
    ffmpeg_dir = str(ffmpeg_location)
    if ffmpeg_dir not in os.environ.get("PATH", "").split(os.pathsep):
        os.environ["PATH"] = ffmpeg_dir + os.pathsep + os.environ.get("PATH", "")


def _ffmpeg_bin(ffmpeg_location: Path) -> str:
    name = "ffmpeg.exe" if sys.platform.startswith("win") else "ffmpeg"
    return str(Path(ffmpeg_location) / name)


def _system_proxy() -> str | None:
    """Прокси из env или системных настроек Windows.

    yt-dlp НЕ читает системный прокси Windows сам: без этого он ходит напрямую,
    а прямые TLS-соединения к YouTube из РФ обрываются (SSL EOF). Браузер при
    этом работает, потому что системный прокси использует он.
    """
    for var in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        value = os.environ.get(var)
        if value:
            return value
    if sys.platform.startswith("win"):
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
            ) as key:
                enable, _ = winreg.QueryValueEx(key, "ProxyEnable")
                server, _ = winreg.QueryValueEx(key, "ProxyServer")
            if enable and server:
                if "=" in server:
                    parts = dict(p.split("=", 1) for p in server.split(";") if "=" in p)
                    server = parts.get("https") or parts.get("http") or ""
                if server:
                    return server if "://" in server else f"http://{server}"
        except OSError:
            pass
    return None


_NETWORK_MARKERS = (
    "SSL", "EOF", "timed out", "timeout", "Connection", "connection",
    "network", "Network", "Unable to download", "Remote end closed",
    "reset by peer", "Temporary failure",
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


def _is_network_error(message: str) -> bool:
    return any(marker in message for marker in _NETWORK_MARKERS)


def _is_bot_check_error(message: str) -> bool:
    low = (message or "").lower()
    return any(marker in low for marker in _BOT_CHECK_MARKERS)


def detect_js_runtime() -> str | None:
    """Определяет доступный JS-рантайм ('deno' | 'node' | None)."""
    if runtime.find_deno():
        return "deno"
    if shutil.which("node"):
        return "node"
    return None


def build_ytdlp_opts(extra: dict | None = None) -> dict:
    """Единый билдер опций yt-dlp: прокси, cookies (.env), JS-рантайм, пауза."""
    opts: dict = {
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "retries": 3,
        "fragment_retries": 5,
        "socket_timeout": 30,
        "sleep_interval_requests": 1,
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
    sec = int(round(seconds))
    if sec < 60:
        return f"~{sec} с"
    m, s = divmod(sec, 60)
    return f"~{m}м {s:02d}с"


def _format_dl_status(label: str, d: dict) -> tuple[str, float | None]:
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
    return " · ".join(parts), frac


_CLI_PROGRESS_RE = re.compile(
    r"\[download\]\s+(?P<pct>\d+(?:\.\d+)?)%"
    r"(?:\s+of\s+~?\s*(?P<total>[\d.]+)(?P<tunit>[KMGTP]?i?B))?"
    r"(?:.*?\bat\s+(?P<speed>[\d.]+)(?P<sunit>[KMGTP]?i?B/s))?"
    r"(?:.*?\bETA\s+(?P<eta>[0-9:]+))?",
    re.I,
)


def _require_ytdlp_exe() -> str:
    exe = runtime.find_ytdlp()
    if not exe:
        raise RuntimeError(
            "Не найден yt-dlp.exe (ни в %LocalAppData%\\boCut\\bin, ни рядом с приложением). "
            "Поместите yt-dlp.exe в папку bin или переустановите boCut Studio."
        )
    return exe


def _cli_subprocess_env(extra_dir: Path | None = None) -> dict[str, str]:
    """Гарантирует наличие USER_DATA_DIR/bin и APP_DIR/bin (deno, ffmpeg) в начале PATH."""
    env = os.environ.copy()
    prep: list[str] = []
    for d in (
        extra_dir,
        runtime.user_data_dir() / "bin",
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


def _build_cli_args(opts: dict, *, clients: dict | None = None, is_probe: bool = False) -> list[str]:
    args: list[str] = [
        "--no-playlist",
        "--no-warnings",
        "--retries", str(opts.get("retries", 3)),
        "--fragment-retries", str(opts.get("fragment_retries", 5)),
        "--socket-timeout", str(opts.get("socket_timeout", 30)),
    ]
    if not is_probe and opts.get("sleep_interval_requests"):
        args += ["--sleep-requests", str(opts["sleep_interval_requests"])]
    if opts.get("proxy"):
        args += ["--proxy", str(opts["proxy"])]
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
    effective_clients = clients or (opts.get("extractor_args") or {}).get("youtube")
    if effective_clients and effective_clients.get("player_client"):
        args += ["--extractor-args", f"youtube:player_client={','.join(effective_clients['player_client'])}"]
    return args


def _run_ytdlp_cli(
    ytdlp_exe: str,
    args: list[str],
    cancel_event=None,
    progress: Callable[[float], None] | None = None,
    status_cb: Callable[[str, float | None], None] | None = None,
    label: str = "Загрузка:",
) -> str:
    proc = subprocess.Popen(
        [ytdlp_exe, *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_cli_subprocess_env(),
        **runtime.subprocess_hidden_kwargs(),
    )
    lines: list[str] = []
    last_emit = 0.0
    try:
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            if cancel_event is not None and cancel_event.is_set():
                proc.terminate()
                raise DownloadCancelled("Скачивание отменено пользователем")
            line = raw_line.strip()
            if not line:
                continue
            lines.append(line)
            m = _CLI_PROGRESS_RE.search(line)
            if m:
                pct = min(max(float(m.group("pct")) / 100.0, 0.0), 1.0)
                if progress:
                    progress(pct)
                now = time.monotonic()
                if status_cb and (now - last_emit >= 0.35 or pct >= 1.0):
                    last_emit = now
                    parts = [f"{label} {pct:.0%}"]
                    if m.group("speed"):
                        parts.append(f"{m.group('speed')}{m.group('sunit')}")
                    if m.group("total"):
                        parts.append(f"{m.group('total')}{m.group('tunit')}")
                    if m.group("eta"):
                        parts.append(f"ETA {m.group('eta')}")
                    status_cb(" · ".join(parts), pct)
        rc = proc.wait()
    except DownloadCancelled:
        try:
            proc.kill()
        except OSError:
            pass
        raise
    out = "\n".join(lines)
    if rc != 0:
        raise RuntimeError(out[-800:] or f"yt-dlp завершился с кодом {rc}")
    return out


_cached_ytdlp_version: str | None = None


def get_ytdlp_version(force_refresh: bool = False) -> str:
    global _cached_ytdlp_version
    if _cached_ytdlp_version and not force_refresh:
        return _cached_ytdlp_version
    if runtime.is_frozen():
        exe = runtime.find_ytdlp()
        if not exe:
            return ""
        from utils.system_check import run_hidden
        try:
            proc = run_hidden([exe, "--version"], capture_output=True, text=True, timeout=15)
            _cached_ytdlp_version = (proc.stdout or "").strip()
            return _cached_ytdlp_version
        except Exception:
            return ""
    try:
        import yt_dlp
        _cached_ytdlp_version = str(yt_dlp.version.__version__)
        return _cached_ytdlp_version
    except Exception:
        return ""


def update_ytdlp_binary() -> str:
    global _cached_ytdlp_version

    if runtime.is_frozen():
        runtime.ensure_user_data_ready()
        exe = _require_ytdlp_exe()
        proc = subprocess.run(
            [exe, "-U"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=180,
            **runtime.subprocess_hidden_kwargs(),
        )
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or proc.stdout or "yt-dlp -U error")[-400:])
        _cached_ytdlp_version = None
        return get_ytdlp_version(force_refresh=True)

    proc = subprocess.run(
        [sys.executable, "-m", "pip", "install", "-U", "yt-dlp[default]"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=180,
        **runtime.subprocess_hidden_kwargs(),
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout)[-400:])
    ver_proc = subprocess.run(
        [sys.executable, "-c", "import yt_dlp; print(yt_dlp.version.__version__)"],
        capture_output=True, text=True, encoding="utf-8",
        timeout=15,
        **runtime.subprocess_hidden_kwargs(),
    )
    return (ver_proc.stdout or "").strip()


def _is_youtube_url(url: str) -> bool:
    low = (url or "").lower()
    return "youtube.com" in low or "youtu.be" in low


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
    """Запускает runner(opts); при антиботе YouTube проходит уровни 1 -> 2 -> 3."""
    try:
        return runner(base_opts)
    except DownloadCancelled:
        raise
    except YouTubeBotCheckError as first_err:
        if not _is_youtube_url(url):
            raise
        # Уровень 1: клиент tv,android_vr без куки
        lvl1 = {k: v for k, v in base_opts.items() if k not in ("cookiefile", "cookiesfrombrowser")}
        lvl1["extractor_args"] = {"youtube": {"player_client": ["tv", "android_vr"]}}
        log("YouTube запросил проверку — пробую клиент tv,android_vr (уровень 1)…")
        try:
            return runner(lvl1)
        except DownloadCancelled:
            raise
        except Exception as e1:
            log(f"Уровень 1 не прошёл: {str(e1)[:120]}")

        # Уровень 2: тихий перебор реально установленных браузеров на ПК
        tried_browser = (base_opts.get("cookiesfrombrowser") or ("",))[0]
        for browser in detect_installed_browsers():
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelled("Скачивание отменено пользователем")
            if browser == tried_browser:
                continue
            lvl2 = {k: v for k, v in base_opts.items() if k not in ("cookiefile", "extractor_args")}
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
                log(f"Браузер {browser} не подошёл: {str(e2)[:100]}")

        raise YouTubeAuthRequiredError() from first_err


def download_video(
    url: str,
    temp_dir: Path,
    ffmpeg_location: Path,
    progress: Callable[[float], None] | None = None,
    log: Callable[[str], None] | None = None,
    cancel_event=None,
    status_cb: Callable[[str, float | None], None] | None = None,
) -> Path:
    temp_dir.mkdir(parents=True, exist_ok=True)
    log = log or (lambda _msg: None)
    _ensure_ffmpeg_path(ffmpeg_location)

    options = build_ytdlp_opts({
        "format": "bv*[height<=1080]+ba/b[height<=1080]/bv*+ba/b",
        "outtmpl": str(temp_dir / "%(id)s.%(ext)s"),
        # Куски HLS/.part и внутренний temp yt-dlp - строго на диск хранения.
        "paths": {"home": str(temp_dir), "temp": str(temp_dir)},
        "merge_output_format": "mp4",
        "ffmpeg_location": str(ffmpeg_location),
        "concurrent_fragment_downloads": 4,
    })
    if options.get("proxy"):
        log(f"Прокси: {options['proxy']}")
    log(f"Скачивание: {url}")

    if runtime.is_frozen():
        ytdlp_exe = _require_ytdlp_exe()

        def _frozen_attempt(opts_run: dict) -> Path:
            last_error: Exception | None = None
            attempts = (None,) if (opts_run.get("extractor_args") or {}).get("youtube") else _CLIENT_ATTEMPTS
            for round_no in range(2):
                for clients in attempts:
                    if cancel_event is not None and cancel_event.is_set():
                        raise DownloadCancelled("Скачивание отменено пользователем")
                    cli_args = _build_cli_args(opts_run, clients=clients) + [
                        "--newline", "--progress", "--print", "after_move:filepath", url,
                    ]
                    try:
                        out = _run_ytdlp_cli(
                            ytdlp_exe, cli_args, cancel_event=cancel_event,
                            progress=progress, status_cb=status_cb, label="Скачивание:",
                        )
                        for line in reversed(out.splitlines()):
                            cand = Path(line.strip())
                            if cand.is_file():
                                return cand
                        files = [p for p in temp_dir.glob("*") if p.is_file() and p.suffix not in (".part", ".ytdl")]
                        if files:
                            return max(files, key=lambda p: p.stat().st_mtime)
                        raise RuntimeError("yt-dlp.exe завершился, но файл видео не найден")
                    except DownloadCancelled:
                        raise
                    except Exception as exc:
                        last_error = exc
                        message = str(exc)
                        if _is_bot_check_error(message):
                            raise YouTubeBotCheckError(message) from exc
                        if not _is_network_error(message):
                            raise
                        label = ",".join(clients["player_client"]) if clients else "default"
                        log(f"Сетевой сбой (клиент {label}): {message[:140]}")
                        if round_no == 0:
                            log("Пробую другой клиент YouTube…")
                        time.sleep(2.0)
            raise RuntimeError(
                "YouTube оборвал соединение (SSL/сеть) во всех попытках. Последняя ошибка: "
                + str(last_error)[:300]
            )

        return _run_with_youtube_bypass(url, options, _frozen_attempt, log, cancel_event=cancel_event)

    import yt_dlp

    # При работе через Python API yt-dlp проверяет наличие ffmpeg для
    # фрагментов/слияния только по PATH, игнорируя ffmpeg_location
    # (FFmpegFD.available создаёт FFmpegPostProcessor без параметров).
    last_emit = {"t": 0.0}

    def hook(d: dict) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelled("Скачивание отменено пользователем")
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            if total and progress:
                progress(min(d.get("downloaded_bytes", 0) / total, 1.0))
            if status_cb:
                now = time.monotonic()
                if now - last_emit["t"] >= 0.35:
                    last_emit["t"] = now
                    msg, frac = _format_dl_status("Скачивание:", d)
                    status_cb(msg, frac)
        elif d["status"] == "finished":
            log("Скачивание завершено, объединение потоков…")
            if status_cb:
                status_cb("Объединение видео и аудио…", 1.0)

    options["progress_hooks"] = [hook]

    def _py_attempt(opts_run: dict) -> Path:
        last_error: Exception | None = None
        attempts = (None,) if (opts_run.get("extractor_args") or {}).get("youtube") else _CLIENT_ATTEMPTS
        for round_no in range(2):
            for clients in attempts:
                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCancelled("Скачивание отменено пользователем")
                opts = dict(opts_run)
                if clients:
                    opts["extractor_args"] = {"youtube": clients}
                try:
                    with yt_dlp.YoutubeDL(opts) as ydl:
                        info = ydl.extract_info(url, download=True)
                    downloads = info.get("requested_downloads") or []
                    if downloads and downloads[0].get("filepath"):
                        return Path(downloads[0]["filepath"])
                    return Path(ydl.prepare_filename(info))
                except DownloadCancelled:
                    raise
                except Exception as exc:
                    last_error = exc
                    message = str(exc)
                    if _is_bot_check_error(message):
                        raise YouTubeBotCheckError(message) from exc
                    if not _is_network_error(message):
                        raise
                    label = ",".join(clients["player_client"]) if clients else "default"
                    log(f"Сетевой сбой (клиент {label}): {message[:140]}")
                    if round_no == 0:
                        log("Пробую другой клиент YouTube…")
                    time.sleep(2.0)
        raise RuntimeError(
            "YouTube оборвал соединение (SSL/сеть) во всех попытках. "
            "Часто это VPN или провайдер: попробуйте ещё раз, другую сеть "
            "или пустите YouTube мимо VPN. Последняя ошибка: "
            + str(last_error)[:300]
        )

    return _run_with_youtube_bypass(url, options, _py_attempt, log, cancel_event=cancel_event)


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
        if progress and total:
            progress(min(pct, 1.0))
        if status_cb and (now - timings.get("last_emit", 0.0) >= 0.35):
            timings["last_emit"] = now
            msg, frac = _format_dl_status(label, d)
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
        "concurrent_fragment_downloads": 4,
    })
    if options.get("proxy"):
        log(f"Прокси: {options['proxy']}")
    return options


def _extract_with_retries(url: str, options: dict, log, cancel_event, progress=None,
                          status_cb=None, label: str = "Загрузка:",
                          section_range: tuple[float, float] | None = None):
    """Перебор клиентов + переподключение при зависании скорости + автообход YouTube."""
    if runtime.is_frozen():
        ytdlp_exe = _require_ytdlp_exe()

        def _frozen_extract(opts_run: dict):
            last_error: Exception | None = None
            attempts = (None,) if (opts_run.get("extractor_args") or {}).get("youtube") else _CLIENT_ATTEMPTS
            for _round in range(2):
                for clients in attempts:
                    if cancel_event is not None and cancel_event.is_set():
                        raise DownloadCancelled("Скачивание отменено пользователем")
                    cli_args = _build_cli_args(opts_run, clients=clients)
                    if section_range is not None:
                        s0, s1 = section_range
                        cli_args += ["--download-sections", f"*{s0:.3f}-{s1:.3f}", "--force-keyframes-at-cuts"]
                    cli_args += ["--newline", "--progress", url]
                    try:
                        _run_ytdlp_cli(
                            ytdlp_exe, cli_args, cancel_event=cancel_event,
                            progress=progress, status_cb=status_cb, label=label,
                        )
                        return {}
                    except DownloadCancelled:
                        raise
                    except Exception as exc:
                        last_error = exc
                        message = str(exc)
                        if _is_bot_check_error(message):
                            raise YouTubeBotCheckError(message) from exc
                        if not _is_network_error(message):
                            raise
                        cl_label = ",".join(clients["player_client"]) if clients else "default"
                        log(f"Сетевой сбой (клиент {cl_label}): {message[:140]}")
                        time.sleep(2.0)
            raise RuntimeError(
                "Загрузка не удалась во всех попытках (сеть/VPN). Последняя ошибка: "
                + str(last_error)[:300]
            )

        return _run_with_youtube_bypass(url, options, _frozen_extract, log, cancel_event=cancel_event)

    import yt_dlp

    def _py_extract(opts_run: dict):
        last_error: Exception | None = None
        attempts = (None,) if (opts_run.get("extractor_args") or {}).get("youtube") else _CLIENT_ATTEMPTS
        for _round in range(2):
            for clients in attempts:
                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCancelled("Скачивание отменено пользователем")
                timings = {"slow_since": None, "last_emit": 0.0}
                opts = dict(opts_run)
                opts["progress_hooks"] = [_make_hook(progress, cancel_event, timings, status_cb=status_cb, label=label)]
                if clients:
                    opts["extractor_args"] = {"youtube": clients}
                try:
                    with yt_dlp.YoutubeDL(opts) as ydl:
                        return ydl.extract_info(url, download=True)
                except DownloadCancelled:
                    raise
                except StalledDownload as exc:
                    last_error = exc
                    log(f"Загрузка зависла: {exc}. Переподключаюсь…")
                    time.sleep(2.0)
                except Exception as exc:
                    last_error = exc
                    message = str(exc)
                    if _is_bot_check_error(message):
                        raise YouTubeBotCheckError(message) from exc
                    if not _is_network_error(message):
                        raise
                    cl_label = ",".join(clients["player_client"]) if clients else "default"
                    log(f"Сетевой сбой (клиент {cl_label}): {message[:140]}")
                    time.sleep(2.0)
        raise RuntimeError(
            "Загрузка не удалась во всех попытках (сеть/VPN). Последняя ошибка: "
            + str(last_error)[:300]
        )

    return _run_with_youtube_bypass(url, options, _py_extract, log, cancel_event=cancel_event)


def download_audio(
    url: str,
    temp_dir: Path,
    ffmpeg_location: Path,
    progress: Callable[[float], None] | None = None,
    log: Callable[[str], None] | None = None,
    cancel_event=None,
    status_cb: Callable[[str, float | None], None] | None = None,
) -> Path:
    """Шаг 1 экономного режима: только аудиодорожка для Whisper и скоринга."""
    temp_dir.mkdir(parents=True, exist_ok=True)
    log = log or (lambda _msg: None)
    options = _base_options(ffmpeg_location, str(temp_dir / "audio.%(ext)s"), log)
    options["format"] = "ba[abr<=64]/ba[abr<=96]/ba/b[height<=360]/b"
    log(f"Скачивание только аудио (экономный режим): {url}")
    _extract_with_retries(url, options, log, cancel_event, progress, status_cb=status_cb, label="Аудио:")
    candidates = [p for p in temp_dir.glob("audio.*")
                  if p.suffix not in (".part", ".ytdl")]
    if not candidates:
        raise RuntimeError("Не удалось скачать аудио стрима.")
    return max(candidates, key=lambda p: p.stat().st_size)


def _cut_direct_section(url: str, out_path: Path, start: float, end: float,
                        ffmpeg_location: Path) -> None:
    """Прямая ссылка на файл: режем ffmpeg с перекодированием (точный стык)."""
    from utils.system_check import run_hidden

    duration = max(0.5, end - start)
    proxy = _system_proxy()
    cmd = [_ffmpeg_bin(ffmpeg_location), "-y", "-v", "error", "-rw_timeout", "30000000"]
    if proxy and url.lower().startswith(("http://", "https://")):
        cmd += ["-http_proxy", proxy]
    cmd += [
        "-ss", f"{start:.3f}", "-t", f"{duration:.3f}", "-i", url,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(out_path),
    ]
    proc = run_hidden(cmd, capture_output=True, text=True, timeout=max(120.0, duration * 6))
    if proc.returncode != 0 or not out_path.exists() or out_path.stat().st_size < 10000:
        raise RuntimeError("Не удалось вырезать фрагмент: " + (proc.stderr or "")[-300:])


def download_sections(
    url: str,
    temp_dir: Path,
    ffmpeg_location: Path,
    ranges: list[tuple[float, float]],
    progress: Callable[[float], None] | None = None,
    log: Callable[[str], None] | None = None,
    cancel_event=None,
    status_cb: Callable[[str, float | None], None] | None = None,
) -> list[Path]:
    """Шаг 2 экономного режима: по файлу на клип через download_ranges.

    force_keyframes_at_cuts=True делает стыки точными, поэтому таймкод 0
    каждого файла совпадает с началом запрошенного диапазона.
    """
    temp_dir.mkdir(parents=True, exist_ok=True)
    log = log or (lambda _msg: None)
    direct = bool(re.search(r"\.(mp4|mov|webm|mkv|m4v)(\?|$)", url, re.I))
    paths: list[Path] = []
    for i, (start, end) in enumerate(ranges):
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelled("Скачивание отменено пользователем")
        log(f"Фрагмент {i + 1}/{len(ranges)}: {start:.1f}-{end:.1f} с")
        out_mp4 = temp_dir / f"section_{i:03d}.mp4"
        if direct:
            _cut_direct_section(url, out_mp4, start, end, ffmpeg_location)
            paths.append(out_mp4)
            continue
        options = _base_options(ffmpeg_location, str(temp_dir / f"section_{i:03d}.%(ext)s"), log)
        options["format"] = "bv*[height<=1080]+ba/b[height<=1080]/bv*+ba/b"
        if not runtime.is_frozen():
            from yt_dlp.utils import download_range_func
            options["download_ranges"] = download_range_func(None, [(start, end)])
        options["force_keyframes_at_cuts"] = True
        options["concurrent_fragment_downloads"] = 2

        def frag_progress(f: float, i: int = i) -> None:
            if progress:
                progress((i + f) / len(ranges))

        def frag_status(msg: str, frac: float | None, i: int = i) -> None:
            if status_cb:
                overall = (i + (frac or 0.0)) / len(ranges)
                status_cb(f"Фрагмент {i + 1}/{len(ranges)} · {msg}", overall)

        _extract_with_retries(url, options, log, cancel_event, frag_progress,
                              status_cb=frag_status, label="",
                              section_range=(start, end))
        candidates = [p for p in temp_dir.glob(f"section_{i:03d}.*")
                      if p.suffix not in (".part", ".ytdl")]
        if not candidates:
            raise RuntimeError(f"Не удалось скачать фрагмент {i + 1}.")
        paths.append(max(candidates, key=lambda p: p.stat().st_size))
    return paths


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
            capture_output=True, text=True, timeout=30,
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
    options = build_ytdlp_opts({
        "skip_download": True,
        "ignore_no_formats_error": True,
    })
    last_err = ""

    if runtime.is_frozen():
        from utils.system_check import run_hidden

        ytdlp_exe = _require_ytdlp_exe()

        def _frozen_probe(opts_run: dict):
            nonlocal last_err
            attempts = (None,) if (opts_run.get("extractor_args") or {}).get("youtube") else _CLIENT_ATTEMPTS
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
                msg = (proc.stderr or proc.stdout or "").strip()
                last_err = msg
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
            attempts = (None,) if (opts_run.get("extractor_args") or {}).get("youtube") else _CLIENT_ATTEMPTS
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
                    msg = str(exc)
                    last_err = msg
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
) -> Path:
    """Один кадр в момент t без скачивания всего видео.

    Локальный файл - ffmpeg -ss; ссылка - прямой URL подходящего формата
    (с куками и JS-рантаймом из build_ytdlp_opts). При отсутствии потока
    пробует 1-сек фрагмент или превью, а при антиботе YouTube сообщает об этом.
    """
    from utils.system_check import run_hidden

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

    proxy = _system_proxy()
    for tt in dict.fromkeys([max(0.0, t), 10.0]):
        if is_url:
            direct_url = probe["url"] if probe else None
            headers = probe["headers"] if probe else ""
            if not direct_url:
                break
            cmd = [ffmpeg, "-y", "-v", "error"]
            if proxy:
                cmd += ["-http_proxy", proxy]
            cmd += ["-ss", f"{tt:.3f}"]
            if headers:
                cmd += ["-headers", headers]
            cmd += ["-i", direct_url, "-frames:v", "1", str(out_png)]
        else:
            cmd = [ffmpeg, "-y", "-v", "error", "-ss", f"{tt:.3f}",
                   "-i", src, "-frames:v", "1", str(out_png)]
        proc = run_hidden(cmd, capture_output=True, text=True, timeout=120)
        if proc.returncode == 0 and out_png.exists() and out_png.stat().st_size > 0:
            return out_png
        last_err = (proc.stderr or "")[-300:]

    if is_url:
        try:
            sections = download_sections(src, out_png.parent, ffmpeg_location,
                                         [(10.0, 11.0)], log=log)
            proc = run_hidden([ffmpeg, "-y", "-v", "error", "-i", str(sections[0]),
                               "-frames:v", "1", str(out_png)],
                              capture_output=True, text=True, timeout=120)
            if proc.returncode == 0 and out_png.exists() and out_png.stat().st_size > 0:
                return out_png
            last_err = (proc.stderr or "")[-300:]
        except YouTubeBotCheckError:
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
