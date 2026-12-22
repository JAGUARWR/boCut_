"""Отслеживание YouTube/Twitch стримеров и автоматическая постановка новых VOD в очередь."""
from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

import httpx

from core import downloader, network, paths, runtime
from studio.server.config_bridge import default_studio_config
from studio.server.db import StudioDB
from studio.server.jobs import JobManager, sanitize_diagnostic_text

log = logging.getLogger("studio.streamers")

_ATOM_NS = "{http://www.w3.org/2005/Atom}"
_YT_NS = "{http://www.youtube.com/xml/schemas/2015}"
_MEDIA_NS = "{http://search.yahoo.com/mrss/}"

_CHANNEL_ID_PATH_RE = re.compile(r"/channel/(UC[A-Za-z0-9_-]{10,})")
_YT_META_CHANNEL_RE = re.compile(
    r'(?:itemprop=["\']channelId["\']\s+content=|["\']channelId["\']\s*:\s*|["\']externalId["\']\s*:\s*|channel_id=)["\']?(UC[A-Za-z0-9_-]{10,})["\']?',
    re.IGNORECASE,
)
_OG_TITLE_RE = re.compile(
    r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']',
    re.IGNORECASE,
)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def detect_platform(url: str) -> str:
    raw = (url or "").strip()
    parsed = urlparse(raw if "://" in raw else "//" + raw)
    host = (parsed.hostname or "").rstrip(".").lower()
    if parsed.scheme in ("", "http", "https") and parsed.username is None and "\\" not in raw:
        if host == "twitch.tv" or host.endswith(".twitch.tv"):
            return "twitch"
        if host in ("youtube.com", "youtu.be") or host.endswith((".youtube.com", ".youtu.be")):
            return "youtube"
    raise ValueError("Поддерживаются только ссылки на каналы YouTube и Twitch")


def _default_http_client() -> httpx.Client:
    proxy = downloader._system_proxy()
    return httpx.Client(
        timeout=httpx.Timeout(connect=15.0, read=25.0, write=15.0, pool=15.0),
        proxy=proxy,
        follow_redirects=True,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
        },
    )


def resolve_youtube_channel(
    url: str,
    client_factory: Callable[[], httpx.Client] | None = None,
) -> tuple[str, str]:
    """Возвращает `(channel_id, detected_name)` для YouTube URL канала."""
    clean_url = (url or "").strip()
    m_path = _CHANNEL_ID_PATH_RE.search(clean_url)
    if m_path:
        return m_path.group(1), ""

    factory = client_factory or _default_http_client
    with factory() as client:
        resp = client.get(clean_url)
        if resp.status_code >= 400:
            raise RuntimeError(f"YouTube вернул HTTP {resp.status_code} при поиске канала")
        html = resp.text

    m_cid = _YT_META_CHANNEL_RE.search(html)
    if not m_cid:
        raise ValueError(
            "Не удалось определить YouTube channel_id (UC...) по ссылке канала. "
            "Проверьте ссылку или вставьте URL вида https://www.youtube.com/channel/UC..."
        )
    cid = m_cid.group(1)
    m_title = _OG_TITLE_RE.search(html)
    name = m_title.group(1).strip() if m_title else ""
    return cid, name


