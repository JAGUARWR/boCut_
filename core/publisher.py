"""Автопостинг клипов в Instagram Reels через прямой HTTP API Zernio v1 (и fallback на @zernio/cli).

Авторизация:
  - Основной способ (без Node.js, работает в .exe): переменная ZERNIO_API_KEY
    (или LATE_API_KEY) в .env / Настройках boCut Studio.
  - Fallback в dev-режиме (если ZERNIO_API_KEY не задан, но установлен CLI):
    `@zernio/cli` с локальной сессией `~/.zernio/config.json`.
"""
from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import httpx

from core import network, runtime


class PublisherError(RuntimeError):
    pass


class SessionExpiredError(PublisherError):
    pass


_AUTH_MARKERS = (
    "no api key",
    "api key",
    "auth:login",
    "unauthorized",
    "401",
    "not logged in",
    "invalid token",
    "invalid api key",
)
DEFAULT_API_BASE = "https://zernio.com/api/v1"
JSON_TIMEOUT = 30.0
UPLOAD_TIMEOUT = 300.0
UPLOAD_CHUNK_SIZE = 1024 * 1024  # 1 МБ для потоковой загрузки без нагрузки на RAM

_cache_lock = threading.Lock()
_accounts_cache: list[dict] | None = None
_accounts_cache_platform: str | None = "__unset__"


def _read_dotenv_key() -> str:
    """Читает ZERNIO_API_KEY / LATE_API_KEY из .env, если переменные не заданы в os.environ."""
    env_path = Path.cwd() / ".env"
    if not env_path.is_file():
        env_path = runtime.env_path()
    if not env_path.is_file():
        return ""
    try:
        lines = env_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    found: dict[str, str] = {}
    for line in lines:
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        found[k.strip()] = v.strip().strip('"').strip("'")
    for var in ("ZERNIO_API_KEY", "LATE_API_KEY"):
        val = found.get(var, "").strip()
        if val and "*" not in val and "•" not in val:
            return val
    return ""


def _env_api_key() -> str:
    for var in ("ZERNIO_API_KEY", "LATE_API_KEY"):
        if var in os.environ:
            val = (os.environ.get(var) or "").strip()
            if val and "*" not in val and "•" not in val:
                return val
    # Fallback к .env, только если ключи вообще не определены в os.environ
    if "ZERNIO_API_KEY" not in os.environ and "LATE_API_KEY" not in os.environ:
        return _read_dotenv_key()
    return ""


def _cli_config_paths() -> list[Path]:
    home = Path.home()
    appdata = Path(os.environ.get("APPDATA") or (home / "AppData" / "Roaming"))
    local_app = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
    return [
        home / ".zernio" / "config.json",
        home / ".late" / "config.json",
        appdata / "zernio" / "config.json",
        appdata / "@zernio" / "config.json",
        local_app / "zernio" / "config.json",
    ]


def _cli_config_key() -> str:
    for cfg_path in _cli_config_paths():
        if not cfg_path.is_file():
            continue
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            key = str(data.get("apiKey") or data.get("api_key") or data.get("token") or "").strip()
            if key:
                return key
        except (OSError, ValueError):
            continue
    return ""


def get_api_key() -> str:
    return _env_api_key() or _cli_config_key()


def is_configured() -> bool:
    if get_api_key():
        return True
    if runtime.is_frozen():
        return False
    return bool(shutil.which("zernio"))


def _api_base() -> str:
    raw = (os.environ.get("ZERNIO_API_URL") or os.environ.get("LATE_API_URL") or "").strip()
    if not raw:
        for cfg_path in _cli_config_paths():
            if not cfg_path.is_file():
                continue
            try:
                raw = str(json.loads(cfg_path.read_text(encoding="utf-8")).get("baseUrl") or "").strip()
                if raw:
                    break
            except (OSError, ValueError):
                continue
    return (raw or DEFAULT_API_BASE).rstrip("/")


def _endpoint_url(path: str) -> str:
    base = _api_base()
    clean_path = path if path.startswith("/") else f"/{path}"
    if base.endswith("/v1"):
        return f"{base}{clean_path}"
    return f"{base}/v1{clean_path}"


def _should_use_http() -> bool:
    if get_api_key():
        return True
    if runtime.is_frozen():
        return True
    return False


def _extract_error_detail(resp: httpx.Response, data: object) -> str:
    if isinstance(data, dict):
        msg = data.get("message") or data.get("error") or data.get("detail")
        if msg:
            return str(msg)
    return (resp.text or "").strip()[:300]


