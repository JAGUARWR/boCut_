"""Клиент AI-помощника boCut Studio через публичный прокси.

Студия не хранит ключи Gemini: все запросы идут на публичный прокси
(Vercel), который подставляет ключ на своей стороне. Перед отправкой логи и
системная информация проходят санитизацию (пути пользователя, токены).
"""
from __future__ import annotations

import os
import re
import threading
import uuid
from typing import Any

import httpx

from core import runtime
from core.runtime import APP_VERSION

MAX_MUSIC_CLIP_DURATION = 59.0

DEFAULT_AI_PROXY_URL = "https://bocut-ai-proxy.vercel.app"
LEGACY_AI_PROXY_URLS = ("https://cold-firefly-7e8c.jaguarwrlol77.workers.dev",)
AI_TIMEOUT_SEC = 15.0
AI_SELECT_TIMEOUT_SEC = 35.0
AI_SELECT_TIMEOUT_LARGE_SEC = 60.0
AI_SELECT_CHUNK_THRESHOLD = 30
AI_SELECT_MAX_CHUNKS = 3
MAX_SELECT_CHARS = 110_000
AI_HOURLY_LIMIT = 12
MAX_LOG_CHARS = 6000
MAX_ERROR_CHARS = 4000
MAX_TRANSCRIPT_CHARS = 12000

# Укрупнение транскрипта перед AI-отбором: мелкие 3-6-секундные реплики
# склеиваются в смысловые блоки 12-15 секунд (не более ~220 символов).
BLOCK_TARGET_SEC = 12.0
BLOCK_MAX_SEC = 15.0
BLOCK_MAX_CHARS = 220
BLOCK_MAX_PAUSE_SEC = 2.5

_CLIENT_ID_LOCK = threading.Lock()
_CLIENT_ID_CACHE = ""
_CLIENT_ID_FILENAME = "ai_client_id.txt"