def parse_youtube_rss(xml_text: str) -> dict[str, str] | None:
    """Разбирает Atom RSS YouTube-канала и возвращает последний VOD/ролик."""
    root = ET.fromstring(xml_text)
    feed_author_el = root.find(f"{_ATOM_NS}title")
    feed_author = (feed_author_el.text or "").strip() if feed_author_el is not None else ""

    for entry in root.findall(f"{_ATOM_NS}entry"):
        vid_el = entry.find(f"{_YT_NS}videoId")
        vid = (vid_el.text or "").strip() if vid_el is not None else ""
        if not vid:
            id_el = entry.find(f"{_ATOM_NS}id")
            raw_id = (id_el.text or "").strip() if id_el is not None else ""
            if raw_id.startswith("yt:video:"):
                vid = raw_id.split("yt:video:", 1)[1].strip()
        if not vid:
            continue

        link_href = ""
        for ln in entry.findall(f"{_ATOM_NS}link"):
            rel = ln.attrib.get("rel", "alternate")
            if rel == "alternate" and ln.attrib.get("href"):
                link_href = ln.attrib["href"].strip()
                break
        if "/shorts/" in link_href.lower():
            continue

        live_el = entry.find(f"{_YT_NS}liveBroadcastContent")
        if live_el is not None and (live_el.text or "").strip().lower() in ("live", "upcoming"):
            continue

        title_el = entry.find(f"{_ATOM_NS}title")
        title = (title_el.text or "").strip() if title_el is not None else f"YouTube {vid}"
        pub_el = entry.find(f"{_ATOM_NS}published")
        published = (pub_el.text or "").strip() if pub_el is not None else ""
        url = link_href or f"https://www.youtube.com/watch?v={vid}"
        return {
            "vod_id": vid,
            "title": title,
            "url": url,
            "published_at": published,
            "channel_title": feed_author,
        }
    return None


def fetch_youtube_latest_vod(
    channel_id: str,
    client_factory: Callable[[], httpx.Client] | None = None,
) -> dict[str, str] | None:
    if not channel_id:
        raise ValueError("Пустой channel_id для YouTube")
    feed_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
    factory = client_factory or _default_http_client
    with factory() as client:
        resp = client.get(feed_url)
        if resp.status_code >= 400:
            raise RuntimeError(f"YouTube RSS вернул HTTP {resp.status_code}")
        return parse_youtube_rss(resp.text)


def _normalize_twitch_videos_url(channel_url: str) -> str:
    clean = (channel_url or "").strip().rstrip("/")
    parsed = urlparse(clean)
    parts = [p for p in parsed.path.split("/") if p]
    if parts:
        return f"https://www.twitch.tv/{parts[0]}/videos"
    return f"{clean}/videos"


def _extract_twitch_name(channel_url: str) -> str:
    parsed = urlparse((channel_url or "").strip())
    parts = [p for p in parsed.path.split("/") if p]
    return parts[0] if parts else "Twitch"


_TWITCH_NET_MARKERS = (
    "connectionreseterror",
    "10054",
    "unable to download json metadata",
    "httpsconnectionpool",
    "remotedisconnected",
    "timed out",
    "connection aborted",
)


def _is_twitch_network_error(err_text: str) -> bool:
    low = (err_text or "").lower()
    return any(m in low for m in _TWITCH_NET_MARKERS)