def _http_request(
    method: str,
    path: str,
    *,
    params: dict | None = None,
    body: dict | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = JSON_TIMEOUT,
) -> object:
    key = get_api_key()
    if not key:
        raise SessionExpiredError(
            "Укажите ZERNIO_API_KEY в разделе Настройки → Автопостинг Reels"
        )
    url = _endpoint_url(path)
    req_headers = {
        "Authorization": f"Bearer {key}",
        "Accept": "application/json",
        **(headers or {}),
    }
    try:
        proxy = network.resolve_active_proxy()
        client_kw: dict = {"timeout": timeout}
        if proxy:
            client_kw["proxy"] = proxy
        with httpx.Client(**client_kw) as client:
            resp = client.request(
                method,
                url,
                params=params,
                headers=req_headers,
                json=body,
            )
    except httpx.HTTPError as exc:
        raise PublisherError(f"Ошибка сети Zernio API: {exc}") from exc

    try:
        data: object = resp.json() if resp.content else {}
    except ValueError:
        data = {}

    detail = _extract_error_detail(resp, data)
    if resp.status_code in (401, 403):
        raise SessionExpiredError("Неверный ZERNIO_API_KEY")
    if resp.status_code == 409:
        raise PublisherError(
            f"Конфликт публикации Zernio (409): {detail or 'пост уже существует или дубль Idempotency-Key'}"
        )
    if resp.status_code == 429:
        raise PublisherError(
            f"Превышен лимит запросов Zernio API (429): {detail or 'повторите позже'}"
        )
    if resp.status_code >= 400 or (isinstance(data, dict) and data.get("error")):
        if any(m in detail.lower() for m in _AUTH_MARKERS):
            raise SessionExpiredError("Неверный ZERNIO_API_KEY")
        raise PublisherError(detail or f"Zernio API HTTP {resp.status_code}")
    return data


def _normalize_account(raw: dict) -> dict:
    acc_id = str(raw.get("id") or raw.get("_id") or "")
    username = str(raw.get("username") or raw.get("handle") or "")
    display_name = str(
        raw.get("display_name")
        or raw.get("displayName")
        or raw.get("name")
        or username
        or acc_id
    )
    active = bool(
        raw.get("is_active") if "is_active" in raw else raw.get("isActive", True)
    )
    return {
        **raw,
        "id": acc_id,
        "_id": raw.get("_id") or acc_id,
        "platform": str(raw.get("platform") or ""),
        "username": username or display_name,
        "display_name": display_name,
        "is_active": active,
        "isActive": active,
    }


def _prefix() -> list[str]:
    if getattr(sys, "frozen", False) or runtime.is_frozen():
        raise SessionExpiredError(
            "Укажите ZERNIO_API_KEY в разделе Настройки → Автопостинг Reels"
        )
    binary = shutil.which("zernio")
    if not binary:
        raise SessionExpiredError(
            "Укажите ZERNIO_API_KEY в разделе Настройки → Автопостинг Reels"
        )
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
    env = runtime.clean_subprocess_env()
    key = _env_api_key()
    if key:
        env["ZERNIO_API_KEY"] = key
    proc = subprocess.run(
        _prefix() + args,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout,
        env=env,
        **runtime.subprocess_hidden_kwargs(),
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
                "Сессия Zernio истекла, проверьте ZERNIO_API_KEY или выполните `zernio auth:login`"
            )
        raise PublisherError(
            message or f"zernio {args[0]} завершился с кодом {proc.returncode}")
    return data


def list_accounts(
    platform: str | None | bool = "instagram",
    force_refresh: bool = False,
) -> list[dict]:
    """Подключённые аккаунты Zernio (кэш в памяти, force_refresh обновляет)."""
    global _accounts_cache, _accounts_cache_platform
    if isinstance(platform, bool):
        # Обратная совместимость со старым вызовом list_accounts(True)
        force_refresh = platform
        target_platform: str | None = "instagram"
    else:
        target_platform = platform

    with _cache_lock:
        if (
            _accounts_cache is not None
            and not force_refresh
            and _accounts_cache_platform == target_platform
        ):
            return _accounts_cache

    if _should_use_http():
        params = {"platform": target_platform} if target_platform else None
        raw_resp = _http_request("GET", "/accounts", params=params, timeout=JSON_TIMEOUT)
        if isinstance(raw_resp, list):
            raw_list = raw_resp
        elif isinstance(raw_resp, dict):
            raw_list = raw_resp.get("accounts") or raw_resp.get("data") or []
        else:
            raw_list = []
        accounts = [_normalize_account(a) for a in raw_list if isinstance(a, dict)]
        if target_platform:
            accounts = [a for a in accounts if a["platform"] == target_platform]
    else:
        raw_list = _run(["accounts:list"]).get("accounts") or []
        accounts = [_normalize_account(a) for a in raw_list if isinstance(a, dict)]

    with _cache_lock:
        _accounts_cache = accounts
        _accounts_cache_platform = target_platform
    return accounts


