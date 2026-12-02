"""Автопостинг клипов в соцсети через локальный @zernio/cli.

Авторизация - сессия CLI (~/.zernio/config.json после `zernio auth:login`),
никаких API-ключей в .env проекта. Все вызовы - subprocess с UTF-8 и таймаутом.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path


class PublisherError(RuntimeError):
    pass


class SessionExpiredError(PublisherError):
    pass


_AUTH_MARKERS = ("no api key", "api key", "auth:login", "unauthorized", "401",
                 "not logged in", "invalid token")

_cache_lock = threading.Lock()
_accounts_cache: list[dict] | None = None


def _prefix() -> list[str]:
    binary = shutil.which("zernio")
    if not binary:
        raise PublisherError(
            "zernio CLI не найден в PATH: установите `npm install -g @zernio/cli`.")
    if binary.lower().endswith((".cmd", ".bat")):
        # npm-шима зовёт node; вызываем node напрямую, иначе cmd.exe ломает
        # многострочные аргументы и часть юникода (подписи с эмодзи).
        node = shutil.which("node")
        pkg_dir = Path(binary).parent / "node_modules" / "@zernio" / "cli"
        try:
            pkg = json.loads((pkg_dir / "package.json").read_text(encoding="utf-8"))
            bins = pkg.get("bin") or {}
            entry = bins.get("zernio") if isinstance(bins, dict) else bins
            if node and entry and (pkg_dir / entry).is_file():
                return [node, str(pkg_dir / entry)]
        except (OSError, ValueError):
            pass
    return [binary]


def _run(args: list[str], timeout: float = 300.0) -> dict:
    proc = subprocess.run(
        _prefix() + args,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout,
    )
    raw = (proc.stdout or "").strip()
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        data = {}
    if proc.returncode != 0 or data.get("error"):
        message = str(data.get("message") or (proc.stderr or raw or "").strip())
        if any(marker in message.lower() for marker in _AUTH_MARKERS):
            raise SessionExpiredError(
                "Сессия Zernio истекла, выполни `zernio auth:login` на ПК")
        raise PublisherError(
            message or f"zernio {args[0]} завершился с кодом {proc.returncode}")
    return data


def list_accounts(force_refresh: bool = False) -> list[dict]:
    """Подключённые аккаунты Zernio (кэш в памяти, force_refresh обновляет)."""
    global _accounts_cache
    with _cache_lock:
        if _accounts_cache is not None and not force_refresh:
            return _accounts_cache
    accounts = _run(["accounts:list"]).get("accounts") or []
    with _cache_lock:
        _accounts_cache = accounts
    return accounts


def account_ids_for(platforms: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {p: [] for p in platforms}
    for acc in list_accounts():
        platform = acc.get("platform")
        if platform in out and acc.get("isActive", True):
            out[platform].append(acc["_id"])
    return out


def upload_media(video_path: Path) -> str:
    data = _run(["media:upload", str(video_path)])
    url = data.get("url")
    if not url:
        raise PublisherError("Zernio не вернул URL медиа: " + json.dumps(data)[:200])
    return url


def parse_schedule_at(raw: str | None) -> datetime | None:
    """Разбирает ISO-8601 дату/время отложенной публикации в timezone-aware datetime."""
    text = (raw or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"Некорректная дата/время отложки: {raw}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.now().astimezone().tzinfo)
    now = datetime.now(timezone.utc)
    if (now - dt.astimezone(timezone.utc)).total_seconds() > 60:
        raise ValueError("Время отложенной публикации уже прошло")
    return dt


def publish_clip(
    video_path: Path,
    account_ids: list[str],
    caption: str,
    schedule_at: datetime | None = None,
    title: str | None = None,
) -> dict:
    """Публикует оригинальный MP4 (не сжатую TG-копию) сейчас или в отложку."""
    video_path = Path(video_path)
    if not video_path.is_file():
        raise PublisherError(f"Файл клипа не найден: {video_path}")
    if not account_ids:
        raise PublisherError("Не выбраны аккаунты Zernio для публикации.")
    prefix = _prefix()
    if prefix[-1].lower().endswith((".cmd", ".bat")):
        caption = caption.replace("\r", " ").replace("\n", " ")
    yt_title = (title or "").strip() or next(
        (ln.strip() for ln in caption.splitlines() if ln.strip()), ""
    )
    yt_title = yt_title[:100].strip()

    url = upload_media(video_path)
    platform_data = json.dumps(
        {
            "youtube": {"visibility": "public"},
            "tiktok": {"privacyLevel": "PUBLIC_TO_EVERYONE"},
        },
        ensure_ascii=False,
    )
    args = [
        "posts:create",
        "--text", caption,
        "--accounts", ",".join(account_ids),
        "--media", url,
        "--platform-data", platform_data,
    ]
    if yt_title:
        args += ["--title", yt_title]
    if schedule_at is not None:
        iso = schedule_at.astimezone(timezone.utc).isoformat(timespec="seconds")
        args += ["--scheduledAt", iso.replace("+00:00", "Z")]
    return _run(args)