def fetch_twitch_latest_vod(
    channel_url: str,
    subprocess_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, str] | None:
    videos_url = _normalize_twitch_videos_url(channel_url)
    proxy = network.resolve_active_proxy(probe_local=True)
    common_args = [
        "--force-ipv4",
        "--flat-playlist",
        "--playlist-end", "5",
        "-J",
        "--no-warnings",
        videos_url,
    ]
    if proxy:
        common_args = ["--proxy", proxy, *common_args]

    if runtime.is_frozen():
        exe = runtime.find_ytdlp()
        if not exe:
            raise RuntimeError("yt-dlp.exe не найден для проверки Twitch VOD")
        cmd = [exe, *common_args]
    else:
        exe = runtime.find_ytdlp()
        if exe:
            cmd = [exe, *common_args]
        else:
            cmd = [sys.executable, "-m", "yt_dlp", *common_args]

    proc = None
    err_decoded = ""
    for attempt in range(2):
        if subprocess_runner is not None:
            proc = subprocess_runner(cmd)
        else:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=False,
                timeout=45,
                env=runtime.clean_subprocess_env(keep_proxy_env=True),
                **runtime.subprocess_hidden_kwargs(),
            )
        if proc.returncode == 0:
            break
        err_decoded = downloader.decode_subprocess_bytes(proc.stderr or proc.stdout or b"")
        if attempt == 0 and _is_twitch_network_error(err_decoded):
            time.sleep(2.0)
            continue
        break

    assert proc is not None
    if proc.returncode != 0:
        if _is_twitch_network_error(err_decoded):
            raise RuntimeError("Нет связи с Twitch (обрыв сети / DPI) — включите VPN или нажмите «Починить»")
        raise RuntimeError(f"yt-dlp Twitch error: {err_decoded[-300:]}")

    stdout_text = downloader.decode_subprocess_bytes(proc.stdout or b"")
    data = json.loads(stdout_text or "{}")
    entries = data.get("entries")
    if entries is None:
        entries = [data] if data.get("id") else []

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if entry.get("is_live") is True:
            continue
        live_status = str(entry.get("live_status") or "").strip().lower()
        if live_status in ("is_live", "live", "is_upcoming", "post_live"):
            continue
        vod_id = str(entry.get("id") or "").strip()
        if not vod_id:
            continue
        vod_url = str(entry.get("webpage_url") or entry.get("url") or "").strip()
        if not vod_url.startswith(("http://", "https://")):
            clean_id = vod_id.lstrip("v")
            vod_url = f"https://www.twitch.tv/videos/{clean_id}"
        title = str(entry.get("title") or f"Twitch VOD {vod_id}").strip()
        return {
            "vod_id": vod_id,
            "title": title,
            "url": vod_url,
            "published_at": str(entry.get("timestamp") or entry.get("upload_date") or ""),
            "channel_title": str(data.get("uploader") or data.get("channel") or ""),
        }
    return None


LIVE_CHECK_TIMEOUT_SEC = 15.0


def _ytdlp_prefix() -> list[str]:
    exe = runtime.find_ytdlp()
    if exe:
        return [str(exe)]
    if runtime.is_frozen():
        raise RuntimeError("yt-dlp.exe не найден для проверки прямого эфира")
    return [sys.executable, "-m", "yt_dlp"]


def _live_check_extra_args() -> list[str]:
    args = [
        "--dump-single-json",
        "--no-playlist",
        "--skip-download",
        "--no-warnings",
        "--force-ipv4",
        "--socket-timeout", str(int(LIVE_CHECK_TIMEOUT_SEC)),
        "--retries", "1",
    ]
    try:
        proxy = network.resolve_active_proxy(probe_local=True)
    except Exception:
        proxy = None
    if proxy:
        args += ["--proxy", str(proxy)]
    try:
        opts = downloader.build_ytdlp_opts()
    except Exception:
        opts = {}
    cookiefile = opts.get("cookiefile")
    cookies_browser = opts.get("cookiesfrombrowser")
    if cookiefile:
        args += ["--cookies", str(cookiefile)]
    elif cookies_browser:
        browser = cookies_browser[0] if isinstance(cookies_browser, (tuple, list)) else cookies_browser
        if browser:
            args += ["--cookies-from-browser", str(browser)]
    return args


def _empty_live_info() -> dict[str, str]:
    return {
        "is_live": False,
        "live_title": "",
        "live_url": "",
        "live_id": "",
        "started_at": "",
    }


def _parse_live_info(data: Any, fallback_url: str) -> dict[str, Any]:
    if isinstance(data, list):
        candidates = [item for item in data if isinstance(item, dict)]
    elif isinstance(data, dict):
        candidates = [data]
        entries = data.get("entries")
        if isinstance(entries, list):
            candidates.extend(item for item in entries if isinstance(item, dict))
    else:
        candidates = []
    for info in candidates:
        status = str(info.get("live_status") or "").strip().lower()
        is_live = bool(info.get("is_live")) or status in ("is_live", "live")
        if not is_live:
            continue
        title = str(info.get("title") or "Прямой эфир").strip()
        url = str(
            info.get("webpage_url") or info.get("original_url") or fallback_url or ""
        ).strip()
        live_id = str(info.get("id") or info.get("display_id") or "").strip()
        started_at = str(
            info.get("release_timestamp")
            or info.get("timestamp")
            or info.get("start_time")
            or info.get("release_date")
            or ""
        ).strip()
        return {
            "is_live": True,
            "live_title": title,
            "live_url": url,
            "live_id": live_id,
            "started_at": started_at,
        }
    return _empty_live_info()


