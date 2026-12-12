"""Клиент AI-помощника boCut Studio через Cloudflare Worker.

Студия не хранит ключи Gemini: все запросы идут на публичный прокси-воркер,
который подставляет ключ на своей стороне. Перед отправкой логи и системная
информация проходят санитизацию (пути пользователя, токены).
"""
from __future__ import annotations

import os
import re
from typing import Any

import httpx

from core.runtime import APP_VERSION

DEFAULT_AI_PROXY_URL = "https://cold-firefly-7e8c.jaguarwrlol77.workers.dev"
AI_TIMEOUT_SEC = 15.0
MAX_LOG_CHARS = 6000
MAX_ERROR_CHARS = 4000
MAX_TRANSCRIPT_CHARS = 12000

ALLOWED_ACTIONS = (
    "switch_whisper_small",
    "switch_cpu_render",
    "clear_cache",
    "disable_retention",
    "change_storage_dir",
    "retry_job",
)

_CLIENT_HEADER = {"X-BoCut-Client": f"boCut-Studio/{APP_VERSION}"}

_USER_PATH_RE = re.compile(
    r"(?i)(\b[A-Z]:[\\/]+Users[\\/]+)([^\\/\s\"'<>|]+)"
)
_USER_HOME_RE = re.compile(r"(?i)(\b/(?:home|Users)/)([^/\s\"'<>]+)")
_TOKEN_PATTERNS = (
    re.compile(r"AIza[0-9A-Za-z_\-]{20,}"),
    re.compile(r"AQ\.[0-9A-Za-z_\-.]{20,}"),
    re.compile(r"Bearer\s+[0-9A-Za-z._\-]{10,}"),
    re.compile(r"ghp_[0-9A-Za-z]{20,}"),
    re.compile(r"bot\d+:[0-9A-Za-z_\-]{20,}"),
    re.compile(r"sk-[0-9A-Za-z]{20,}"),
)


class AIAssistantError(RuntimeError):
    """Понятная пользователю ошибка ИИ-помощника."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


def is_enabled() -> bool:
    raw = (os.environ.get("AI_ENABLED") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off", "")


def resolve_proxy_url(proxy_url: str | None = None) -> str:
    url = (proxy_url or os.environ.get("AI_PROXY_URL") or os.environ.get("BOCUT_AI_PROXY_URL") or DEFAULT_AI_PROXY_URL)
    return str(url).strip().rstrip("/")


def sanitize_for_ai(text: Any, *, max_chars: int = MAX_LOG_CHARS) -> str:
    """Маскирует пути пользователя и токены, оставляя хвост лога."""
    value = str(text or "")
    if max_chars > 0 and len(value) > max_chars:
        value = "…\n" + value[-max_chars:]
    value = _USER_PATH_RE.sub(r"\1<user>", value)
    value = _USER_HOME_RE.sub(r"\1<user>", value)
    for pattern in _TOKEN_PATTERNS:
        value = pattern.sub("<hidden>", value)
    return value


def _post(path: str, payload: dict[str, Any], proxy_url: str | None) -> dict[str, Any]:
    url = f"{resolve_proxy_url(proxy_url)}{path}"
    try:
        with httpx.Client(timeout=AI_TIMEOUT_SEC, follow_redirects=True, headers=_CLIENT_HEADER) as client:
            resp = client.post(url, json=payload)
    except (httpx.TimeoutException, httpx.TransportError) as exc:
        raise AIAssistantError(
            "ИИ-помощник временно недоступен, проверьте подключение", status=503
        ) from exc

    if resp.status_code == 429:
        raise AIAssistantError(
            "Достигнут часовой лимит ИИ-запросов, попробуйте позже", status=429
        )
    if resp.status_code in (502, 503, 504) or resp.status_code >= 500:
        raise AIAssistantError(
            "ИИ-помощник временно недоступен, проверьте подключение",
            status=resp.status_code,
        )
    if resp.status_code >= 400:
        detail = ""
        try:
            detail = str((resp.json() or {}).get("error") or (resp.json() or {}).get("detail") or "")
        except Exception:
            detail = ""
        raise AIAssistantError(detail or f"ИИ-помощник вернул ошибку {resp.status_code}", status=resp.status_code)

    try:
        data = resp.json()
    except Exception as exc:
        raise AIAssistantError("ИИ-помощник вернул некорректный ответ", status=502) from exc
    if not isinstance(data, dict):
        raise AIAssistantError("ИИ-помощник вернул некорректный ответ", status=502)
    return data


def diagnose_error(
    error_text: str,
    logs: Any = None,
    system_info: Any = None,
    app_version: str | None = None,
    proxy_url: str | None = None,
) -> dict[str, Any]:
    """POST /v1/ai/diagnose. Возвращает title/explanation/actions/remaining."""
    if not is_enabled():
        raise AIAssistantError("ИИ-помощник выключен в настройках", status=403)
    log_text = logs if isinstance(logs, str) else "\n".join(str(x) for x in (logs or []))
    payload = {
        "app_version": app_version or APP_VERSION,
        "error": sanitize_for_ai(error_text, max_chars=MAX_ERROR_CHARS),
        "logs": sanitize_for_ai(log_text, max_chars=MAX_LOG_CHARS),
        "system_info": sanitize_for_ai(system_info, max_chars=3000),
    }
    data = _post("/v1/ai/diagnose", payload, proxy_url)
    actions_raw = data.get("actions") if isinstance(data.get("actions"), list) else []
    actions: list[str] = []
    for item in actions_raw:
        action_id = str(item).strip()
        if action_id in ALLOWED_ACTIONS and action_id not in actions:
            actions.append(action_id)
    return {
        "title": str(data.get("title") or "Не удалось определить причину").strip(),
        "explanation": str(data.get("explanation") or "").strip(),
        "actions": actions[:2],
        "remaining": _as_int(data.get("remaining")),
    }


def generate_clip_copy(
    transcript: str,
    style: str = "динамичный Shorts/Reels",
    proxy_url: str | None = None,
) -> dict[str, Any]:
    """POST /v1/ai/clip-copy. Возвращает hooks/title/description/hashtags."""
    if not is_enabled():
        raise AIAssistantError("ИИ-помощник выключен в настройках", status=403)
    clean = sanitize_for_ai(transcript, max_chars=MAX_TRANSCRIPT_CHARS)
    if len(str(transcript or "").strip()) < 20:
        raise AIAssistantError("Недостаточно текста клипа для генерации", status=400)
    data = _post(
        "/v1/ai/clip-copy",
        {"transcript": clean, "style": (style or "динамичный Shorts/Reels").strip()},
        proxy_url,
    )
    hooks_raw = data.get("hooks") if isinstance(data.get("hooks"), list) else []
    hooks = [str(h).strip() for h in hooks_raw if str(h).strip()][:3]
    hashtags_raw = data.get("hashtags")
    if isinstance(hashtags_raw, list):
        hashtags = [str(h).strip() for h in hashtags_raw if str(h).strip()]
    elif isinstance(hashtags_raw, str):
        hashtags = [h.strip() for h in re.split(r"[\s,]+", hashtags_raw) if h.strip()]
    else:
        hashtags = []
    return {
        "hooks": hooks,
        "title": str(data.get("title") or "").strip(),
        "description": str(data.get("description") or "").strip(),
        "hashtags": hashtags,
        "remaining": _as_int(data.get("remaining")),
    }


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0
