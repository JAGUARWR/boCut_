"""Удалённые правила runtime_rules.json для обновления параметров yt-dlp без пересборки .exe."""
from __future__ import annotations

import copy
import json
import time
import urllib.request
from pathlib import Path
from typing import Any

from core import network, runtime

REMOTE_RULES_URL = "https://raw.githubusercontent.com/JAGUARWR/boCut_/main/runtime_rules.json"
CACHE_TTL_SECONDS = 6 * 3600

DEFAULT_RULES: dict[str, Any] = {
    "schema_version": 1,
    "ytdlp": {
        "youtube_player_clients": ["android", "tv", "web"],
        "twitch_m3u8_downloader": "native",
        "extra_args": [],
        "force_ipv4_on_dns_error": True,
    },
    "notice": "",
}

_FORBIDDEN_FLAGS = frozenset({
    "--exec",
    "--exec-before-download",
    "-o",
    "--output",
    "-p",
    "--paths",
    "--config-location",
    "--config-locations",
    "--plugin-dirs",
    "--plugin-dir",
    "--ffmpeg-location",
    "--cookies",
    "--netrc-location",
    "--cache-dir",
    "--download-archive",
    "--print-to-file",
})
# Флаги, после которых идут два значения (TEMPLATE и FILE/путь).
_TWO_ARG_FLAGS = frozenset({"--print-to-file"})

_mem_cache: dict[str, Any] | None = None
_mem_cache_ts: float = 0.0
_mem_source: str = "default"


def _cache_file_path() -> Path:
    return runtime.user_data_dir() / "runtime_rules.cache.json"


def sanitize_extra_args(raw_args: Any) -> list[str]:
    """Фильтрует опасные или ломающие пути флаги из extra_args."""
    if not isinstance(raw_args, list):
        return []
    cleaned: list[str] = []
    skip_next = 0
    for item in raw_args:
        if skip_next:
            skip_next -= 1
            continue
        if not isinstance(item, str):
            continue
        tok = item.strip()
        if not tok:
            continue
        low = tok.lower()
        flag_part = low.split("=", 1)[0]
        if flag_part in _FORBIDDEN_FLAGS:
            if "=" not in tok:
                skip_next = 2 if flag_part in _TWO_ARG_FLAGS else 1
            continue
        if tok.startswith("-P") and len(tok) > 2:
            continue
        cleaned.append(tok)
    return cleaned


def _validate_rules(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    try:
        schema_version = int(raw.get("schema_version") or 0)
    except (TypeError, ValueError):
        return None
    if schema_version != 1:
        return None
    yt_raw = raw.get("ytdlp")
    if not isinstance(yt_raw, dict):
        yt_raw = {}

    clients_raw = yt_raw.get("youtube_player_clients")
    if isinstance(clients_raw, list):
        clients = [str(c).strip() for c in clients_raw if isinstance(c, str) and c.strip()]
    else:
        clients = list(DEFAULT_RULES["ytdlp"]["youtube_player_clients"])
    if not clients:
        clients = list(DEFAULT_RULES["ytdlp"]["youtube_player_clients"])

    twitch_dl = str(yt_raw.get("twitch_m3u8_downloader") or "native").strip().lower()
    if twitch_dl not in ("ffmpeg", "native", "auto"):
        twitch_dl = "native"

    extra_args = sanitize_extra_args(yt_raw.get("extra_args"))
    force_ipv4 = bool(
        yt_raw.get("force_ipv4_on_dns_error")
        if "force_ipv4_on_dns_error" in yt_raw
        else True
    )
    notice = str(raw.get("notice") or "").strip()[:400]

    return {
        "schema_version": 1,
        "ytdlp": {
            "youtube_player_clients": clients,
            "twitch_m3u8_downloader": twitch_dl,
            "extra_args": extra_args,
            "force_ipv4_on_dns_error": force_ipv4,
        },
        "notice": notice,
    }


def _load_bundled_rules() -> dict[str, Any]:
    bundled = runtime.app_dir() / "runtime_rules.json"
    if bundled.is_file():
        try:
            parsed = json.loads(bundled.read_text(encoding="utf-8"))
            valid = _validate_rules(parsed)
            if valid is not None:
                return valid
        except Exception:
            pass
    return copy.deepcopy(DEFAULT_RULES)


def _fetch_remote_rules(timeout: float = 3.0) -> dict[str, Any] | None:
    proxy = network.resolve_active_proxy(probe_local=False)
    handler = urllib.request.ProxyHandler({"https": proxy, "http": proxy} if proxy else {})
    opener = urllib.request.build_opener(handler)
    req = urllib.request.Request(
        REMOTE_RULES_URL,
        headers={"User-Agent": f"boCut/{runtime.APP_VERSION}", "Accept": "application/json"},
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            raw_bytes = resp.read(64 * 1024)
        parsed = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        return _validate_rules(parsed)
    except Exception:
        return None


def load_runtime_rules(*, force_refresh: bool = False, timeout: float = 3.0) -> dict[str, Any]:
    """Загружает runtime_rules.json с GitHub (кэш 6 ч) или из локального кэша/дефолта."""
    global _mem_cache, _mem_cache_ts, _mem_source

    now = time.time()
    if not force_refresh and _mem_cache is not None and (now - _mem_cache_ts) < CACHE_TTL_SECONDS:
        return copy.deepcopy(_mem_cache)

    cache_path = _cache_file_path()
    if not force_refresh and cache_path.is_file():
        try:
            payload = json.loads(cache_path.read_text(encoding="utf-8"))
            ts = float(payload.get("_fetched_at") or 0.0)
            valid = _validate_rules(payload.get("rules"))
            if valid is not None and (now - ts) < CACHE_TTL_SECONDS:
                _mem_cache = valid
                _mem_cache_ts = ts
                _mem_source = "cache"
                return copy.deepcopy(valid)
        except Exception:
            pass

    remote = _fetch_remote_rules(timeout=timeout)
    if remote is not None:
        _mem_cache = remote
        _mem_cache_ts = now
        _mem_source = "remote"
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(
                json.dumps({"_fetched_at": now, "rules": remote}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass
        return copy.deepcopy(remote)

    if cache_path.is_file():
        try:
            payload = json.loads(cache_path.read_text(encoding="utf-8"))
            valid = _validate_rules(payload.get("rules"))
            if valid is not None:
                _mem_cache = valid
                _mem_cache_ts = now
                _mem_source = "stale_cache"
                return copy.deepcopy(valid)
        except Exception:
            pass

    fallback = _load_bundled_rules()
    _mem_cache = fallback
    _mem_cache_ts = now
    _mem_source = "default"
    return copy.deepcopy(fallback)


def get_rules_status() -> dict[str, Any]:
    rules = load_runtime_rules(force_refresh=False)
    return {
        "source": _mem_source,
        "fetched_at": _mem_cache_ts,
        "notice": rules.get("notice") or "",
        "ytdlp": rules.get("ytdlp") or {},
    }