def instagram_accounts(force_refresh: bool = False) -> list[dict]:
    """Активные Instagram Reels аккаунты из Zernio."""
    return [
        acc for acc in list_accounts(platform="instagram", force_refresh=force_refresh)
        if acc.get("platform") == "instagram" and acc.get("is_active", True)
    ]


def account_ids_for(platforms: list[str] | None = None) -> dict[str, list[str]]:
    target = platforms if platforms is not None else ["instagram"]
    out: dict[str, list[str]] = {p: [] for p in target}
    query_platform = target[0] if len(target) == 1 else None
    for acc in list_accounts(platform=query_platform):
        platform = acc.get("platform")
        if platform in out and acc.get("is_active", True):
            out[platform].append(acc["id"])
    return out


def _iter_file_chunks(path: Path, chunk_size: int = UPLOAD_CHUNK_SIZE) -> Iterator[bytes]:
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            yield chunk


def upload_media(video_path: Path) -> str:
    video_path = Path(video_path)
    if _should_use_http():
        ctype = mimetypes.guess_type(video_path.name)[0] or "video/mp4"
        size = video_path.stat().st_size
        presign = _http_request(
            "POST",
            "/media/presign",
            body={"filename": video_path.name, "contentType": ctype, "size": size},
            timeout=JSON_TIMEOUT,
        )
        if not isinstance(presign, dict):
            raise PublisherError("Zernio API вернул некорректный ответ presign")
        upload_url = presign.get("uploadUrl")
        public_url = presign.get("publicUrl") or presign.get("url")
        if not upload_url or not public_url:
            raise PublisherError("Zernio API не вернул URL загрузки медиа")
        try:
            # Отдельный клиент без Authorization: signed URL уже содержит подпись
            proxy = network.resolve_active_proxy()
            up_kw: dict = {"timeout": UPLOAD_TIMEOUT}
            if proxy:
                up_kw["proxy"] = proxy
            with httpx.Client(**up_kw) as client:
                up = client.put(
                    str(upload_url),
                    headers={"Content-Type": ctype, "Content-Length": str(size)},
                    content=_iter_file_chunks(video_path),
                )
        except httpx.HTTPError as exc:
            raise PublisherError(f"Ошибка загрузки файла в Zernio: {exc}") from exc
        if up.status_code >= 400:
            raise PublisherError(f"Загрузка медиа не удалась: HTTP {up.status_code}")
        return str(public_url)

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
    now = datetime.now(UTC)
    if (now - dt.astimezone(UTC)).total_seconds() > 60:
        raise ValueError("Время отложенной публикации уже прошло")
    return dt


def _build_idempotency_key(
    video_path: Path,
    account_ids: list[str],
    sched_iso: str | None,
) -> str:
    raw = f"{video_path.resolve()}|{','.join(sorted(str(a) for a in account_ids))}|{sched_iso or 'now'}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
    return f"bocut-{digest}"


def publish_clip(
    video_path: Path,
    account_ids: list[str],
    caption: str,
    schedule_at: datetime | None = None,
    title: str | None = None,
    *,
    idempotency_key: str | None = None,
) -> dict:
    """Публикует клип в Instagram Reels (сейчас или по расписанию)."""
    video_path = Path(video_path)
    if not video_path.is_file():
        raise PublisherError(f"Файл клипа не найден: {video_path}")
    if not account_ids:
        raise PublisherError("Не выбраны Instagram-аккаунты Zernio для публикации.")

    if _should_use_http():
        media_url = upload_media(video_path)
        platforms_payload = [
            {
                "platform": "instagram",
                "accountId": str(aid),
                "platformSpecificData": {"shareToFeed": True},
            }
            for aid in account_ids
        ]
        body: dict = {
            "content": caption,
            "mediaItems": [{"type": "video", "url": media_url}],
            "platforms": platforms_payload,
        }
        sched_iso: str | None = None
        if schedule_at is not None:
            sched_iso = schedule_at.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
            body["scheduledFor"] = sched_iso
        else:
            body["publishNow"] = True
        idem_key = idempotency_key or _build_idempotency_key(video_path, account_ids, sched_iso)
        res = _http_request(
            "POST",
            "/posts",
            body=body,
            headers={"Idempotency-Key": idem_key},
            timeout=JSON_TIMEOUT,
        )
        return res if isinstance(res, dict) else {}

    prefix = _prefix()
    if prefix[-1].lower().endswith((".cmd", ".bat")):
        caption = caption.replace("\r", " ").replace("\n", " ")

    url = upload_media(video_path)
    args = [
        "posts:create",
        "--text", caption,
        "--accounts", ",".join(account_ids),
        "--media", url,
    ]
    if schedule_at is not None:
        iso = schedule_at.astimezone(UTC).isoformat(timespec="seconds")
        args += ["--scheduledAt", iso.replace("+00:00", "Z")]
    return _run(args)