def _run_live_ytdlp_probe(
    target_url: str,
    *,
    subprocess_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    cmd = [*_ytdlp_prefix(), *_live_check_extra_args(), target_url]
    if subprocess_runner is not None:
        proc = subprocess_runner(cmd)
    else:
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=False,
                timeout=LIVE_CHECK_TIMEOUT_SEC + 5.0,
                env=runtime.clean_subprocess_env(keep_proxy_env=True),
                **runtime.subprocess_hidden_kwargs(),
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("Проверка эфира: yt-dlp не ответил вовремя") from exc
    rc = int(getattr(proc, "returncode", 1) or 0)
    out_raw = getattr(proc, "stdout", b"") or b""
    err_raw = getattr(proc, "stderr", b"") or b""
    out_text = out_raw if isinstance(out_raw, str) else downloader.decode_subprocess_bytes(out_raw)
    if rc != 0:
        err_text = err_raw if isinstance(err_raw, str) else downloader.decode_subprocess_bytes(err_raw)
        raise RuntimeError(f"Проверка эфира недоступна: {(err_text or out_text or f'код {rc}')[-260:]}")
    try:
        data = json.loads(out_text or "{}")
    except ValueError:
        return _empty_live_info()
    return _parse_live_info(data, target_url)


def _twitch_channel_url(channel_url: str) -> str:
    clean = (channel_url or "").strip().rstrip("/")
    parsed = urlparse(clean)
    parts = [p for p in parsed.path.split("/") if p]
    if parts and parts[0].lower() not in ("videos", "directory", "search"):
        return f"https://www.twitch.tv/{parts[0]}"
    return clean


def _youtube_live_url(channel_url: str) -> str:
    clean = (channel_url or "").strip()
    if not clean:
        return clean
    parsed = urlparse(clean)
    path = parsed.path.rstrip("/")
    if path.lower().endswith("/live"):
        return clean.split("?", 1)[0].split("#", 1)[0]
    return f"{parsed.scheme or 'https'}://{parsed.netloc}{path}/live"


def fetch_twitch_live_status(
    channel_url: str,
    *,
    subprocess_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    target = _twitch_channel_url(channel_url)
    return _run_live_ytdlp_probe(target, subprocess_runner=subprocess_runner)


def _fetch_youtube_live_http(
    live_url: str,
    client_factory: Callable[[], httpx.Client],
) -> dict[str, Any]:
    with client_factory() as client:
        resp = client.get(live_url)
    if resp.status_code == 404:
        return _empty_live_info()
    if resp.status_code >= 400:
        raise RuntimeError(f"YouTube вернул HTTP {resp.status_code} при проверке эфира")
    html = resp.text or ""
    low = html.lower()
    if not any(
        marker in low
        for marker in (
            '"islive":true',
            '"livebroadcastcontent":"live"',
            '"livestatus":"is_live"',
            '"hlsmanifesturl"',
            '"dashmanifesturl"',
        )
    ):
        return _empty_live_info()
    title = ""
    m_title = re.search(
        r'<meta[^>]+(?:property|name)=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']'
        r'|<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']og:title["\']',
        html,
        re.IGNORECASE,
    )
    if m_title:
        title = (m_title.group(1) or m_title.group(2) or "").strip()
    if title.lower().endswith(" - youtube"):
        title = title[:-10].strip()
    m_vid = re.search(r'"videoId"\s*:\s*"([A-Za-z0-9_-]{6,})"', html)
    return {
        "is_live": True,
        "live_title": title or "Прямой эфир YouTube",
        "live_url": live_url,
        "live_id": m_vid.group(1) if m_vid else "",
        "started_at": "",
    }


def fetch_youtube_live_status(
    channel_url: str,
    *,
    client_factory: Callable[[], httpx.Client] | None = None,
    subprocess_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    live_url = _youtube_live_url(channel_url)
    if subprocess_runner is None and client_factory is not None:
        return _fetch_youtube_live_http(live_url, client_factory)
    return _run_live_ytdlp_probe(live_url, subprocess_runner=subprocess_runner)


def fetch_streamer_live_status(
    streamer: dict[str, Any],
    *,
    client_factory: Callable[[], httpx.Client] | None = None,
    subprocess_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    platform = str(streamer.get("platform") or "").lower()
    url = str(streamer.get("url") or "").strip()
    if platform == "twitch":
        return fetch_twitch_live_status(url, subprocess_runner=subprocess_runner)
    if platform == "youtube":
        return fetch_youtube_live_status(
            url, client_factory=client_factory, subprocess_runner=subprocess_runner
        )
    return _empty_live_info()


def create_streamer_entry(
    db: StudioDB,
    url: str,
    name: str = "",
    auto_start: bool = False,
    check_interval_min: int = 30,
    preset: dict[str, Any] | None = None,
    client_factory: Callable[[], httpx.Client] | None = None,
    *,
    live_capture_minutes: int = 10,
    notify_live: bool = True,
    auto_capture_live: bool = False,
    enabled: bool = True,
) -> dict:
    clean_url = (url or "").strip()
    if not clean_url:
        raise ValueError("Укажите ссылку на канал стримера")
    platform = detect_platform(clean_url)
    channel_id = ""
    detected_name = ""

    if platform == "youtube":
        channel_id, detected_name = resolve_youtube_channel(
            clean_url, client_factory=client_factory
        )
    else:
        detected_name = _extract_twitch_name(clean_url)

    final_name = (name or "").strip() or detected_name or clean_url
    return db.create_streamer(
        name=final_name,
        url=clean_url,
        platform=platform,
        channel_id=channel_id,
        auto_start=bool(auto_start),
        check_interval_min=max(1, int(check_interval_min or 30)),
        preset=preset or {},
        enabled=bool(enabled),
        live_capture_minutes=max(5, min(60, int(live_capture_minutes or 10))),
        notify_live=bool(notify_live),
        auto_capture_live=bool(auto_capture_live),
    )


def enqueue_streamer_vod(
    db: StudioDB,
    jobs: JobManager,
    streamer: dict,
    vod_url: str | None = None,
    vod_title: str | None = None,
    vod_id: str | None = None,
) -> dict:
    """Создаёт проект в StudioDB из пресета стримера и ставит в единую очередь JobManager."""
    src = (vod_url or streamer.get("last_vod_url") or "").strip()
    if not src:
        raise ValueError("У стримера пока нет сохранённой ссылки на VOD")
    problems = paths.check_free_space()
    if problems:
        raise RuntimeError("; ".join(problems))

    cfg = dict(default_studio_config())
    preset = streamer.get("preset") or {}
    has_mode = isinstance(preset, dict) and bool(preset.get("source_mode"))
    if isinstance(preset, dict):
        cfg.update(preset)
    if streamer.get("platform") == "twitch" and not has_mode:
        cfg["source_mode"] = "stream_vod"
    source_mode = str(cfg.get("source_mode") or "video")

    raw_vod_title = (vod_title or streamer.get("last_vod_title") or src).strip()
    streamer_name = str(streamer.get("name") or "").strip()
    combined = f"{streamer_name} — {raw_vod_title}" if streamer_name else raw_vod_title
    desired_title = paths.sanitize_windows_name(combined, max_len=65)
    existing_titles = [p.get("title", "") for p in db.list_projects()]
    unique_title = paths.unique_project_name(desired_title, existing_titles, max_len=65)
    proj_dir = paths.allocate_project_dir(unique_title)

    project = db.create_project(
        title=unique_title[:120],
        source_url_or_path=src,
        source_mode=source_mode,
        config=cfg,
        output_dir=str(proj_dir),
    )
    jobs.enqueue_project(project["id"])

    update_fields: dict[str, Any] = {"new_vod_found": False}
    if vod_id:
        update_fields["last_vod_id"] = vod_id
    if vod_title:
        update_fields["last_vod_title"] = vod_title
    if vod_url:
        update_fields["last_vod_url"] = vod_url
    db.update_streamer(streamer["id"], **update_fields)
    return project


def _live_session_key(info: dict[str, Any]) -> str:
    return str(info.get("live_id") or info.get("started_at") or "").strip()


# Сериализуем ручную и фоновую проверку одного канала в рамках Studio.
_CHECK_LOCKS = tuple(threading.Lock() for _ in range(32))


class _PollStopped(Exception):
    pass


def check_streamer(
    db: StudioDB,
    jobs: JobManager | None,
    streamer_id: str,
    *,
    client_factory: Callable[[], httpx.Client] | None = None,
    subprocess_runner: Callable[..., subprocess.CompletedProcess] | None = None,
    live_capture=None,
    notify_live_cb: Callable[[dict[str, Any]], None] | None = None,
    stop_event: threading.Event | None = None,
) -> dict[str, Any]:
    with _CHECK_LOCKS[hash(streamer_id) % len(_CHECK_LOCKS)]:
        return _check_streamer_locked(
            db, jobs, streamer_id, client_factory=client_factory, subprocess_runner=subprocess_runner,
            live_capture=live_capture, notify_live_cb=notify_live_cb, stop_event=stop_event,
        )


def _check_streamer_locked(
    db: StudioDB,
    jobs: JobManager | None,
    streamer_id: str,
    *,
    client_factory: Callable[[], httpx.Client] | None = None,
    subprocess_runner: Callable[..., subprocess.CompletedProcess] | None = None,
    live_capture=None,
    notify_live_cb: Callable[[dict[str, Any]], None] | None = None,
    stop_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Проверяет прямой эфир и последний VOD; live- и VOD-ошибки изолированы."""
    def check_stop() -> None:
        if stop_event is not None and stop_event.is_set():
            raise _PollStopped

    check_stop()
    st = db.get_streamer(streamer_id)
    if not st:
        raise KeyError("Стример не найден")

    now = _now_iso()
    was_live = bool(st.get("is_live"))
    prev_live_key = str(st.get("live_stream_id") or st.get("live_started_at") or "").strip()
    live_info = _empty_live_info()
    live_error = ""
    try:
        live_info = fetch_streamer_live_status(
            st,
            client_factory=client_factory,
            subprocess_runner=subprocess_runner,
        )
    except Exception as exc:
        live_error = sanitize_diagnostic_text(str(exc))[:300]
        log.debug("Проверка эфира %s не удалась: %s", st.get("name"), live_error)

    check_stop()
    live_fields: dict[str, Any] = {"live_checked_at": now}
    live_event = False
    if not live_error:
        is_live = bool(live_info.get("is_live"))
        if is_live:
            live_id = str(live_info.get("live_id") or "").strip()
            started_at = str(live_info.get("started_at") or "").strip()
            live_fields.update(
                {
                    "is_live": True,
                    "live_title": str(live_info.get("live_title") or "Прямой эфир")[:240],
                    "live_url": str(live_info.get("live_url") or st.get("url") or ""),
                    "live_stream_id": live_id,
                    "live_started_at": started_at,
                }
            )
            current_key = live_id or started_at
            live_event = (not was_live) or (
                bool(current_key) and current_key != prev_live_key
            )
        else:
            live_fields.update(
                {
                    "is_live": False,
                    "live_title": "",
                    "live_url": "",
                    "live_stream_id": "",
                    "live_started_at": "",
                }
            )

    latest: dict[str, Any] | None = None
    vod_error = ""
    try:
        if st["platform"] == "youtube":
            cid = st.get("channel_id") or ""
            if not cid:
                cid, _ = resolve_youtube_channel(st["url"], client_factory=client_factory)
                check_stop()
            latest = fetch_youtube_latest_vod(cid, client_factory=client_factory)
        elif st["platform"] == "twitch":
            latest = fetch_twitch_latest_vod(
                st["url"], subprocess_runner=subprocess_runner
            )
        else:
            raise ValueError(f"Неизвестная платформа: {st['platform']}")
    except Exception as exc:
        vod_error = sanitize_diagnostic_text(str(exc))[:300]
        log.debug("Проверка VOD %s не удалась: %s", st.get("name"), vod_error)

    check_stop()
    current = db.get_streamer(streamer_id)
    if not current:
        raise KeyError("Стример удалён во время проверки")
    if current["url"] != st["url"]:
        raise ValueError("Канал изменён во время проверки. Повторите проверку.")
    st = current
    fields: dict[str, Any] = dict(live_fields)
    if st["platform"] == "youtube" and cid:
        fields["channel_id"] = cid
    fields["last_checked_at"] = now
    error_text = vod_error or live_error
    fields["last_error"] = error_text
    queued_project = None
    is_new = False

    if vod_error or not latest:
        updated = db.update_streamer(streamer_id, **fields)
    else:
        new_id = str(latest["vod_id"])
        old_id = str(st.get("last_vod_id") or "")
        is_new = bool(new_id and new_id != old_id)
        if is_new and st.get("enabled", True) and st.get("auto_start") and jobs is not None:
            queued_project = enqueue_streamer_vod(
                db,
                jobs,
                st,
                vod_url=latest["url"],
                vod_title=latest["title"],
                vod_id=new_id,
            )
            fields.update(
                {
                    "last_vod_id": new_id,
                    "last_vod_title": latest["title"],
                    "last_vod_url": latest["url"],
                    "new_vod_found": False,
                    "last_error": error_text,
                }
            )
        elif is_new:
            fields.update(
                {
                    "last_vod_id": new_id,
                    "last_vod_title": latest["title"],
                    "last_vod_url": latest["url"],
                    "new_vod_found": True,
                }
            )
        updated = db.update_streamer(streamer_id, **fields)

    updated_dict = updated or dict(st)
    capture_snapshot = None
    capture_error = ""
    if live_event:
        if st.get("notify_live", True):
            try:
                if callable(notify_live_cb):
                    notify_live_cb(updated_dict)
                else:
                    log.info(
                        "Стример вышел в эфир: %s — %s",
                        st.get("name"),
                        live_fields.get("live_title") or live_info.get("live_title") or "",
                    )
            except Exception as exc:
                log.warning("Не удалось отправить уведомление о выходе в эфир: %s", exc)
        check_stop()
        if st.get("auto_capture_live") and st.get("enabled", True) and live_capture is not None:
            try:
                capture_minutes = max(5, min(60, int(st.get("live_capture_minutes") or 10)))
                capture_snapshot = live_capture.start_capture(
                    live_url=str(live_fields.get("live_url") or st.get("url") or ""),
                    duration_minutes=capture_minutes,
                    config=dict(st.get("preset") or {}),
                    streamer_id=streamer_id,
                    streamer_name=str(st.get("name") or ""),
                    live_title=str(live_fields.get("live_title") or ""),
                    live_stream_id=str(live_fields.get("live_stream_id") or ""),
                    live_started_at=str(live_fields.get("live_started_at") or ""),
                )
            except Exception as exc:
                capture_error = sanitize_diagnostic_text(str(exc))[:300]
                log.warning("Автозахват эфира %s не запущен: %s", st.get("name"), capture_error)
                if not error_text:
                    error_text = capture_error
                    updated_dict = db.update_streamer(streamer_id, last_error=capture_error) or updated_dict

    return {
        "streamer": updated_dict,
        "latest_vod": latest if not vod_error else None,
        "is_new": is_new,
        "queued_project": queued_project,
        "error": error_text,
        "is_live": bool(updated_dict.get("is_live")),
        "live_title": str(updated_dict.get("live_title") or ""),
        "live_error": live_error,
        "live_capture": capture_snapshot,
        "live_capture_error": capture_error,
    }


def check_all_streamers(
    db: StudioDB,
    jobs: JobManager | None,
    *,
    due_only: bool = False,
    client_factory: Callable[[], httpx.Client] | None = None,
    subprocess_runner: Callable[..., subprocess.CompletedProcess] | None = None,
    live_capture=None,
    notify_live_cb: Callable[[dict[str, Any]], None] | None = None,
    stop_event: threading.Event | None = None,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    now_dt = datetime.now(UTC)
    for st in db.list_streamers():
        if stop_event is not None and stop_event.is_set():
            break
        if st.get("enabled", True) is False:
            continue
        if due_only:
            last_raw = (st.get("last_checked_at") or "").strip()
            if last_raw:
                try:
                    last_dt = datetime.fromisoformat(last_raw)
                    if last_dt.tzinfo is None:
                        last_dt = last_dt.replace(tzinfo=UTC)
                    interval_sec = max(60, int(st.get("check_interval_min") or 30) * 60)
                    if (now_dt - last_dt).total_seconds() < interval_sec:
                        continue
                except ValueError:
                    pass
        try:
            results.append(
                check_streamer(
                    db,
                    jobs,
                    st["id"],
                    client_factory=client_factory,
                    subprocess_runner=subprocess_runner,
                    live_capture=live_capture,
                    notify_live_cb=notify_live_cb,
                    stop_event=stop_event,
                )
            )
        except _PollStopped:
            break
        except Exception as exc:
            log.exception("Ошибка проверки стримера %s", st.get("name") or st.get("id"))
            err = sanitize_diagnostic_text(str(exc))[:300]
            try:
                updated = db.update_streamer(
                    st["id"], last_checked_at=_now_iso(), last_error=err
                )
            except Exception:
                updated = st
            results.append(
                {
                    "streamer": updated or st,
                    "latest_vod": None,
                    "is_new": False,
                    "queued_project": None,
                    "error": err,
                    "is_live": bool((updated or st).get("is_live")),
                    "live_title": "",
                    "live_error": err,
                    "live_capture": None,
                    "live_capture_error": "",
                }
            )
    return results


class StreamerPoller:
    """Фоновый планировщик периодической проверки отслеживаемых стримеров."""

    def __init__(
        self,
        db: StudioDB,
        jobs: JobManager,
        tick_sec: float = 30.0,
        is_busy: Callable[[], bool] | None = None,
        live_capture=None,
        notify_live_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.db = db
        self.jobs = jobs
        self.tick_sec = max(5.0, float(tick_sec))
        self.is_busy = is_busy
        self.live_capture = live_capture
        self.notify_live_cb = notify_live_cb
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="studio-streamers"
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def _loop(self) -> None:
        # Небольшая задержка после старта приложения, чтобы не мешать инициализации
        if self._stop.wait(10.0):
            return
        while not self._stop.is_set():
            try:
                if self.is_busy is None or not self.is_busy():
                    check_all_streamers(
                        self.db,
                        self.jobs,
                        due_only=True,
                        live_capture=self.live_capture,
                        notify_live_cb=self.notify_live_cb,
                        stop_event=self._stop,
                    )
            except Exception:
                log.exception("Сбой фоновой проверки стримеров")
            if self._stop.wait(self.tick_sec):
                break