ALLOWED_ACTIONS = (
    "switch_whisper_small",
    "switch_cpu_render",
    "clear_cache",
    "disable_retention",
    "disable_hyperframes",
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


def normalize_proxy_url(url: str | None) -> str:
    """Подставляет актуальный прокси вместо устаревшего сохранённого адреса."""
    raw = str(url or "").strip()
    for legacy in LEGACY_AI_PROXY_URLS:
        if legacy in raw:
            raw = raw.replace(legacy, DEFAULT_AI_PROXY_URL)
    return raw.rstrip("/")


def resolve_proxy_url(proxy_url: str | None = None) -> str:
    url = (proxy_url or os.environ.get("AI_PROXY_URL") or os.environ.get("BOCUT_AI_PROXY_URL") or DEFAULT_AI_PROXY_URL)
    return normalize_proxy_url(url)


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


def get_client_id() -> str:
    """Возвращает стабильный анонимный UUID установки (один на пользователя)."""
    global _CLIENT_ID_CACHE
    override = str(os.environ.get("AI_CLIENT_ID") or os.environ.get("BOCUT_AI_CLIENT_ID") or "").strip()
    if override:
        return override
    with _CLIENT_ID_LOCK:
        if _CLIENT_ID_CACHE:
            return _CLIENT_ID_CACHE
        path = runtime.user_data_dir() / _CLIENT_ID_FILENAME
        try:
            saved = path.read_text(encoding="utf-8").strip()
            uuid.UUID(saved)
        except (OSError, ValueError):
            saved = ""
        if not saved:
            saved = str(uuid.uuid4())
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_name(path.name + ".tmp")
                tmp.write_text(saved + "\n", encoding="utf-8")
                tmp.replace(path)
            except OSError:
                pass
        _CLIENT_ID_CACHE = saved
        return saved


def _client_headers() -> dict[str, str]:
    return {**_CLIENT_HEADER, "X-BoCut-Client-Id": get_client_id()}


def _post_once(
    url: str,
    payload: dict[str, Any],
    timeout: float,
    *,
    trust_env: bool,
) -> httpx.Response:
    with httpx.Client(
        timeout=timeout,
        follow_redirects=True,
        headers=_client_headers(),
        trust_env=trust_env,
    ) as client:
        return client.post(url, json=payload)


def _post(
    path: str,
    payload: dict[str, Any],
    proxy_url: str | None,
    *,
    timeout: float = AI_TIMEOUT_SEC,
) -> dict[str, Any]:
    url = f"{resolve_proxy_url(proxy_url)}{path}"
    try:
        resp = _post_once(url, payload, timeout, trust_env=True)
    except (httpx.ProxyError, httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, httpx.RemoteProtocolError):
        # Битой/зависший системный SOCKS/HTTP-прокси (v2rayN, Hiddify, Clash)
        # не должен блокировать ИИ: одна повторная попытка напрямую.
        try:
            resp = _post_once(url, payload, timeout, trust_env=False)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise AIAssistantError(
                "ИИ-помощник временно недоступен, проверьте подключение", status=503
            ) from exc
        except Exception as exc:  # pragma: no cover - защита от неожиданных ошибок клиента
            raise AIAssistantError(
                "ИИ-помощник временно недоступен, проверьте подключение", status=503
            ) from exc
    except (httpx.TimeoutException, httpx.TransportError) as exc:
        raise AIAssistantError(
            "ИИ-помощник временно недоступен, проверьте подключение", status=503
        ) from exc

    if resp.status_code == 429:
        raise AIAssistantError(
            "Достигнут лимит ИИ (12 запросов/час). Попробуйте позже или переключите "
            "поиск моментов на локальный E5.",
            status=429,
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
        "limit": _as_int(data.get("limit")) or AI_HOURLY_LIMIT,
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
        "limit": _as_int(data.get("limit")) or AI_HOURLY_LIMIT,
    }


def _collect_ai_segments(segments: Any) -> list[dict[str, Any]]:
    """Нормализует сегменты транскрипта в список dict с валидными границами."""
    items: list[dict[str, Any]] = []
    for seg in segments or []:
        if isinstance(seg, dict):
            start, end, text = seg.get("start"), seg.get("end"), seg.get("text")
        else:
            try:
                start, end, text = seg[0], seg[1], seg[2]
            except Exception:
                continue
        try:
            s_val = max(0.0, float(start))
            e_val = float(end)
        except (TypeError, ValueError):
            continue
        if e_val <= s_val:
            continue
        clean_text = sanitize_for_ai(str(text or "").strip(), max_chars=2000)
        if clean_text:
            items.append({"start": s_val, "end": e_val, "text": clean_text})
    items.sort(key=lambda item: (item["start"], item["end"]))
    return items


def _merge_ai_segments(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Склеивает соседние реплики в блоки ~12-15 секунд / до 220 символов."""
    blocks: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for item in items:
        if current is None:
            current = dict(item)
            continue
        gap = item["start"] - current["end"]
        current_dur = current["end"] - current["start"]
        merged_dur = item["end"] - current["start"]
        merged_chars = len(current["text"]) + 1 + len(item["text"])
        if (
            gap <= BLOCK_MAX_PAUSE_SEC
            and current_dur < BLOCK_TARGET_SEC
            and merged_dur <= BLOCK_MAX_SEC
            and merged_chars <= BLOCK_MAX_CHARS
        ):
            current["end"] = item["end"]
            current["text"] = f"{current['text']} {item['text']}".strip()
            continue
        blocks.append(current)
        current = dict(item)
    if current is not None:
        blocks.append(current)
    return blocks


def _snap_moment_to_segments(
    items: list[dict[str, Any]],
    start: float,
    end: float,
    video_end: float,
) -> tuple[int, int, float, float] | None:
    """Привязывает начало/конец момента к границам исходных фраз."""
    if not items:
        return None
    if video_end > 0:
        start = min(max(0.0, start), video_end)
        end = min(max(start + 0.05, end), video_end)
    if end <= start:
        return None

    start_idx = len(items) - 1
    for i, item in enumerate(items):
        if item["end"] > start:
            start_idx = i
            break

    end_idx = start_idx
    for i, item in enumerate(items):
        if item["start"] < end:
            end_idx = i
        else:
            break
    end_idx = max(end_idx, start_idx)

    snapped_start = items[start_idx]["start"]
    snapped_end = items[end_idx]["end"]
    if video_end > 0:
        snapped_end = min(snapped_end, video_end)
    if snapped_end <= snapped_start or snapped_start >= end or snapped_end <= start:
        return None
    return start_idx, end_idx, snapped_start, snapped_end


def _trim_moment_to_max(
    items: list[dict[str, Any]],
    left_idx: int,
    right_idx: int,
    start: float,
    end: float,
    max_duration: float,
    right_limit: float,
) -> tuple[int, float]:
    """Подрезает конец длинного момента к ближайшей границе фразы <= max."""
    if end - start <= max_duration:
        return right_idx, end
    max_end = start + max_duration
    idx = right_idx
    while idx > left_idx and items[idx]["end"] > max_end:
        idx -= 1
    if items[idx]["end"] <= max_end:
        right_idx = idx
        end = items[idx]["end"]
        while (
            right_idx + 1 < len(items)
            and items[right_idx + 1]["end"] <= max_end + 1e-6
            and items[right_idx + 1]["end"] <= right_limit + 1e-6
        ):
            right_idx += 1
            end = items[right_idx]["end"]
        return right_idx, end
    return right_idx, max_end


def _expand_moment_to_min(
    items: list[dict[str, Any]],
    left_idx: int,
    right_idx: int,
    start: float,
    end: float,
    min_duration: float,
    max_duration: float,
    left_limit: float,
    right_limit: float,
) -> tuple[int, int, float, float]:
    """Растит короткий момент назад/вперёд по фразам до min_duration."""
    from core.moment_quality import off_topic

    prefer_back = True
    while end - start < min_duration:
        before = items[left_idx - 1] if left_idx else None
        after = items[right_idx + 1] if right_idx + 1 < len(items) else None
        can_back = (before and before["start"] >= left_limit - 1e-6
                    and end - before["start"] <= max_duration
                    and start - before["end"] < 3.5 and not off_topic(before["text"]))
        can_forward = (after and after["end"] <= right_limit + 1e-6
                       and after["end"] - start <= max_duration
                       and after["start"] - end < 3.5 and not off_topic(after["text"]))
        if can_back and (prefer_back or not can_forward):
            left_idx -= 1
            start = before["start"]
        elif can_forward:
            right_idx += 1
            end = after["end"]
        else:
            break
        prefer_back = not prefer_back
    return left_idx, right_idx, start, end


def _transcript_text(blocks: list[dict[str, Any]]) -> str:
    """Форматирует блоки и при переполнении равномерно прореживает строки."""
    lines = [f"[{block['start']:.1f}-{block['end']:.1f}] {block['text']}" for block in blocks]
    stride = 1
    kept = lines
    while len("\n".join(kept)) > MAX_SELECT_CHARS and stride < len(lines):
        stride += 1
        kept = lines[::stride]
    transcript = "\n".join(kept)
    if len(transcript) > MAX_SELECT_CHARS:
        transcript = transcript[:MAX_SELECT_CHARS].rsplit("\n", 1)[0]
    return transcript


def _split_blocks_into_chunks(
    blocks: list[dict[str, Any]], count: int
) -> list[list[dict[str, Any]]]:
    """Делит хронологические блоки на 2-3 непересекающихся чанка по времени."""
    count = max(1, min(int(count), len(blocks)))
    if count <= 1:
        return [blocks]
    total_span = max(0.0, blocks[-1]["end"] - blocks[0]["start"])
    target = total_span / count if total_span > 0 else len(blocks) / count
    chunks: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    chunk_start = blocks[0]["start"]
    for index, block in enumerate(blocks):
        current.append(block)
        current_span = block["end"] - chunk_start
        remaining_blocks = len(blocks) - index - 1
        remaining_chunks = count - len(chunks) - 1
        if (
            len(chunks) < count - 1
            and current_span >= target
            and remaining_blocks > remaining_chunks
        ):
            chunks.append(current)
            current = []
            chunk_start = blocks[index + 1]["start"] if index + 1 < len(blocks) else block["end"]
    if current:
        chunks.append(current)
    return chunks


def _allocate_chunk_quotas(chunks: list[list[dict[str, Any]]], requested: int) -> list[int]:
    """Делит num_clips поровну; лишние клипы получают первые чанки."""
    count = max(1, len(chunks))
    base, remainder = divmod(max(count, requested), count)
    return [base + (1 if index < remainder else 0) for index in range(count)]


def select_moments_with_ai(
    segments: Any,
    num_clips: int = 5,
    min_duration: int = 25,
    max_duration: int = 60,
    style: str = "",
    proxy_url: str | None = None,
    music: bool = False,
    music_file: str | None = None,
) -> dict[str, Any]:
    """POST /v1/ai/select-moments: AI выбирает моменты и хуки из транскрипта."""
    if not is_enabled():
        raise AIAssistantError("ИИ-помощник выключен в настройках", status=403)

    items = _collect_ai_segments(segments)
    if not items:
        raise AIAssistantError("Нет транскрипта для AI-отбора моментов", status=400)
    video_end = max(item["end"] for item in items)

    blocks = _merge_ai_segments(items)
    requested = max(1, min(50, int(num_clips or 5)))
    min_d = max(5, int(min_duration or 25))
    max_d = max(min_d, int(max_duration or 60))
    if music or str(music_file or "").strip():
        max_d = min(max_d, int(MAX_MUSIC_CLIP_DURATION))
        min_d = min(min_d, max_d)
    style_text = (style or "яркие моменты для Shorts/Reels").strip()

    chunk_count = 1
    if requested > AI_SELECT_CHUNK_THRESHOLD and len(blocks) >= 2:
        chunk_count = 2 if requested <= 45 else AI_SELECT_MAX_CHUNKS
        chunk_count = min(chunk_count, len(blocks))
    chunks = _split_blocks_into_chunks(blocks, chunk_count)
    quotas = _allocate_chunk_quotas(chunks, requested)
    timeout = (
        AI_SELECT_TIMEOUT_LARGE_SEC
        if requested > 15
        else AI_SELECT_TIMEOUT_SEC
    )

    raw: list[Any] = []
    remaining_values: list[int] = []
    limit = 0
    for chunk, quota in zip(chunks, quotas, strict=True):
        data = _post(
            "/v1/ai/select-moments",
            {
                "transcript": _transcript_text(chunk),
                "num_clips": quota,
                "min_duration": min_d,
                "max_duration": max_d,
                "style": style_text,
            },
            proxy_url,
            timeout=timeout,
        )
        moments_raw = data.get("moments")
        if isinstance(moments_raw, list):
            raw.extend(moments_raw)
        if "remaining" in data:
            remaining_values.append(_as_int(data.get("remaining")))
        chunk_limit = _as_int(data.get("limit"))
        if chunk_limit:
            limit = chunk_limit

    remaining = min(remaining_values) if remaining_values else 0

    candidates: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            start = float(item.get("start"))
            end = float(item.get("end"))
        except (TypeError, ValueError):
            continue
        if start < 0 or end <= start:
            continue
        if video_end > 0:
            start = min(start, video_end)
            end = min(end, video_end)
        if end - start < 2.0:
            continue
        snapped = _snap_moment_to_segments(items, start, end, video_end)
        if snapped is None:
            continue
        left_idx, right_idx, snapped_start, snapped_end = snapped
        candidates.append(
            {
                "start": snapped_start,
                "end": snapped_end,
                "_left_idx": left_idx,
                "_right_idx": right_idx,
                "title": str(item.get("title") or "").strip()[:160],
                "reason": str(item.get("reason") or "").strip()[:400],
                "hook": str(item.get("hook") or item.get("hook_text") or "").strip()[:120],
                "score": _as_float(item.get("score"), 50.0),
            }
        )

    candidates.sort(key=lambda m: (m["start"], m["end"]))
    expanded: list[dict[str, Any]] = []
    previous_end = 0.0
    for idx, candidate in enumerate(candidates):
        left_limit = previous_end
        right_limit = (
            candidates[idx + 1]["start"]
            if idx + 1 < len(candidates)
            else (video_end if video_end > 0 else candidate["end"])
        )
        start = candidate["start"]
        end = candidate["end"]
        left_idx = int(candidate["_left_idx"])
        right_idx = int(candidate["_right_idx"])

        right_idx, end = _trim_moment_to_max(
            items, left_idx, right_idx, start, end, max_d, right_limit
        )
        left_idx, right_idx, start, end = _expand_moment_to_min(
            items,
            left_idx,
            right_idx,
            start,
            end,
            min_d,
            max_d,
            left_limit,
            right_limit,
        )
        if end - start > max_d:
            end = start + max_d
        if end <= start:
            continue
        candidate["start"] = round(start, 3)
        candidate["end"] = round(end, 3)
        candidate.pop("_left_idx", None)
        candidate.pop("_right_idx", None)
        expanded.append(candidate)
        previous_end = end

    # Resolve overlaps and the quota by quality before restoring timeline order.
    moments: list[dict[str, Any]] = []
    for candidate in sorted(expanded, key=lambda m: -m["score"]):
        if any(candidate["start"] < m["end"] and m["start"] < candidate["end"] for m in moments):
            continue
        moments.append(candidate)
        if len(moments) >= requested:
            break
    moments.sort(key=lambda m: m["start"])

    return {
        "moments": moments,
        "remaining": remaining,
        "limit": limit or AI_HOURLY_LIMIT,
    }


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _as_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default
