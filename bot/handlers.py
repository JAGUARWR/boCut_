"""Команды и интерактивный мастер настройки задачи в Telegram."""
from __future__ import annotations

import asyncio
import inspect
import logging
import re
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.filters import Command
from aiogram.types import CallbackQuery, FSInputFile, Message

from bot import clips_store
from bot import keyboards as kb
from bot import worker as bot_worker
from bot.config import (
    BotConfig,
    fix_missing_banner,
    list_banners,
    list_presets,
    load_last_settings,
    load_remote_settings,
    preset_region,
    resolve_bot_banner,
    save_last_settings,
    save_remote_settings,
)
from bot.studio_client import (
    STUDIO_UNAVAILABLE_MESSAGE,
    StudioApiError,
    StudioApiUnavailable,
    StudioClient,
)
from bot.worker import Job, Worker
from core import ai, downloader, paths, publisher, runtime, time_range, webcam_detect
from core.downloader import grab_frame
from core.pipeline import JobConfig
from core.processor import BannerSettings, SplitSettings
from studio.server.db import StudioDB
from utils.diagnostics import sanitize_diagnostic_text
from utils.system_check import PROJECT_ROOT, run_hidden

log = logging.getLogger("bot.handlers")
router = Router()

URL_RE = re.compile(
    r"https?://[^\s<>\"'`]+"
    r"|(?<![A-Za-z0-9_.-])(?:(?:www|m|new)\.)?"
    r"(?:youtube\.com|youtu\.be|twitch\.tv|kick\.com|vk\.com|vk\.ru|vkvideo\.ru)/[^\s<>\"'`]+",
    re.IGNORECASE,
)
_URL_TRAILING_PUNCT = ".,;:!?»…\"'"
_URL_BRACKET_PAIRS = {")": "(", "]": "[", "}": "{"}
# user_id -> clip_id: ждём следующим сообщением свой текст подписи
CAPTION_EDIT: dict[int, str] = {}
PLATFORM_NAMES = {"instagram": "Instagram Reels"}
REELS_ONLY_NOTE = (
    "ℹ️ Автопостинг работает только для Instagram Reels. "
    "В YouTube Shorts и TikTok загружайте готовые файлы вручную для максимальных охватов."
)


def extract_url(text: str) -> str:
    """Достаёт первую http(s)-ссылку из текста, включая youtu.be с ?si= и текст вокруг."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    match = URL_RE.search(raw)
    if match is None:
        return ""
    url = match.group(0)
    if not url.lower().startswith(("http://", "https://")):
        url = "https://" + url
    while url and url[-1] in _URL_TRAILING_PUNCT:
        url = url[:-1]
    while url and url[-1] in _URL_BRACKET_PAIRS:
        closer = url[-1]
        opener = _URL_BRACKET_PAIRS[closer]
        if url.count(opener) < url.count(closer):
            url = url[:-1]
        else:
            break
    url = url.strip()
    try:
        return downloader.normalize_platform_url(url)
    except ValueError:
        return url


@dataclass
class Draft:
    src: str
    settings: dict
    banners: list[str]
    presets: list[str]
    card_id: int | None = None
    view: str = "card"                 # card | banner | presets
    webcam: dict | None = None         # {"t": float, "region": tuple|None}
    busy: bool = False


DRAFTS: dict[int, Draft] = {}


# ============================================================================
# Пульт управления Studio через локальный API (основной режим, когда бот
# запущен из Studio с BOCUT_STUDIO_URL/BOCUT_STUDIO_TOKEN).
# Старый локальный сценарий ниже остаётся рабочим, если Studio API не задан.
# ============================================================================
REMOTE_POLL_INTERVAL = 3.5
REMOTE_PROJECTS_PAGE_SIZE = 8
REMOTE_CLIPS_PAGE_SIZE = 8
# Карточка нарезки должна открываться быстро даже при зависшем/упавшем Studio API.
REMOTE_CARD_FETCH_TIMEOUT = 4.0
REMOTE_CARD_PROGRESS_TEXT = "⏳ Открываю карточку нарезки..."


@dataclass
class RemoteDraft:
    src: str
    user_id: int
    chat_id: int
    message_id: int | None = None
    preset_id: str = ""
    preset_name: str = ""
    crop_mode: str = "blur"
    ai_count: int = 5
    range_start: str = ""
    range_end: str = ""
    subs_enabled: bool = True
    sub_style: str = "Караоке"
    hook_enabled: bool = False
    ai_search: bool = False
    randomize_style_per_clip: bool = False
    retention_random_start: bool = False
    retention_selected: str = kb.DEFAULT_RETENTION_SELECTED
    retention_selected_name: str = kb.DEFAULT_RETENTION_SELECTED_NAME
    sub_outline_enabled: bool = True
    sub_highlight_enabled: bool = True
    presets: list[dict] = field(default_factory=list)
    default_config: dict = field(default_factory=dict)
    retentions: list[dict] = field(default_factory=list)
    note: str = ""
    awaiting_range: bool = False
    busy: bool = False


REMOTE_DRAFTS: dict[int, RemoteDraft] = {}
_REMOTE_TRACK_TASKS: dict[tuple[str, int, str], asyncio.Task] = {}
_REMOTE_CLIP_CACHE: dict[str, dict] = {}
_REMOTE_RETENTION_CHOICES: dict[tuple[int, str], list[dict]] = {}
REPAIR_POLL_INTERVAL = 0.4
REPAIR_MAX_POLLS = 150
_REPAIR_STATES: dict[tuple[int, str], dict] = {}
_AI_SAFE_ACTIONS = frozenset({
    "switch_whisper_small",
    "switch_cpu_render",
    "clear_cache",
    "disable_retention",
    "retry_job",
})
_AI_ACTION_LABELS = {
    "switch_whisper_small": "Переключить Whisper на small",
    "switch_cpu_render": "Переключить рендер на CPU",
    "clear_cache": "Очистить временный кэш",
    "disable_retention": "Выключить залипалку",
    "change_storage_dir": "Сменить папку хранения (вручную в настройках)",
    "retry_job": "Перезапустить задачу",
}
_RANGE_RE = re.compile(r"^\s*([0-9][0-9:.,]*?)\s*[-–—]\s*([0-9][0-9:.,]*)\s*$")


def parse_time_range(text: str) -> tuple[str, str]:
    """Парсит `01:00:00-02:00:00` / `10:00-20:00` в нормализованные границы."""
    m = _RANGE_RE.match(str(text or "").strip())
    if not m:
        raise ValueError(
            "Неверный формат диапазона. Пример: 01:00:00-02:00:00 или 10:00-20:00"
        )
    try:
        start_s, end_s = time_range.normalize_time_range(m.group(1), m.group(2))
    except ValueError as exc:
        raise ValueError(f"Неверный диапазон: {sanitize_diagnostic_text(str(exc))}") from exc
    if start_s is None or end_s is None:
        raise ValueError("Укажите начало и конец диапазона")
    return time_range.format_time_value(start_s), time_range.format_time_value(end_s)


parse_range = parse_time_range
parse_timecode_range = parse_time_range


def _resolve_studio(studio: StudioClient | None) -> StudioClient:
    return studio if studio is not None else StudioClient.from_env()


def _studio_remote_enabled(studio: StudioClient | None) -> bool:
    client = _resolve_studio(studio)
    return bool(getattr(client, "configured", True))


def _friendly_studio_error(exc: BaseException) -> str:
    if isinstance(exc, StudioApiUnavailable):
        return STUDIO_UNAVAILABLE_MESSAGE
    if isinstance(exc, StudioApiError):
        if getattr(exc, "status_code", None) in (502, 503, 504):
            return STUDIO_UNAVAILABLE_MESSAGE
        return f"⚠️ Ошибка Studio API: {sanitize_diagnostic_text(str(exc))}"
    text = str(exc or "").lower()
    if isinstance(exc, (ConnectionError, TimeoutError, OSError)) or any(
        token in text for token in ("connect", "timeout", "refused", "unreachable")
    ):
        return STUDIO_UNAVAILABLE_MESSAGE
    return f"⚠️ Ошибка Studio API: {sanitize_diagnostic_text(str(exc))}"


def _extract_payload(obj, key: str) -> dict:
    inner = getattr(obj, "payload", None)
    if isinstance(inner, dict):
        return dict(inner)
    if isinstance(obj, dict):
        return dict(obj)
    if isinstance(obj, list):
        return {key: list(obj)}
    return {}


async def _call_studio_method(fn, timeout: float | None = None):
    """Вызывает метод StudioClient, передавая короткий timeout, если он поддерживается."""
    if timeout is None:
        return await fn()
    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError):
        signature = None
    if signature is not None:
        parameters = signature.parameters
        if "timeout" in parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters.values()
        ):
            return await fn(timeout=float(timeout))
    return await fn()


async def _fetch_studio_presets(studio, *, timeout: float | None = None) -> list[dict]:
    for name in ("list_presets", "presets", "get_presets"):
        fn = getattr(studio, name, None)
        if not callable(fn):
            continue
        res = await _call_studio_method(fn, timeout)
        payload = _extract_payload(res, "presets")
        if "presets" in payload or isinstance(res, list):
            items = payload.get("presets") if isinstance(payload, dict) else res
            if not isinstance(items, list):
                items = []
            return [dict(item) for item in items if isinstance(item, dict)]
    return []


async def _fetch_studio_assets(studio, *, timeout: float | None = None) -> dict:
    fn = getattr(studio, "list_assets", None)
    if not callable(fn):
        return {}
    try:
        res = await _call_studio_method(fn, timeout)
    except (StudioApiUnavailable, StudioApiError):
        raise
    except AttributeError:
        return {}
    payload = _extract_payload(res, "assets")
    if isinstance(payload.get("assets"), dict):
        return dict(payload["assets"])
    return payload


async def _fetch_projects_payload(studio) -> dict:
    for name in ("get_projects_state", "list_projects", "get_projects"):
        fn = getattr(studio, name, None)
        if not callable(fn):
            continue
        res = await fn()
        payload = _extract_payload(res, "projects")
        if "projects" in payload or "jobs" in payload:
            if "projects" not in payload and isinstance(payload.get("jobs"), list):
                payload["projects"] = payload["jobs"]
            if not isinstance(payload.get("projects"), list):
                payload["projects"] = []
            return payload
    return {"projects": []}


async def _fetch_project_payload(studio, project_id: str) -> dict:
    fn = getattr(studio, "get_project", None)
    if not callable(fn):
        return {}
    res = await fn(str(project_id))
    return _extract_payload(res, "project")


async def _fetch_studio_retentions(studio, *, timeout: float | None = None) -> list[dict]:
    for name in ("list_retentions", "retentions", "get_retentions"):
        fn = getattr(studio, name, None)
        if not callable(fn):
            continue
        res = await _call_studio_method(fn, timeout)
        payload = _extract_payload(res, "retentions")
        items = payload.get("retentions") if isinstance(payload, dict) else res
        if not isinstance(items, list):
            items = []
        return [dict(item) for item in items if isinstance(item, dict)]
    return []


async def _fetch_builtin_retention_presets(studio, *, timeout: float | None = None) -> list[dict]:
    for name in ("list_retention_presets", "retention_presets"):
        fn = getattr(studio, name, None)
        if not callable(fn):
            continue
        res = await _call_studio_method(fn, timeout)
        payload = _extract_payload(res, "presets")
        items = payload.get("presets") if isinstance(payload, dict) else res
        if isinstance(items, list) and items:
            return [dict(item) for item in items if isinstance(item, dict)]
    return kb.builtin_retention_presets()


async def _load_retention_choices(
    studio,
    prefetched_retentions: list[dict] | None = None,
) -> tuple[list[dict], str]:
    choices: list[dict] = []
    seen: set[str] = set()
    note = ""
    if prefetched_retentions is not None:
        items = [dict(item) for item in prefetched_retentions if isinstance(item, dict)]
    else:
        try:
            items = await asyncio.wait_for(
                _fetch_studio_retentions(studio, timeout=REMOTE_CARD_FETCH_TIMEOUT),
                timeout=REMOTE_CARD_FETCH_TIMEOUT + 0.25,
            )
        except Exception as exc:
            items = []
            note = _friendly_studio_error(exc).lstrip("⚠️ ").strip()
    for item in items:
        key = str(item.get("name") or "").strip()
        if not key or key in seen:
            continue
        choices.append({"key": key, "label": key, "kind": "custom"})
        seen.add(key)
    try:
        presets = await asyncio.wait_for(
            _fetch_builtin_retention_presets(studio, timeout=REMOTE_CARD_FETCH_TIMEOUT),
            timeout=REMOTE_CARD_FETCH_TIMEOUT + 0.25,
        )
    except Exception:
        presets = kb.builtin_retention_presets()
    for preset in presets:
        pid = str(preset.get("id") or "").strip()
        if not pid or pid in seen:
            continue
        name = str(preset.get("name") or pid).strip() or pid
        choices.append({"key": pid, "label": name, "kind": "builtin"})
        seen.add(pid)
    return choices, note


def _render_retention_picker(
    choices: list[dict],
    current_key: str,
    current_name: str,
    *,
    title: str,
    back_hint: str,
    settings_mode: bool = False,
    note: str = "",
) -> tuple[str, object]:
    current_label = kb.retention_label(current_key, current_name)
    lines = [title, f"Текущая: {current_label}", ""]
    custom = [c for c in choices if c.get("kind") == "custom"]
    builtin = [c for c in choices if c.get("kind") != "custom"]
    if custom:
        lines.append("🎬 Свои и сгенерированные:")
        for item in custom:
            mark = "✅ " if current_key and item.get("key") == current_key else "• "
            lines.append(f"{mark}{item.get('label')}")
    else:
        lines.append("🎬 Свои и сгенерированные: пока пусто")
    lines.append("")
    lines.append("✨ Встроенные стили:")
    for item in builtin:
        mark = "✅ " if current_key and item.get("key") == current_key else "• "
        lines.append(f"{mark}{item.get('label')}")
    lines.append("")
    lines.append(back_hint)
    if note:
        lines.append("")
        lines.append(f"⚠️ {note}")
    markup = kb.remote_retention_picker_keyboard(
        choices, current_key, settings_mode=settings_mode
    )
    return "\n".join(lines), markup


async def _retention_picker_screen(
    studio,
    user_id: int,
    scope: str,
    current_key: str,
    current_name: str,
    *,
    title: str,
    back_hint: str,
    prefetched_retentions: list[dict] | None = None,
) -> tuple[str, object]:
    choices, note = await _load_retention_choices(
        studio, prefetched_retentions=prefetched_retentions
    )
    _REMOTE_RETENTION_CHOICES[(user_id, scope)] = choices
    text, markup = _render_retention_picker(
        choices,
        current_key,
        current_name,
        title=title,
        back_hint=back_hint,
        settings_mode=(scope == "settings"),
        note=note,
    )
    return text, markup


def _source_bot(source):
    bot = getattr(source, "bot", None)
    if bot is not None:
        return bot
    msg = getattr(source, "message", None)
    return getattr(msg, "bot", None) if msg is not None else None


def _source_chat_id(source) -> int | None:
    msg = getattr(source, "message", None) if not hasattr(source, "chat") else source
    if msg is None:
        msg = source
    chat = getattr(msg, "chat", None)
    cid = getattr(chat, "id", None)
    if cid is not None:
        return int(cid)
    if hasattr(source, "chat") and getattr(getattr(source, "chat", None), "id", None) is not None:
        return int(source.chat.id)
    return None


def _source_message_id(source) -> int | None:
    msg = getattr(source, "message", None) if not hasattr(source, "message_id") else source
    mid = getattr(msg, "message_id", None)
    return int(mid) if mid is not None else None


async def _answer_cb(callback: CallbackQuery, text: str = "", *, show_alert: bool = False) -> None:
    try:
        await callback.answer(text, show_alert=show_alert)
    except Exception:
        try:
            await callback.answer()
        except Exception:
            pass


async def _reply_to_source(source, text: str, reply_markup=None):
    msg = getattr(source, "message", None)
    target = msg if msg is not None and not hasattr(source, "message_id") else (
        source if hasattr(source, "message_id") else msg
    )
    if target is None:
        target = source
    answer = getattr(target, "answer", None)
    if callable(answer):
        try:
            return await answer(text, reply_markup=reply_markup)
        except TypeError:
            return await answer(text)
        except Exception:
            pass
    bot = _source_bot(source) or getattr(target, "bot", None)
    chat_id = _source_chat_id(source)
    if bot is not None and chat_id is not None:
        try:
            return await bot.send_message(chat_id, text, reply_markup=reply_markup)
        except TypeError:
            return await bot.send_message(chat_id, text)
    return None


async def _send_message(source, text: str, reply_markup=None):
    if hasattr(source, "message_id") and not hasattr(source, "message"):
        return await _reply_to_source(source, text, reply_markup)
    bot = _source_bot(source)
    chat_id = _source_chat_id(source)
    if bot is not None and chat_id is not None:
        try:
            return await bot.send_message(chat_id, text, reply_markup=reply_markup)
        except Exception:
            pass
    return await _reply_to_source(source, text, reply_markup)


async def _safe_edit_text(bot, chat_id: int | None, message_id: int | None,
                          text: str, reply_markup=None) -> bool:
    if bot is None or chat_id is None or message_id is None:
        return False
    try:
        await bot.edit_message_text(
            text,
            chat_id=int(chat_id),
            message_id=int(message_id),
            reply_markup=reply_markup,
        )
        return True
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return True
        log.warning("карточка бота не обновлена: %s", exc)
        return False
    except TelegramRetryAfter as exc:
        log.warning("Telegram flood wait: пропускаю правку (%s c)", exc.retry_after)
        return False
    except Exception as exc:
        log.warning("Не удалось обновить сообщение бота: %s", exc)
        return False


def _safe_reason(exc: BaseException) -> str:
    text = " ".join(str(exc or "").split())
    return (text or type(exc).__name__)[:180]


async def _send_progress_message(message: Message):
    """Мгновенный ответ до любых обращений к Studio API/сети."""
    try:
        return await message.answer(REMOTE_CARD_PROGRESS_TEXT)
    except Exception as exc:
        log.warning("Не удалось отправить сообщение ожидания: %s", exc)
        return None


async def _show_card_in_message(message, status_message, text: str, reply_markup=None):
    """Редактирует ранее отправленное сообщение прогресса в карточку; при сбое шлёт новое."""
    bot = getattr(message, "bot", None) or getattr(status_message, "bot", None)
    chat = getattr(message, "chat", None)
    chat_id = getattr(chat, "id", None)
    if chat_id is None:
        chat_id = getattr(getattr(status_message, "chat", None), "id", None)
    message_id = getattr(status_message, "message_id", None)
    if bot is not None and chat_id is not None and message_id is not None:
        if await _safe_edit_text(bot, int(chat_id), int(message_id), text, reply_markup):
            return int(message_id)
    edit_fn = getattr(status_message, "edit_text", None)
    if callable(edit_fn):
        try:
            await edit_fn(text, reply_markup=reply_markup)
            return int(message_id) if message_id is not None else None
        except Exception as exc:
            log.warning("Не удалось отредактировать сообщение прогресса: %s", exc)
    try:
        sent = await message.answer(text, reply_markup=reply_markup)
        return getattr(sent, "message_id", None)
    except Exception as exc:
        log.warning("Не удалось отправить карточку нарезки: %s", exc)
        return None


async def _show_url_error(message, status_message, exc: BaseException) -> None:
    text = f"❌ Не удалось открыть карточку: {_safe_reason(exc)}"
    delivered = await _show_card_in_message(message, status_message, text, None)
    if delivered is None:
        try:
            await message.answer(text)
        except Exception:
            log.exception("Не удалось сообщить пользователю об ошибке карточки нарезки")


async def _edit_or_reply(source, text: str, reply_markup=None) -> None:
    if hasattr(source, "message") or hasattr(source, "data"):
        bot = _source_bot(source)
        chat_id = _source_chat_id(source)
        message_id = _source_message_id(source)
        if message_id is not None and (bot is not None or getattr(getattr(source, "message", None), "edit_text", None)):
            if bot is not None:
                await _safe_edit_text(bot, chat_id, message_id, text, reply_markup)
                return
            edit = getattr(getattr(source, "message", None), "edit_text", None)
            if callable(edit):
                try:
                    await edit(text, reply_markup=reply_markup)
                    return
                except TelegramBadRequest as exc:
                    if "message is not modified" in str(exc).lower():
                        return
                except Exception as exc:
                    log.warning("edit_text не удался: %s", exc)
    await _reply_to_source(source, text, reply_markup)


async def _notify_remote_error(source, exc: BaseException, *, is_callback: bool | None = None) -> str:
    text = _friendly_studio_error(exc)
    log.warning("Studio remote error: %s", exc)
    if is_callback is None:
        is_callback = hasattr(source, "message") and hasattr(source, "answer") and not hasattr(source, "message_id")
    if is_callback:
        await _answer_cb(source, text, show_alert=True)
        try:
            await _reply_to_source(source, text)
        except Exception:
            pass
    else:
        try:
            await source.answer(text)
        except Exception:
            pass
    return text


def remote_card_text(d: RemoteDraft) -> str:
    preset = d.preset_name or d.preset_id or "не выбран"
    rng = (
        f"{d.range_start}-{d.range_end}"
        if d.range_start or d.range_end
        else "весь ролик"
    )
    lines = [
        "🎛 Черновик нарезки",
        f"Источник: {d.src}",
        f"Пресет: {preset}",
        f"Режим кадра: {kb.REMOTE_CROP_TITLES.get(d.crop_mode, d.crop_mode)}",
        f"Клипов: {d.ai_count}",
        f"Диапазон: {rng}",
        f"Субтитры: {'вкл' if d.subs_enabled else 'выкл'}",
        f"Хук: {'вкл' if d.hook_enabled else 'выкл'}",
        f"ИИ-отбор: {'вкл' if d.ai_search else 'выкл'}",
        f"🎲 Разный стиль на клип: {'вкл' if d.randomize_style_per_clip else 'выкл'}",
        "🚀 Запускает нарезку в Studio на ПК.",
    ]
    if d.crop_mode in kb.REMOTE_RETENTION_MODES:
        ret_label = kb.retention_label(d.retention_selected, d.retention_selected_name)
        lines.insert(
            4,
            f"🎮 Залипалка: {ret_label}",
        )
    if d.note:
        lines.append("")
        lines.append(d.note)
    if d.awaiting_range:
        lines.append("✍️ Пришлите диапазон сообщением: 01:00:00-02:00:00 или 10:00-20:00")
    return "\n".join(lines)


def _apply_remote_preset(d: RemoteDraft, preset: dict | None) -> None:
    if not isinstance(preset, dict):
        d.preset_id = ""
        d.preset_name = ""
        return
    d.preset_id = str(preset.get("id") or "")
    d.preset_name = str(preset.get("name") or d.preset_id)
    cfg = preset.get("config") if isinstance(preset.get("config"), dict) else {}
    crop = str(cfg.get("crop_mode") or "")
    if crop in kb.REMOTE_CROP_CYCLE:
        d.crop_mode = crop
    sub_style = str(cfg.get("sub_style") or "")
    if sub_style in ("Караоке", "Фразы", "Выкл"):
        d.sub_style = sub_style
        d.subs_enabled = sub_style != "Выкл"
    if "hook_enabled" in cfg:
        d.hook_enabled = bool(cfg.get("hook_enabled"))
    if "search_engine" in cfg:
        d.ai_search = str(cfg.get("search_engine") or "").lower() == "ai"
    if "randomize_style_per_clip" in cfg:
        d.randomize_style_per_clip = bool(cfg.get("randomize_style_per_clip"))
    if "retention_random_start" in cfg:
        d.retention_random_start = bool(cfg.get("retention_random_start"))
    if "sub_outline_enabled" in cfg:
        d.sub_outline_enabled = bool(cfg.get("sub_outline_enabled"))
    if "sub_highlight_enabled" in cfg:
        d.sub_highlight_enabled = bool(cfg.get("sub_highlight_enabled"))
    if "retention_preset" in cfg:
        ret = str(cfg.get("retention_preset") or "").strip()
        if ret in kb.BUILTIN_RETENTION_LABELS:
            d.retention_selected = ret
            d.retention_selected_name = kb.retention_label(ret)
    elif "retention_video" in cfg or "retention_videos" in cfg:
        ret = str(cfg.get("retention_video") or "").strip()
        if not ret and isinstance(cfg.get("retention_videos"), list):
            ret = next((str(x).strip() for x in cfg["retention_videos"] if str(x or "").strip()), "")
        if ret and ret != "random":
            d.retention_selected = ret
            d.retention_selected_name = kb.retention_label(ret)


def build_remote_job_config(d: RemoteDraft) -> dict:
    """Собирает JSON-конфиг для POST /api/projects из черновика и пресета."""
    config: dict = dict(d.default_config or {})
    preset = next(
        (p for p in d.presets if str(p.get("id") or "") == str(d.preset_id or "")),
        None,
    )
    if isinstance(preset, dict) and isinstance(preset.get("config"), dict):
        config.update(dict(preset["config"]))
    src_low = str(d.src or "").lower()
    source_mode = "stream_vod" if "twitch.tv" in src_low else "video"
    sub_style = str(d.sub_style or config.get("sub_style") or "Караоке")
    if sub_style not in ("Караоке", "Фразы", "Выкл"):
        sub_style = "Караоке"
    if not d.subs_enabled:
        sub_style = "Выкл"
    elif sub_style == "Выкл":
        sub_style = "Караоке"
    config.update(
        {
            "source_mode": source_mode,
            "mode": "local",
            "search_engine": "ai" if d.ai_search else "smart",
            "ai_count": max(1, min(100, int(d.ai_count or 5))),
            "crop_mode": str(d.crop_mode or "blur"),
            "sub_style": sub_style,
            "hook_enabled": bool(d.hook_enabled),
            "sub_outline_enabled": bool(d.sub_outline_enabled),
            "sub_highlight_enabled": bool(d.sub_highlight_enabled),
            "randomize_style_per_clip": bool(d.randomize_style_per_clip),
            "retention_random_start": bool(d.retention_random_start),
            "range_start": str(d.range_start or ""),
            "range_end": str(d.range_end or ""),
        }
    )
    crop = str(config.get("crop_mode") or "")
    if crop in kb.REMOTE_RETENTION_MODES:
        selected = str(getattr(d, "retention_selected", "") or "").strip()
        if not selected:
            preset_ret = str(config.get("retention_preset") or "").strip()
            if preset_ret in kb.BUILTIN_RETENTION_LABELS:
                selected = preset_ret
            else:
                selected = str(config.get("retention_video") or "").strip()
                if not selected and isinstance(config.get("retention_videos"), list):
                    selected = next(
                        (str(x).strip() for x in config["retention_videos"] if str(x or "").strip()),
                        "",
                    )
                if selected == "random":
                    selected = ""
        if not selected:
            selected = kb.DEFAULT_RETENTION_SELECTED
        config["retention_enabled"] = True
        if selected in kb.BUILTIN_RETENTION_LABELS:
            config["retention_preset"] = selected
            config["retention_videos"] = [selected]
            config["retention_video"] = ""
        else:
            config["retention_preset"] = ""
            config["retention_videos"] = [selected]
            config["retention_video"] = selected
    return config


async def _guarded_remote_fetch(label: str, factory, timeout: float):
    try:
        result = await asyncio.wait_for(factory(), timeout=timeout + 0.25)
        return result, None
    except Exception as exc:
        log.warning("Карточка нарезки: не удалось загрузить %s: %s", label, exc)
        return None, exc


def _note_from_remote_error(exc: BaseException) -> str:
    if isinstance(exc, (StudioApiUnavailable, StudioApiError, TimeoutError, ConnectionError, OSError)):
        text = _friendly_studio_error(exc).lstrip("⚠️ ").strip()
    else:
        text = f"Ошибка загрузки настроек Studio: {_safe_reason(exc)}"
    return " ".join(str(text).split())[:180]


async def _fetch_remote_card_data(studio, timeout: float):
    (presets_raw, presets_err), (assets_raw, assets_err), (retentions_raw, retentions_err) = (
        await asyncio.gather(
            _guarded_remote_fetch(
                "пресеты",
                lambda: _fetch_studio_presets(studio, timeout=timeout),
                timeout,
            ),
            _guarded_remote_fetch(
                "ассеты",
                lambda: _fetch_studio_assets(studio, timeout=timeout),
                timeout,
            ),
            _guarded_remote_fetch(
                "залипалки",
                lambda: _fetch_studio_retentions(studio, timeout=timeout),
                timeout,
            ),
        )
    )
    presets = (
        [dict(p) for p in presets_raw if isinstance(p, dict)]
        if isinstance(presets_raw, list)
        else []
    )
    assets = dict(assets_raw) if isinstance(assets_raw, dict) else {}
    retentions = (
        [dict(r) for r in retentions_raw if isinstance(r, dict)]
        if isinstance(retentions_raw, list)
        else []
    )
    notes: list[str] = []
    for exc in (presets_err, assets_err, retentions_err):
        if exc is None:
            continue
        note = _note_from_remote_error(exc)
        if note and note not in notes:
            notes.append(note)
    return presets, assets, retentions, notes


async def _open_remote_draft(
    message: Message,
    studio,
    *,
    src: str | None = None,
    status_message=None,
    fetch_timeout: float | None = None,
) -> None:
    progress = status_message
    if progress is None:
        progress = await _send_progress_message(message)
    url = str(src or extract_url(str(message.text or "")) or str(message.text or "")).strip()
    timeout = float(
        REMOTE_CARD_FETCH_TIMEOUT if fetch_timeout is None else fetch_timeout
    )
    presets, assets, retentions, notes = await _fetch_remote_card_data(studio, timeout)
    if not presets:
        presets = _effective_remote_presets([])
    try:
        remote_defaults = load_remote_settings()
    except Exception as exc:
        log.warning("Не удалось прочитать настройки пульта бота: %s", exc)
        remote_defaults = {}
        note = _note_from_remote_error(exc)
        if note and note not in notes:
            notes.append(note)
    default_config = assets.get("default_config") if isinstance(assets, dict) else {}
    if not isinstance(default_config, dict):
        default_config = {}
    preset_id = str(remote_defaults.get("preset_id") or "")
    preset_name = str(remote_defaults.get("preset_name") or "")
    active_preset = None
    for p in presets:
        if str(p.get("id") or "") == preset_id:
            preset_name = str(p.get("name") or preset_id)
            active_preset = p
            break
    crop_mode = str(remote_defaults.get("remote_crop_mode") or default_config.get("crop_mode") or "blur")
    sub_style = str(default_config.get("sub_style") or "Караоке")
    if isinstance(active_preset, dict) and isinstance(active_preset.get("config"), dict):
        pcfg = active_preset["config"]
        crop_mode = str(pcfg.get("crop_mode") or crop_mode)
        sub_style = str(pcfg.get("sub_style") or sub_style)
    if crop_mode not in kb.REMOTE_CROP_CYCLE:
        crop_mode = "blur"
    if sub_style not in ("Караоке", "Фразы"):
        sub_style = "Караоке"
    user_id = int(message.from_user.id)
    chat_id = int(message.chat.id)
    retention_selected = str(
        remote_defaults.get("retention_selected") or kb.DEFAULT_RETENTION_SELECTED
    )
    retention_selected_name = kb.retention_label(
        retention_selected,
        str(remote_defaults.get("retention_selected_name") or ""),
    )
    note_text = ""
    if notes:
        note_text = (
            "⚠️ " + "; ".join(notes[:3]) + ". Использую настройки по умолчанию."
        )
    d = RemoteDraft(
        src=url,
        user_id=user_id,
        chat_id=chat_id,
        preset_id=preset_id,
        preset_name=preset_name,
        crop_mode=crop_mode,
        ai_count=5,
        subs_enabled=bool(remote_defaults.get("subs_enabled", True)),
        sub_style=sub_style,
        hook_enabled=bool(remote_defaults.get("hook_enabled", False)),
        ai_search=bool(remote_defaults.get("ai_search", False)),
        randomize_style_per_clip=bool(remote_defaults.get("randomize_style_per_clip", False)),
        retention_random_start=bool(remote_defaults.get("retention_random_start", False)),
        retention_selected=retention_selected,
        retention_selected_name=retention_selected_name,
        sub_outline_enabled=bool(remote_defaults.get("sub_outline_enabled", True)),
        sub_highlight_enabled=bool(remote_defaults.get("sub_highlight_enabled", True)),
        presets=presets,
        default_config=default_config,
        retentions=retentions,
        note=note_text,
    )
    text = remote_card_text(d)
    markup = kb.remote_draft_keyboard(d)
    REMOTE_DRAFTS[user_id] = d
    message_id = await _show_card_in_message(message, progress, text, markup)
    if message_id is not None:
        d.message_id = message_id
    elif progress is not None:
        d.message_id = getattr(progress, "message_id", None)


async def _refresh_remote_draft(source, d: RemoteDraft) -> None:
    await _edit_or_reply(source, remote_card_text(d), kb.remote_draft_keyboard(d))


DEFAULT_REMOTE_PRESETS: tuple[dict, ...] = (
    {
        "id": "builtin_game",
        "name": "Игровой: вебка + экран",
        "description": "Сверху вебка, снизу игра; субтитры остаются в нижней зоне",
        "config": {"crop_mode": "split", "cam_top": True, "sub_style": "Караоке"},
    },
    {
        "id": "builtin_retention",
        "name": "Фулл + залипалка",
        "description": "Полный кадр сверху и ролик-залипалка снизу",
        "config": {"crop_mode": "full_retention", "sub_style": "Караоке"},
    },
    {
        "id": "builtin_webcam_blur",
        "name": "Вебка на размытом фоне",
        "description": "Вебка по центру, фон мягко размыт",
        "config": {"crop_mode": "webcam_blur", "cam_top": True, "sub_style": "Караоке"},
    },
    {
        "id": "builtin_center",
        "name": "Подкаст: центр 9:16",
        "description": "Быстрый кроп по центру кадра и фразовые субтитры",
        "config": {"crop_mode": "center", "sub_style": "Фразы"},
    },
    {
        "id": "builtin_blur",
        "name": "Широкий кадр 16:9 на фоне",
        "description": "Вся картинка на размытом фоне, удобно для обзоров",
        "config": {"crop_mode": "blur", "sub_style": "Караоке"},
    },
)


def _effective_remote_presets(presets: list[dict] | None) -> list[dict]:
    if presets:
        return [dict(p) for p in presets if isinstance(p, dict)]
    return [dict(p) for p in DEFAULT_REMOTE_PRESETS]


def _preset_description(preset: dict) -> str:
    desc = str(preset.get("description") or "").strip()
    cfg = preset.get("config") if isinstance(preset.get("config"), dict) else {}
    parts: list[str] = []
    crop = str(cfg.get("crop_mode") or "")
    if crop in kb.REMOTE_CROP_TITLES:
        parts.append(f"кадр: {kb.REMOTE_CROP_TITLES[crop]}")
    sub_style = str(cfg.get("sub_style") or "")
    if sub_style:
        parts.append(f"субтитры: {sub_style}")
    if "ai_count" in cfg:
        try:
            parts.append(f"клипов: {int(cfg['ai_count'])}")
        except (TypeError, ValueError):
            pass
    if "hook_enabled" in cfg:
        parts.append(f"хук: {'вкл' if cfg.get('hook_enabled') else 'выкл'}")
    if "search_engine" in cfg:
        parts.append("ИИ-отбор: вкл" if str(cfg.get("search_engine")).lower() == "ai" else "ИИ-отбор: выкл")
    params = "; ".join(parts)
    if desc and params:
        return f"{desc} ({params})"
    return desc or params or "стандартные настройки нарезки"


def _render_preset_picker(
    presets: list[dict],
    current_id: str,
    page: int,
    *,
    title: str,
    back_hint: str,
    settings_mode: bool = False,
) -> tuple[str, object, int]:
    pool = _effective_remote_presets(presets)
    page_size = kb.REMOTE_PRESET_PAGE_SIZE
    total_pages = max(1, (len(pool) + page_size - 1) // page_size)
    page = max(0, min(int(page), total_pages - 1))
    start = page * page_size
    page_items = pool[start:start + page_size]
    lines = [title]
    if total_pages > 1:
        lines.append(f"Страница {page + 1}/{total_pages} · всего пресетов: {len(pool)}")
    lines.append("")
    if not page_items:
        lines.append("Пресеты не найдены.")
    for preset in page_items:
        pid = str(preset.get("id") or "")
        mark = "✅ " if current_id and pid == current_id else "• "
        name = str(preset.get("name") or pid or "Пресет").strip()
        lines.append(f"{mark}{name} — {_preset_description(preset)}")
    lines.append("")
    lines.append(back_hint)
    markup = kb.remote_preset_picker_keyboard(
        pool,
        current_id,
        page,
        total_pages,
        settings_mode=settings_mode,
    )
    return "\n".join(lines), markup, page


def _render_draft_crops(d: RemoteDraft) -> tuple[str, object]:
    lines = [
        "🖼 Режим кадра",
        f"Текущий: {kb.REMOTE_CROP_TITLES.get(d.crop_mode, d.crop_mode)}",
        "",
    ]
    for mode in kb.REMOTE_CROP_CYCLE:
        mark = "✅ " if mode == d.crop_mode else "• "
        title = kb.REMOTE_CROP_TITLES.get(mode, mode)
        desc = kb.REMOTE_CROP_DESCRIPTIONS.get(mode, "")
        lines.append(f"{mark}{title} ({mode}) — {desc}")
    lines.append("")
    lines.append("Выберите режим кнопкой ниже — он сразу применится к черновику.")
    return "\n".join(lines), kb.remote_crop_picker_keyboard(d.crop_mode)


def _render_draft_counts(d: RemoteDraft) -> tuple[str, object]:
    lines = [
        "🎞 Сколько клипов нарезать?",
        f"Текущее значение: {d.ai_count}",
        "",
        "Выберите количество кнопкой ниже — настройка сразу применится к черновику.",
    ]
    return "\n".join(lines), kb.remote_count_picker_keyboard(d.ai_count)


def _render_settings_crops(settings: dict) -> tuple[str, object]:
    current = str(settings.get("remote_crop_mode") or "blur")
    lines = [
        "🖼 Режим кадра по умолчанию",
        f"Текущий: {kb.REMOTE_CROP_TITLES.get(current, current)}",
        "",
    ]
    for mode in kb.REMOTE_CROP_CYCLE:
        mark = "✅ " if mode == current else "• "
        title = kb.REMOTE_CROP_TITLES.get(mode, mode)
        desc = kb.REMOTE_CROP_DESCRIPTIONS.get(mode, "")
        lines.append(f"{mark}{title} ({mode}) — {desc}")
    lines.append("")
    lines.append("Выберите режим для новых запусков из бота.")
    return "\n".join(lines), kb.remote_crop_picker_keyboard(current, settings_mode=True)


def _project_status_label(status: str) -> str:
    return {
        "queued": "в очереди",
        "running": "выполняется",
        "downloading": "загрузка",
        "transcribing": "речь",
        "rendering": "рендер",
        "ready": "готов",
        "cancelled": "отменён",
        "error": "ошибка",
        "failed": "ошибка",
        "interrupted": "прерван",
    }.get(status, status or "—")


def _render_remote_projects(payload: dict, page: int) -> tuple[str, object, int]:
    projects = [p for p in (payload.get("projects") or []) if isinstance(p, dict)]
    total = len(projects)
    total_pages = max(1, (total + REMOTE_PROJECTS_PAGE_SIZE - 1) // REMOTE_PROJECTS_PAGE_SIZE)
    page = max(0, min(int(page), total_pages - 1))
    active = next(
        (p for p in projects if str(p.get("status") or "") in ("running", "downloading", "transcribing", "rendering")),
        None,
    )
    if active is None:
        active = next((p for p in projects if str(p.get("status") or "") == "queued"), None)
    queued_jobs = payload.get("queued_jobs") if isinstance(payload.get("queued_jobs"), list) else []
    queue_total = payload.get("queue_total")
    if queue_total is None:
        queue_total = len(queued_jobs) or sum(1 for p in projects if str(p.get("status") or "") == "queued")
    lines = ["📋 Проекты и очередь"]
    if active:
        title = str(active.get("title") or active.get("id") or "Задача")
        stage = str(active.get("stage") or _project_status_label(str(active.get("status") or "")))
        pct = round(float(active.get("progress") or 0.0) * 100)
        lines.append(f"Активная задача: {title}")
        lines.append(f"Этап: {stage} · {pct}%")
    else:
        blocking = payload.get("blocking_job")
        if isinstance(blocking, dict) and blocking.get("title"):
            lines.append(f"Активная задача: {blocking.get('title')}")
        else:
            lines.append("Активная задача: нет")
    lines.append(f"В очереди: {int(queue_total or 0)}")
    lines.append("")
    start = page * REMOTE_PROJECTS_PAGE_SIZE
    page_projects = projects[start:start + REMOTE_PROJECTS_PAGE_SIZE]
    if page_projects:
        lines.append(f"Последние проекты ({total}, стр. {page + 1}/{total_pages}):")
        for p in page_projects:
            title = str(p.get("title") or p.get("id") or "Проект")
            status = _project_status_label(str(p.get("status") or ""))
            cnt = p.get("clip_count")
            if cnt is None:
                cnt = p.get("ready_count", 0)
            lines.append(f"• {title} · {status} · {int(cnt or 0)} кл.")
    else:
        lines.append("Проектов пока нет.")
    markup = kb.remote_projects_keyboard(
        page_projects,
        page,
        total_pages,
        active_project_id=str(active.get("id")) if active and active.get("id") else None,
    )
    return "\n".join(lines), markup, page


async def _show_remote_projects(source, studio, page: int = 0, *, edit: bool = False) -> bool:
    try:
        payload = await _fetch_projects_payload(studio)
    except Exception as exc:
        await _notify_remote_error(source, exc, is_callback=edit)
        return False
    text, markup, _ = _render_remote_projects(payload, page)
    if edit:
        await _edit_or_reply(source, text, markup)
    else:
        await _reply_to_source(source, text, markup)
    return True


def _render_remote_project(payload: dict, page: int) -> tuple[str, object]:
    proj = payload.get("project") if isinstance(payload.get("project"), dict) else {}
    clips = payload.get("clips") if isinstance(payload.get("clips"), list) else []
    pid = str(proj.get("id") or "")
    ready = sum(1 for c in clips if isinstance(c, dict) and str(c.get("status") or "") == "ready")
    total_clips = len(clips) or int(proj.get("clip_count") or 0)
    status = _project_status_label(str(proj.get("status") or ""))
    lines = [
        f"📁 Проект: {proj.get('title') or pid}",
        f"Статус: {status}",
    ]
    if proj.get("stage"):
        lines.append(f"Этап: {proj.get('stage')}")
    pct = round(float(proj.get("progress") or 0.0) * 100)
    if proj.get("status") not in ("ready", None, ""):
        lines.append(f"Прогресс: {pct}%")
    lines.append(f"Клипов: {total_clips} (готово {ready})")
    created = str(proj.get("created_at") or "")
    if created:
        lines.append(f"Создан: {created[:16].replace('T', ' ')}")
    if proj.get("error_text"):
        lines.append(f"Ошибка: {str(proj.get('error_text'))[:300]}")
    batch = payload.get("batch_rerender")
    if isinstance(batch, dict) and batch.get("status") in ("queued", "running", "restoring"):
        lines.append(f"Перерендер: {batch.get('stage') or batch.get('status')}")
    failed = str(proj.get("status") or "") in ("error", "failed")
    return "\n".join(lines), kb.remote_project_keyboard(pid, page, failed=failed)


async def _show_remote_project(source, studio, project_id: str, page: int = 0, *, edit: bool = False) -> bool:
    try:
        payload = await _fetch_project_payload(studio, project_id)
    except Exception as exc:
        await _notify_remote_error(source, exc, is_callback=edit)
        return False
    if not payload.get("project") and not payload.get("clips"):
        await _notify_remote_error(source, StudioApiError("Проект не найден"), is_callback=edit)
        return False
    text, markup = _render_remote_project(payload, page)
    if edit:
        await _edit_or_reply(source, text, markup)
    else:
        await _reply_to_source(source, text, markup)
    return True


def _clip_number(clip: dict) -> int:
    raw = clip.get("index_num")
    try:
        return int(raw) + 1
    except (TypeError, ValueError):
        return 1


def _render_remote_clips(payload: dict, page: int) -> tuple[str, object, list[dict]]:
    proj = payload.get("project") if isinstance(payload.get("project"), dict) else {}
    all_clips = [c for c in (payload.get("clips") or []) if isinstance(c, dict)]
    for c in all_clips:
        cid = str(c.get("id") or "")
        if cid:
            _REMOTE_CLIP_CACHE[cid] = c
    total = len(all_clips)
    total_pages = max(1, (total + REMOTE_CLIPS_PAGE_SIZE - 1) // REMOTE_CLIPS_PAGE_SIZE)
    page = max(0, min(int(page), total_pages - 1))
    start = page * REMOTE_CLIPS_PAGE_SIZE
    page_clips = all_clips[start:start + REMOTE_CLIPS_PAGE_SIZE]
    pid = str(proj.get("id") or "")
    lines = [
        f"🎬 Клипы проекта: {proj.get('title') or pid}",
        f"Всего: {total} · стр. {page + 1}/{total_pages}",
    ]
    if not page_clips:
        lines.append("Клипов пока нет.")
    for c in page_clips:
        num = _clip_number(c)
        dur = float(c.get("duration_sec") or 0.0)
        status = _project_status_label(str(c.get("status") or ""))
        title = str(c.get("title") or c.get("hook_text") or "Без названия")
        lines.append(f"#{num} · {dur:.0f} с · {status} · {title[:120]}")
    markup = kb.remote_clips_keyboard(pid, page_clips, page, total_pages)
    return "\n".join(lines), markup, page_clips


async def _show_remote_clips(source, studio, project_id: str, page: int = 0, *, edit: bool = False) -> bool:
    try:
        payload = await _fetch_project_payload(studio, project_id)
    except Exception as exc:
        await _notify_remote_error(source, exc, is_callback=edit)
        return False
    if not payload.get("project") and not payload.get("clips"):
        await _notify_remote_error(source, StudioApiError("Проект не найден"), is_callback=edit)
        return False
    text, markup, _ = _render_remote_clips(payload, page)
    if edit:
        await _edit_or_reply(source, text, markup)
    else:
        await _reply_to_source(source, text, markup)
    return True


async def _send_remote_clip_file(
    bot,
    bot_cfg,
    sysinfo,
    chat_id: int,
    clip: dict,
    *,
    caption: str | None = None,
    reply_markup=None,
):
    path_raw = str(clip.get("mp4_path") or "").strip()
    if not path_raw:
        raise FileNotFoundError("Файл клипа ещё не готов")
    path = Path(path_raw)
    if not path.is_file():
        raise FileNotFoundError(f"Файл клипа не найден на диске: {path.name}")
    max_mb_raw = int(getattr(bot_cfg, "max_upload_mb", 48) or 48)
    max_mb = max(1, min(50, max_mb_raw))
    max_bytes = max_mb * 1024 * 1024
    duration = float(clip.get("duration_sec") or 0.0)
    if duration <= 0:
        try:
            duration = max(
                0.0,
                float(clip.get("end_sec") or 0.0) - float(clip.get("start_sec") or 0.0),
            )
        except (TypeError, ValueError):
            duration = 30.0
    duration = max(1.0, duration)
    send_path = path
    temp_path: Path | None = None
    if path.stat().st_size > max_bytes:
        paths.TEMP_DIR.mkdir(parents=True, exist_ok=True)
        out = paths.TEMP_DIR / f"{path.stem}_tg_remote_{int(time.time() * 1000)}.mp4"
        ffmpeg = str(getattr(sysinfo, "ffmpeg", "ffmpeg") or "ffmpeg")
        encoder = str(getattr(sysinfo, "encoder", "libx264") or "libx264")

        def _compress() -> Path:
            return Path(
                bot_worker.compress_video_for_telegram(
                    path,
                    out,
                    ffmpeg=ffmpeg,
                    duration_sec=duration,
                    encoder=encoder,
                    audio_bitrate="128k",
                    min_bytes=10000,
                    max_bytes=max_bytes,
                    timeout=max(120.0, duration * 6.0),
                    run_fn=run_hidden,
                )
            )

        send_path = Path(await asyncio.to_thread(_compress))
        temp_path = send_path
    try:
        final_size = send_path.stat().st_size
        if final_size > max_bytes:
            raise RuntimeError(
                f"Файл после сжатия занимает {final_size} байт и превышает лимит "
                f"отправки Telegram ({max_bytes} байт)."
            )
        if caption is None:
            num = _clip_number(clip)
            title = str(clip.get("title") or clip.get("hook_text") or f"Клип {num}").strip()
            caption = f"🎬 Клип #{num} · {duration:.0f} с\n{title}"[:1024]
        return await bot.send_document(
            chat_id=int(chat_id),
            document=FSInputFile(send_path),
            caption=caption,
            reply_markup=reply_markup,
        )
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


async def _send_all_project_clips(bot, bot_cfg, sysinfo, chat_id: int, studio, project_id: str) -> tuple[int, int]:
    payload = await _fetch_project_payload(studio, project_id)
    clips = [c for c in (payload.get("clips") or []) if isinstance(c, dict)]
    ready = []
    for c in clips:
        status = str(c.get("status") or "")
        if str(c.get("mp4_path") or "").strip() and (not status or status == "ready"):
            ready.append(c)
    if not ready:
        return 0, len(clips)
    sent = 0
    for clip in ready:
        try:
            await _send_remote_clip_file(bot, bot_cfg, sysinfo, chat_id, clip)
            sent += 1
        except Exception as exc:
            log.warning("Не удалось отправить клип %s: %s", clip.get("id"), exc)
            try:
                await bot.send_message(
                    int(chat_id),
                    f"❌ Клип #{_clip_number(clip)} не отправлен: {sanitize_diagnostic_text(str(exc))}",
                )
            except Exception:
                pass
    return sent, len(clips)


async def _render_remote_status_screen(
    studio,
    *,
    worker: Worker | None = None,
    bot_cfg: BotConfig | None = None,
    sysinfo=None,
) -> tuple[str, object]:
    try:
        health = await studio.health()
        payload = await _fetch_projects_payload(studio)
    except Exception as exc:
        lines = [
            "📊 Статус boCut Studio",
            "Studio API: offline",
            _friendly_studio_error(exc),
        ]
        if worker is not None:
            current = worker.current
            lines.append(f"Локальная задача бота: {current.config.src if current else 'нет'}")
            lines.append(f"Локальная очередь: {worker.queue.qsize()}")
        return "\n".join(lines), kb.status_inline_keyboard()
    if not isinstance(health, dict):
        health = {}
    projects = [p for p in (payload.get("projects") or []) if isinstance(p, dict)]
    active = next(
        (p for p in projects if str(p.get("status") or "") in ("running", "downloading", "transcribing", "rendering")),
        None,
    )
    if active is None:
        active = next((p for p in projects if str(p.get("status") or "") == "queued"), None)
    queued_jobs = payload.get("queued_jobs") if isinstance(payload.get("queued_jobs"), list) else []
    queue_total = payload.get("queue_total")
    if queue_total is None:
        queue_total = len(queued_jobs) or sum(1 for p in projects if str(p.get("status") or "") == "queued")
    free_gb = health.get("free_storage_gb")
    lines = [
        "📊 Статус boCut Studio",
        f"Версия: {health.get('app_version') or '—'}",
        "Studio API: online",
    ]
    if active:
        stage = str(active.get("stage") or _project_status_label(str(active.get("status") or "")))
        pct = round(float(active.get("progress") or 0.0) * 100)
        lines.append(f"Активная задача: {active.get('title') or active.get('id')} ({stage}, {pct}%)")
    else:
        lines.append("Активная задача: нет")
    lines.append(f"В очереди: {int(queue_total or 0)}")
    lines.append(f"Всего проектов: {len(projects)}")
    if free_gb is not None:
        lines.append(f"Свободно на диске (проекты/вывод): {float(free_gb):.1f} ГБ")
    if isinstance(health, dict) and health.get("ffmpeg_ok") is not None:
        lines.append(f"FFmpeg: {'OK' if health.get('ffmpeg_ok') else 'нет'} | NVENC: {'да' if health.get('nvenc') else 'нет'}")
    return "\n".join(lines), kb.status_inline_keyboard()


async def _show_remote_status(
    message: Message,
    studio,
    *,
    worker: Worker | None = None,
    bot_cfg: BotConfig | None = None,
    sysinfo=None,
) -> None:
    text, markup = await _render_remote_status_screen(
        studio, worker=worker, bot_cfg=bot_cfg, sysinfo=sysinfo
    )
    await message.answer(text, reply_markup=markup)


async def _show_remote_settings(source, studio, *, edit: bool = False) -> None:
    settings = load_remote_settings()
    presets: list[dict] = []
    offline_note = ""
    try:
        presets = await _fetch_studio_presets(studio)
    except Exception as exc:
        offline_note = f"\n\n⚠️ {_friendly_studio_error(exc)}"
    presets = _effective_remote_presets(presets)
    preset_name = "не выбран"
    pid = str(settings.get("preset_id") or "")
    if pid:
        for p in presets:
            if str(p.get("id") or "") == pid:
                preset_name = str(p.get("name") or pid)
                break
        else:
            preset_name = str(settings.get("preset_name") or pid)
    crop_mode = str(settings.get("remote_crop_mode") or "blur")
    crop_title = kb.REMOTE_CROP_TITLES.get(crop_mode, crop_mode)
    ret_label = kb.retention_label(
        str(settings.get("retention_selected") or ""),
        str(settings.get("retention_selected_name") or ""),
    )
    toggle_names = [
        ("subs_enabled", "Субтитры"),
        ("sub_outline_enabled", "Обводка субтитров"),
        ("sub_highlight_enabled", "Подсветка слова"),
        ("hook_enabled", "Хуки"),
        ("ai_search", "ИИ-отбор"),
        ("randomize_style_per_clip", "Разный стиль на клип"),
        ("retention_random_start", "Случайный старт залипалки"),
        ("auto_send_clips", "Автоотправка клипов в чат"),
    ]
    lines = [
        "⚙️ Настройки пульта Studio",
        f"📂 Пресет по умолчанию: {preset_name}",
        f"🖼 Режим кадра по умолчанию: {crop_title}",
        f"🎮 Залипалка: {ret_label}",
        "",
        "Тумблеры для новых запусков из бота:",
    ]
    for key, label in toggle_names:
        lines.append(f"{'✅' if bool(settings.get(key)) else '⬜'} {label}: {'вкл' if bool(settings.get(key)) else 'выкл'}")
    text = "\n".join(lines) + offline_note
    markup = kb.remote_settings_keyboard(settings, presets)
    if edit:
        await _edit_or_reply(source, text, markup)
    else:
        await _reply_to_source(source, text, markup)


def _service_ctx(origin: str, project_id: str | None = None, page: int = 0) -> str:
    if origin == "project" and project_id:
        return f"p.{project_id}.{int(page)}"
    if origin == "status":
        return "status"
    return "main"


def _parse_service_ctx(ctx: str) -> tuple[str, str | None, int]:
    raw = str(ctx or "main")
    if raw.startswith("p."):
        rest = raw[2:]
        pid, sep, page_s = rest.rpartition(".")
        if not sep:
            return "project", rest, 0
        page = int(page_s) if page_s.isdigit() else 0
        return "project", pid, page
    if raw == "status":
        return "status", None, 0
    return "main", None, 0


def _service_state_key(source, ctx: str) -> tuple[int, str]:
    chat_id = _source_chat_id(source)
    if chat_id is None:
        chat_id = int(getattr(getattr(source, "from_user", None), "id", 0) or 0)
    return int(chat_id), str(ctx or "main")


def _service_error_text(exc: BaseException) -> str:
    if isinstance(exc, (AttributeError, NotImplementedError)):
        return STUDIO_UNAVAILABLE_MESSAGE
    if isinstance(exc, StudioApiError) and getattr(exc, "status_code", None) == 409:
        raw = str(exc)
        return raw.split(": ", 1)[1] if ": " in raw else "Сейчас выполняется активная задача — повторите позже."
    return _friendly_studio_error(exc)


async def _call_studio(studio, names: tuple[str, ...], *args, **kwargs):
    fn = None
    for name in names:
        candidate = getattr(studio, name, None)
        if callable(candidate):
            fn = candidate
            break
    if fn is None:
        raise StudioApiUnavailable(STUDIO_UNAVAILABLE_MESSAGE)
    try:
        return await fn(*args, **kwargs)
    except TypeError:
        if kwargs:
            return await fn(*args)
        raise


def _latest_error_from_projects(projects: list[dict]) -> tuple[str, str]:
    for proj in projects:
        if not isinstance(proj, dict):
            continue
        status = str(proj.get("status") or "")
        err = str(proj.get("error_text") or "").strip()
        if status in ("error", "failed", "interrupted") or err:
            title = str(proj.get("title") or proj.get("id") or "Проект")
            return title, err or str(proj.get("stage") or _project_status_label(status))
    return "", ""


async def _render_service_screen(studio, ctx: str) -> tuple[str, object]:
    origin, project_id, _page = _parse_service_ctx(ctx)
    lines = ["🛠 Починка и обслуживание", ""]
    online = True
    health: dict = {}
    try:
        raw_health = await _call_studio(studio, ("health", "get_health", "get_status"))
        health = raw_health if isinstance(raw_health, dict) else {}
    except Exception as exc:
        online = False
        lines.append("Статус API: offline")
        lines.append(_service_error_text(exc))
    if online:
        lines.append("Статус API: online")
        lines.append(f"Версия Studio: {health.get('app_version') or '—'}")
        encoder = (
            health.get("encoder_badge")
            or health.get("encoder")
            or ("NVENC" if health.get("nvenc") else "CPU")
        )
        ffmpeg = "OK" if health.get("ffmpeg_ok") else "нет"
        lines.append(f"FFmpeg/GPU: {ffmpeg} · {encoder}")
        lines.append(f"yt-dlp: {health.get('ytdlp_version') or '—'}")
        free_gb = health.get("free_storage_gb")
        if free_gb is not None:
            lines.append(f"Свободно на диске: {float(free_gb):.1f} ГБ")

    project_error = ""
    project_title = ""
    last_error = ""
    try:
        payload = await _fetch_projects_payload(studio)
        projects = [p for p in (payload.get("projects") or []) if isinstance(p, dict)]
        if origin == "project" and project_id:
            proj = next((p for p in projects if str(p.get("id")) == str(project_id)), None)
            if proj is None:
                pp = await _fetch_project_payload(studio, project_id)
                proj = pp.get("project") if isinstance(pp.get("project"), dict) else None
            if isinstance(proj, dict):
                project_title = str(proj.get("title") or project_id)
                status_label = _project_status_label(str(proj.get("status") or ""))
                lines.append(f"Проект: {project_title} ({status_label})")
                project_error = str(proj.get("error_text") or proj.get("stage") or "").strip()
                if project_error:
                    lines.append(f"Ошибка проекта: {project_error[:300]}")
        if not project_error:
            failed_title, failed_err = _latest_error_from_projects(projects)
            if failed_title:
                last_error = failed_err
                lines.append(f"Последняя ошибка: {failed_title} — {failed_err[:260]}")
    except Exception as exc:
        if online:
            lines.append(f"Последняя ошибка: данные проектов недоступны ({_service_error_text(exc)})")
    if not last_error and not project_error:
        lines.append("Последняя ошибка: нет")
    lines.append("")
    if project_id:
        lines.append("Выберите действие: диагностика ИИ знает контекст этого проекта.")
    else:
        lines.append("Выберите действие: диагностика, обновление yt-dlp или очистка temp.")
    return "\n".join(lines), kb.repair_menu_keyboard(ctx)


async def _show_service_screen(source, studio, ctx: str = "main", *, edit: bool = False) -> None:
    try:
        text, markup = await _render_service_screen(studio, ctx)
    except Exception as exc:
        await _notify_remote_error(source, exc, is_callback=edit)
        return
    if edit:
        await _edit_or_reply(source, text, markup)
    else:
        await _reply_to_source(source, text, markup)


def _normalize_ai_action_items(status: dict) -> list[dict]:
    items: list[dict] = []
    raw_items = status.get("action_items") if isinstance(status.get("action_items"), list) else []
    if raw_items:
        for raw in raw_items:
            if not isinstance(raw, dict):
                continue
            action_id = str(raw.get("id") or "").strip()
            if not action_id or any(x["id"] == action_id for x in items):
                continue
            safe = raw.get("safe")
            if not isinstance(safe, bool):
                safe = action_id in _AI_SAFE_ACTIONS
            items.append({
                "id": action_id,
                "label": str(raw.get("label") or _AI_ACTION_LABELS.get(action_id, action_id)),
                "safe": safe,
            })
        return items
    raw_actions = status.get("actions") if isinstance(status.get("actions"), list) else []
    for raw in raw_actions:
        action_id = str(raw or "").strip()
        if not action_id or any(x["id"] == action_id for x in items):
            continue
        items.append({
            "id": action_id,
            "label": _AI_ACTION_LABELS.get(action_id, action_id),
            "safe": action_id in _AI_SAFE_ACTIONS,
        })
    return items


def _render_ai_summary(ctx: str, state: dict, status: dict) -> tuple[str, object]:
    title = str(state.get("title") or status.get("title") or "Причина не определена").strip()
    explanation = str(state.get("explanation") or status.get("explanation") or "").strip()
    actions = list(state.get("actions") or [])
    project_id = str(state.get("project_id") or status.get("project_id") or "")
    project_title = str(state.get("project_title") or status.get("project_title") or "")
    lines = ["🛠 Починка с ИИ — результат"]
    if project_title:
        lines.append(f"Проект: {project_title}")
    lines.extend(["", "Что именно сломалось:", title or "Причина не определена"])
    if explanation:
        lines.extend(["", explanation[:1600]])
    if actions:
        lines.extend(["", "Предлагаемые шаги и автофиксы ИИ:"])
        for item in actions:
            if item.get("safe"):
                lines.append(f"• {item.get('label')} — безопасный автофикс")
            else:
                lines.append(f"• {item.get('label')} — требует ручного действия")
    else:
        lines.extend(["", "ИИ не предложил автоматических действий — проверьте подробную диагностику ПК."])
    remaining = status.get("remaining")
    if remaining is not None:
        limit = status.get("limit") or 12
        lines.extend(["", f"Осталось запросов ИИ: {remaining} из {limit}"])
    markup = kb.repair_summary_keyboard(ctx, actions, project_id=project_id)
    return "\n".join(lines), markup


async def _service_ai_run(callback: CallbackQuery, studio, ctx: str) -> None:
    _origin, pid_from_ctx, _page = _parse_service_ctx(ctx)
    key = _service_state_key(callback, ctx)
    await _answer_cb(callback, "🤖 Запускаю диагностику ИИ…")
    await _edit_or_reply(
        callback,
        "🤖 Анализирую логи и причину сбоя...\n⏳ Диагностика ИИ выполняется…",
        kb.repair_back_keyboard(ctx),
    )
    try:
        if pid_from_ctx:
            start_res = await _call_studio(
                studio, ("start_ai_repair", "ai_repair_start", "start_repair_ai"),
                project_id=pid_from_ctx,
            )
        else:
            start_res = await _call_studio(
                studio, ("start_ai_repair", "ai_repair_start", "start_repair_ai")
            )
    except Exception as exc:
        await _edit_or_reply(
            callback,
            f"❌ Не удалось запустить диагностику ИИ:\n{_service_error_text(exc)}",
            kb.repair_back_keyboard(ctx),
        )
        return
    start_res = start_res if isinstance(start_res, dict) else {}
    job_id = str(start_res.get("job_id") or start_res.get("id") or "").strip()
    status: dict = {}
    if job_id and start_res.get("status") in ("done", "error", "cancelled") and (
        start_res.get("title") or start_res.get("explanation") or start_res.get("error")
    ):
        status = start_res
    elif job_id:
        final_status: dict | None = None
        for attempt in range(REPAIR_MAX_POLLS):
            try:
                raw_status = await _call_studio(
                    studio,
                    ("get_ai_repair_status", "ai_repair_status", "get_repair_ai_status"),
                    job_id,
                )
            except Exception as exc:
                await _edit_or_reply(
                    callback,
                    f"❌ Диагностика ИИ прервалась:\n{_service_error_text(exc)}",
                    kb.repair_back_keyboard(ctx),
                )
                return
            status = raw_status if isinstance(raw_status, dict) else {}
            st = str(status.get("status") or "running")
            if st in ("done", "error", "cancelled"):
                final_status = status
                break
            if attempt + 1 < REPAIR_MAX_POLLS:
                await asyncio.sleep(REPAIR_POLL_INTERVAL)
        if final_status is None:
            await _edit_or_reply(
                callback,
                "⏳ Диагностика ИИ всё ещё выполняется. Откройте экран починки чуть позже.",
                kb.repair_back_keyboard(ctx),
            )
            return
        status = final_status
    else:
        status = start_res

    st = str(status.get("status") or ("done" if (status.get("title") or status.get("explanation") or status.get("actions")) else ""))
    if st in ("error", "cancelled"):
        err = str(status.get("error") or "Диагностика ИИ завершилась ошибкой")
        await _edit_or_reply(
            callback,
            f"❌ Не удалось выполнить диагностику ИИ:\n{err}",
            kb.repair_back_keyboard(ctx),
        )
        return
    if st != "done":
        err = str(status.get("error") or "Studio не вернул результат диагностики ИИ")
        await _edit_or_reply(
            callback,
            f"❌ Не удалось выполнить диагностику ИИ:\n{err}",
            kb.repair_back_keyboard(ctx),
        )
        return
    actions = _normalize_ai_action_items(status)
    project_id = str(status.get("project_id") or pid_from_ctx or "")
    project_title = str(status.get("project_title") or "")
    state = {
        "job_id": job_id,
        "project_id": project_id,
        "project_title": project_title,
        "title": str(status.get("title") or "").strip(),
        "explanation": str(status.get("explanation") or "").strip(),
        "actions": actions,
    }
    _REPAIR_STATES[key] = state
    text, markup = _render_ai_summary(ctx, state, status)
    await _edit_or_reply(callback, text, markup)


async def _service_ytdlp_run(callback: CallbackQuery, studio, ctx: str) -> None:
    await _answer_cb(callback, "🔄 Обновляю yt-dlp…")
    await _edit_or_reply(
        callback,
        "🔄 Обновляю yt-dlp на ПК…\n⏳ Это может занять до минуты.",
        kb.repair_back_keyboard(ctx),
    )
    try:
        res = await _call_studio(studio, ("update_ytdlp", "update_ytdlp_binary"))
    except Exception as exc:
        await _edit_or_reply(
            callback,
            f"❌ Не удалось обновить yt-dlp:\n{_service_error_text(exc)}",
            kb.service_result_keyboard(ctx),
        )
        return
    res = res if isinstance(res, dict) else {}
    version = str(res.get("version") or "").strip()
    updated = bool(res.get("updated"))
    already_latest = bool(res.get("already_latest"))
    if already_latest or (not updated and res.get("updated") is False and version):
        text = f"✅ yt-dlp уже актуальной версии: {version}"
    elif updated or version:
        text = f"✅ yt-dlp обновлён до версии {version or '?'}"
    else:
        text = f"✅ {res.get('message') or 'yt-dlp обновлён'}"
    await _edit_or_reply(callback, text, kb.service_result_keyboard(ctx))


async def _service_clean_prompt(callback: CallbackQuery, ctx: str) -> None:
    await _answer_cb(callback, "")
    await _edit_or_reply(
        callback,
        "🧹 Очистить временные файлы на ПК?\n\n"
        "Будут удалены только временные файлы Studio. Очистка недоступна во время активного рендера.",
        kb.clean_confirm_keyboard(ctx),
    )


async def _service_clean_yes(callback: CallbackQuery, studio, ctx: str) -> None:
    await _answer_cb(callback, "🧹 Очищаю временные файлы…")
    try:
        res = await _call_studio(
            studio, ("clean_temp_files", "clean_temp", "clear_temp_files")
        )
    except Exception as exc:
        detail = _service_error_text(exc)
        text = f"❌ Не удалось очистить временные файлы:\n{detail}"
        if "активная задача" not in detail.lower() and "рендер" not in detail.lower():
            text = f"❌ Не удалось очистить временные файлы:\n{detail}"
        await _edit_or_reply(callback, text, kb.service_result_keyboard(ctx))
        return
    res = res if isinstance(res, dict) else {}
    freed_mb = res.get("freed_mb")
    if freed_mb is None and res.get("freed_bytes") is not None:
        try:
            freed_mb = float(res.get("freed_bytes") or 0) / (1024 * 1024)
        except (TypeError, ValueError):
            freed_mb = None
    if freed_mb is not None:
        text = f"🧹 Временные файлы очищены: освобождено {float(freed_mb):.1f} МБ."
        removed = res.get("removed_files")
        if isinstance(removed, int):
            text += f"\nУдалено файлов: {removed}."
    else:
        text = f"🧹 {res.get('message') or 'Временные файлы очищены.'}"
    await _edit_or_reply(callback, text, kb.service_result_keyboard(ctx))


async def _service_info_run(callback: CallbackQuery, studio, ctx: str) -> None:
    await _answer_cb(callback, "📋 Собираю диагностику…")
    lines = ["📋 Подробная диагностика ПК", ""]
    online = True
    health: dict = {}
    try:
        raw_health = await _call_studio(studio, ("health", "get_health", "get_status"))
        health = raw_health if isinstance(raw_health, dict) else {}
    except Exception as exc:
        online = False
        lines.append("Статус API: offline")
        lines.append(_service_error_text(exc))
    if online:
        encoder = (
            health.get("encoder_badge")
            or health.get("encoder")
            or ("NVENC" if health.get("nvenc") else "CPU")
        )
        lines.extend([
            f"Версия Studio: {health.get('app_version') or '—'}",
            f"Энкодер: {encoder}",
            f"FFmpeg: {'OK' if health.get('ffmpeg_ok') else 'нет'}",
            f"yt-dlp: {health.get('ytdlp_version') or '—'}",
        ])
        if health.get("free_storage_gb") is not None:
            lines.append(f"Свободно на диске (хранение): {float(health.get('free_storage_gb')):.1f} ГБ")
        if health.get("free_system_gb") is not None:
            lines.append(f"Свободно на системном диске: {float(health.get('free_system_gb')):.1f} ГБ")
    errors: list[str] = []
    projects: list[dict] = []
    try:
        payload = await _fetch_projects_payload(studio)
        projects = [p for p in (payload.get("projects") or []) if isinstance(p, dict)]
    except Exception:
        if online:
            projects = []
    for proj in projects:
        status = str(proj.get("status") or "")
        err = str(proj.get("error_text") or "").strip()
        if status in ("error", "failed", "interrupted") or err:
            title = str(proj.get("title") or proj.get("id") or "Проект")
            errors.append(f"• {title}: {(err or _stage_text(proj) or 'ошибка')[:180]}")
        if len(errors) >= 3:
            break
    lines.append("")
    if errors:
        lines.append("Последние ошибки:")
        lines.extend(errors)
    else:
        lines.append("Последние ошибки: нет")
    await _edit_or_reply(callback, "\n".join(lines), kb.service_result_keyboard(ctx))


def _stage_text(proj: dict) -> str:
    return str(proj.get("stage") or _project_status_label(str(proj.get("status") or ""))).strip()


async def _service_apply_prompt(callback: CallbackQuery, ctx: str, action_id: str) -> None:
    key = _service_state_key(callback, ctx)
    state = _REPAIR_STATES.get(key)
    if not state:
        await _answer_cb(callback, "Диагностика устарела — запустите ИИ-диагностику заново.", show_alert=True)
        return
    actions = state.get("actions") or []
    item = next((a for a in actions if a.get("id") == action_id), None)
    if item is None:
        await _answer_cb(callback, "Действие не найдено в результате диагностики.", show_alert=True)
        return
    if not item.get("safe"):
        await _answer_cb(callback, "Опасное действие нельзя применить автоматически.", show_alert=True)
        return
    await _answer_cb(callback, "")
    text = (
        "⚡ Применить фикс ИИ?\n\n"
        f"Действие: {item.get('label') or action_id}\n"
        "Это безопасный автофикс — он будет выполнен на ПК. Продолжить?"
    )
    await _edit_or_reply(callback, text, kb.ai_fix_confirm_keyboard(ctx, action_id))


async def _service_apply_yes(callback: CallbackQuery, studio, ctx: str, action_id: str) -> None:
    key = _service_state_key(callback, ctx)
    state = _REPAIR_STATES.get(key)
    if not state:
        await _answer_cb(callback, "Диагностика устарела — запустите ИИ-диагностику заново.", show_alert=True)
        return
    actions = state.get("actions") or []
    item = next((a for a in actions if a.get("id") == action_id), None)
    if item is None or not item.get("safe") or action_id not in _AI_SAFE_ACTIONS:
        await _answer_cb(callback, "Опасное или неизвестное действие не выполнено.", show_alert=True)
        return
    await _answer_cb(callback, "⚡ Применяю фикс ИИ…")
    project_id = str(state.get("project_id") or "")
    try:
        res = await _call_studio(
            studio, ("apply_ai_action", "ai_action", "run_ai_action"),
            action_id, project_id or None,
        )
    except Exception as exc:
        await _edit_or_reply(
            callback,
            f"❌ Не удалось применить фикс ИИ:\n{_service_error_text(exc)}",
            kb.repair_summary_keyboard(ctx, actions, project_id=project_id),
        )
        return
    res = res if isinstance(res, dict) else {}
    message = str(res.get("message") or "Готово").strip()
    lines = [
        "✅ Фикс ИИ применён",
        f"Действие: {item.get('label') or action_id}",
        message,
    ]
    if project_id:
        lines.append("")
        lines.append("Если проект упал — нажмите «🔁 Перезапустить проект после починки».")
    await _edit_or_reply(
        callback,
        "\n".join(lines),
        kb.repair_summary_keyboard(ctx, [], project_id=project_id),
    )


async def _service_restart(callback: CallbackQuery, studio, ctx: str) -> None:
    key = _service_state_key(callback, ctx)
    state = _REPAIR_STATES.get(key) or {}
    origin, pid_from_ctx, _page = _parse_service_ctx(ctx)
    project_id = str(state.get("project_id") or pid_from_ctx or "").strip()
    if not project_id:
        await _answer_cb(callback, "Проект не выбран — откройте починку из карточки упавшего проекта.", show_alert=True)
        return
    fn = getattr(studio, "resume_project", None) or getattr(studio, "restart_project", None)
    if not callable(fn):
        await _answer_cb(callback, STUDIO_UNAVAILABLE_MESSAGE, show_alert=True)
        return
    await _answer_cb(callback, "🔁 Перезапускаю проект…")
    try:
        res = await fn(project_id, restart=False)
    except TypeError:
        try:
            res = await fn(project_id)
        except Exception as exc:
            await _edit_or_reply(
                callback,
                f"❌ Не удалось перезапустить проект:\n{_service_error_text(exc)}",
                kb.service_result_keyboard(ctx),
            )
            return
    except Exception as exc:
        await _edit_or_reply(
            callback,
            f"❌ Не удалось перезапустить проект:\n{_service_error_text(exc)}",
            kb.service_result_keyboard(ctx),
        )
        return
    res = res if isinstance(res, dict) else {}
    proj = res.get("project") if isinstance(res.get("project"), dict) else {}
    title = str(proj.get("title") or state.get("project_title") or project_id)
    status_label = _project_status_label(str(proj.get("status") or "queued"))
    await _edit_or_reply(
        callback,
        f"🔁 Проект перезапущен: {title}\nСтатус: {status_label}",
        kb.service_result_keyboard(ctx),
    )


async def _service_back(
    callback: CallbackQuery,
    studio,
    ctx: str,
    *,
    worker: Worker | None = None,
    bot_cfg: BotConfig | None = None,
    sysinfo=None,
) -> None:
    origin, project_id, page = _parse_service_ctx(ctx)
    if origin == "project" and project_id:
        ok = await _show_remote_project(callback, studio, project_id, page, edit=True)
        if ok:
            await _answer_cb(callback, "")
        return
    if origin == "status":
        text, markup = await _render_remote_status_screen(
            studio, worker=worker, bot_cfg=bot_cfg, sysinfo=sysinfo
        )
        await _edit_or_reply(callback, text, markup)
        await _answer_cb(callback, "")
        return
    await _answer_cb(callback, "")
    await _send_message(
        callback,
        "🏠 Главное меню\nВыберите действие на клавиатуре ниже.",
        kb.main_menu_keyboard(),
    )


async def _service_callback(
    callback: CallbackQuery,
    data: str,
    *,
    studio: StudioClient | None = None,
    worker: Worker | None = None,
    bot_cfg: BotConfig | None = None,
    sysinfo=None,
) -> bool:
    parts = str(data or "").split(":")
    if not parts or parts[0] != "rep":
        return False
    action = parts[1] if len(parts) > 1 else ""
    ctx = parts[2] if len(parts) > 2 and parts[2] else "main"
    extra = parts[3] if len(parts) > 3 else ""
    client = _resolve_studio(studio)
    if action in ("open", "menu"):
        await _show_service_screen(callback, client, ctx, edit=True)
        await _answer_cb(callback, "")
        return True
    if action == "ai":
        await _service_ai_run(callback, client, ctx)
        return True
    if action == "ytdlp":
        await _service_ytdlp_run(callback, client, ctx)
        return True
    if action == "clean":
        await _service_clean_prompt(callback, ctx)
        return True
    if action == "cleanyes":
        await _service_clean_yes(callback, client, ctx)
        return True
    if action == "info":
        await _service_info_run(callback, client, ctx)
        return True
    if action == "apply":
        await _service_apply_prompt(callback, ctx, extra)
        return True
    if action == "applyyes":
        await _service_apply_yes(callback, client, ctx, extra)
        return True
    if action == "restart":
        await _service_restart(callback, client, ctx)
        return True
    if action == "back":
        await _service_back(
            callback, client, ctx, worker=worker, bot_cfg=bot_cfg, sysinfo=sysinfo
        )
        return True
    await _answer_cb(callback, "Неизвестное действие починки")
    return True


async def track_remote_project(
    bot,
    studio,
    chat_id: int,
    project_id: str,
    status_message_id: int | None,
    *,
    bot_cfg=None,
    sysinfo=None,
    auto_send: bool = False,
    poll_interval: float | None = None,
) -> None:
    interval = REMOTE_POLL_INTERVAL if poll_interval is None else max(0.0, float(poll_interval))
    last_text = ""
    failures = 0
    while True:
        try:
            payload = await _fetch_project_payload(studio, project_id)
            failures = 0
        except Exception as exc:
            failures += 1
            if failures >= 2:
                text = f"⚠️ {_friendly_studio_error(exc)}"
                if text != last_text:
                    await _safe_edit_text(bot, chat_id, status_message_id, text)
                    last_text = text
                return
            if interval > 0:
                await asyncio.sleep(interval)
            continue
        proj = payload.get("project") if isinstance(payload.get("project"), dict) else {}
        clips = payload.get("clips") if isinstance(payload.get("clips"), list) else []
        status = str(proj.get("status") or "")
        stage = str(proj.get("stage") or _project_status_label(status))
        pct = round(float(proj.get("progress") or 0.0) * 100)
        title = str(proj.get("title") or "Задача")
        if status == "ready":
            count = len(clips) or int(proj.get("clip_count") or 0)
            text = f"✅ Готово: {title}\nКлипов: {count}"
            await _safe_edit_text(
                bot, chat_id, status_message_id, text, kb.remote_result_keyboard(project_id)
            )
            if auto_send and bot_cfg is not None and sysinfo is not None:
                try:
                    sent, total_clips = await _send_all_project_clips(
                        bot, bot_cfg, sysinfo, chat_id, studio, project_id
                    )
                    await bot.send_message(
                        int(chat_id),
                        f"📤 Автоотправка: {sent}/{total_clips} клип(ов) отправлено.",
                    )
                except Exception as exc:
                    log.warning("Автоотправка клипов не удалась: %s", exc)
            return
        if status in ("cancelled", "error", "failed", "interrupted"):
            label = {
                "cancelled": "⛔ Отменено",
                "interrupted": "⏸ Прервано",
            }.get(status, "❌ Ошибка")
            err = str(proj.get("error_text") or stage or "").strip()
            text = f"{label}: {title}" + (f"\n{err}" if err else "")
            if status in ("error", "failed"):
                markup = kb.failed_project_keyboard(project_id)
            elif status == "interrupted":
                markup = kb.remote_result_keyboard(project_id)
            else:
                markup = None
            if text != last_text:
                await _safe_edit_text(bot, chat_id, status_message_id, text, markup)
                last_text = text
            return
        text = f"⏳ {title}\nЭтап: {stage}\nПрогресс: {pct}%"
        if status == "queued":
            text += "\nОжидает слот рендера…"
        if text != last_text:
            await _safe_edit_text(
                bot, chat_id, status_message_id, text, kb.remote_job_keyboard(project_id)
            )
            last_text = text
        if interval > 0:
            await asyncio.sleep(interval)
        else:
            await asyncio.sleep(0)


async def track_remote_batch(
    bot,
    studio,
    chat_id: int,
    project_id: str,
    status_message_id: int | None,
    *,
    poll_interval: float | None = None,
) -> None:
    interval = REMOTE_POLL_INTERVAL if poll_interval is None else max(0.0, float(poll_interval))
    last_text = ""
    failures = 0
    while True:
        batch: dict = {}
        try:
            fn = getattr(studio, "get_batch_rerender_status", None)
            if callable(fn):
                res = await fn(project_id)
                res_payload = _extract_payload(res, "batch")
                candidate = res_payload.get("batch") if isinstance(res_payload.get("batch"), dict) else res_payload
                if isinstance(candidate, dict) and candidate.get("status"):
                    batch = candidate
            if not batch:
                payload = await _fetch_project_payload(studio, project_id)
                candidate = payload.get("batch_rerender")
                if isinstance(candidate, dict):
                    batch = candidate
            failures = 0
        except Exception as exc:
            failures += 1
            if failures >= 2:
                text = f"⚠️ {_friendly_studio_error(exc)}"
                if text != last_text:
                    await _safe_edit_text(bot, chat_id, status_message_id, text)
                    last_text = text
                return
            if interval > 0:
                await asyncio.sleep(interval)
            continue
        status = str(batch.get("status") or "")
        stage = str(batch.get("stage") or _project_status_label(status))
        done = int(batch.get("done") or 0)
        total = int(batch.get("total") or 0)
        if status in ("queued", "running", "restoring"):
            text = f"🎲 Случайный стиль + перерендер\n{stage} ({done}/{total})"
            if text != last_text:
                await _safe_edit_text(
                    bot, chat_id, status_message_id, text, kb.remote_batch_keyboard(project_id)
                )
                last_text = text
            if interval > 0:
                await asyncio.sleep(interval)
            else:
                await asyncio.sleep(0)
            continue
        if status == "done":
            text = f"✅ Перерендер завершён: {done}/{total}"
            if total == 0:
                text = "✅ Перерендер завершён."
            await _safe_edit_text(
                bot, chat_id, status_message_id, text, kb.remote_result_keyboard(project_id)
            )
            return
        if status == "cancelled":
            await _safe_edit_text(
                bot, chat_id, status_message_id,
                f"⏹ Перерендер отменён ({done}/{total})", None,
            )
            return
        if status in ("error", "failed"):
            err = str(batch.get("error_text") or stage or "").strip()
            await _safe_edit_text(
                bot, chat_id, status_message_id,
                "❌ Ошибка перерендера" + (f": {err}" if err else ""), None,
            )
            return
        if not batch:
            # API вернул пустой статус — не зацикливаемся бесконечно.
            return
        if interval > 0:
            await asyncio.sleep(interval)
        else:
            await asyncio.sleep(0)


def _spawn_remote_tracker(key: tuple[str, int, str], coro) -> asyncio.Task:
    old = _REMOTE_TRACK_TASKS.get(key)
    if old is not None and not old.done():
        old.cancel()
    task = asyncio.create_task(coro)
    _REMOTE_TRACK_TASKS[key] = task

    def _done(t: asyncio.Task) -> None:
        if _REMOTE_TRACK_TASKS.get(key) is t:
            _REMOTE_TRACK_TASKS.pop(key, None)

    task.add_done_callback(_done)
    return task


async def _remote_launch_draft(callback: CallbackQuery, d: RemoteDraft, studio, *, bot_cfg=None, sysinfo=None) -> None:
    if d.busy:
        await _answer_cb(callback, "Запуск уже выполняется…")
        return
    d.busy = True
    # Отвечаем на callback сразу, не дожидаясь POST /api/projects.
    await _answer_cb(callback, "🚀 Запускаю нарезку…")
    try:
        config = build_remote_job_config(d)
        preset = next(
            (p for p in d.presets if str(p.get("id") or "") == str(d.preset_id or "")),
            None,
        )
        title = ""
        if isinstance(preset, dict) and preset.get("name"):
            title = f"{preset.get('name')} — нарезка"
        res = await studio.create_project(d.src, config, title=title or None)
    except Exception as exc:
        d.busy = False
        await _notify_remote_error(callback, exc, is_callback=True)
        return
    d.busy = False
    proj = res.get("project") if isinstance(res.get("project"), dict) else {}
    project_id = str(proj.get("id") or res.get("project_id") or "")
    if not project_id:
        await _answer_cb(callback, "Studio не вернул ID проекта", show_alert=True)
        await _reply_to_source(callback, "❌ Не удалось запустить проект: Studio API не вернул ID проекта.")
        return
    project_title = str(proj.get("title") or title or "Нарезка")
    REMOTE_DRAFTS.pop(d.user_id, None)
    await _edit_or_reply(callback, f"🚀 Запущено: {project_title}\nОтслеживаю прогресс…")
    try:
        status_msg = await _send_message(
            callback, "⏳ Задача запущена…", kb.remote_job_keyboard(project_id)
        )
    except Exception:
        status_msg = None
    status_mid = getattr(status_msg, "message_id", None)
    chat_id = _source_chat_id(callback) or d.chat_id
    remote_defaults = load_remote_settings()
    _spawn_remote_tracker(
        ("job", int(chat_id), project_id),
        track_remote_project(
            _source_bot(callback),
            studio,
            int(chat_id),
            project_id,
            status_mid,
            bot_cfg=bot_cfg,
            sysinfo=sysinfo,
            auto_send=bool(remote_defaults.get("auto_send_clips", False)),
        ),
    )


async def _remote_randomize_callback(callback: CallbackQuery, studio, project_id: str | None,
                                     bot_cfg=None, sysinfo=None) -> None:
    if not project_id:
        await _answer_cb(callback, "Не указан проект", show_alert=True)
        return
    await _answer_cb(callback, "🎲 Назначаю случайные стили…")
    try:
        res = await studio.randomize_styles(project_id, rerender=True)
    except Exception as exc:
        await _notify_remote_error(callback, exc, is_callback=True)
        return
    updated = int(res.get("updated") or 0) if isinstance(res, dict) else 0
    batch = res.get("batch") if isinstance(res, dict) and isinstance(res.get("batch"), dict) else None
    text = f"🎲 Случайные стили назначены: {updated} клип(ов)."
    if batch:
        status = str(batch.get("status") or "")
        if status in ("queued", "running", "restoring"):
            text += "\nПеререндер запущен — слежу за прогрессом."
        elif status == "done":
            text += "\nПеререндер уже завершён."
        elif status in ("error", "failed"):
            text += f"\n❌ Ошибка перерендера: {batch.get('error_text') or batch.get('stage') or ''}"
        else:
            text += "\nПеререндер запущен."
    else:
        text += "\nПеререндер запущен."
    markup = kb.remote_batch_keyboard(project_id) if batch and str(batch.get("status") or "") in (
        "queued", "running", "restoring"
    ) else kb.remote_result_keyboard(project_id)
    msg = await _send_message(callback, text, markup)
    if batch and str(batch.get("status") or "") in ("queued", "running", "restoring"):
        mid = getattr(msg, "message_id", None)
        chat_id = _source_chat_id(callback)
        if chat_id is not None:
            _spawn_remote_tracker(
                ("batch", int(chat_id), project_id),
                track_remote_batch(_source_bot(callback), studio, int(chat_id), project_id, mid),
            )


async def _remote_cancel_callback(callback: CallbackQuery, studio, project_id: str | None) -> None:
    if not project_id:
        await _answer_cb(callback, "Не указан проект", show_alert=True)
        return
    await _answer_cb(callback, "⏹ Останавливаю…")
    try:
        await studio.cancel_project(project_id)
    except Exception as exc:
        await _notify_remote_error(callback, exc, is_callback=True)
        return
    await _send_message(callback, f"⏹ Отмена запрошена для проекта {project_id}.")


async def _remote_delete_callback(callback: CallbackQuery, studio, project_id: str, page: int, confirmed: bool) -> None:
    if not confirmed:
        await _answer_cb(callback, "Отмена")
        await _send_message(callback, "Удаление отменено.")
        return
    await _answer_cb(callback, "🗑 Удаляю…")
    try:
        await studio.delete_project(project_id)
    except Exception as exc:
        await _notify_remote_error(callback, exc, is_callback=True)
        return
    await _send_message(callback, "🗑 Проект удалён.")
    try:
        payload = await _fetch_projects_payload(studio)
    except Exception:
        return
    text, markup, _ = _render_remote_projects(payload, page)
    await _reply_to_source(callback, text, markup)


async def _remote_clip_send_callback(callback: CallbackQuery, studio, project_id: str, index_raw: str,
                                     bot_cfg=None, sysinfo=None) -> None:
    await _answer_cb(callback, "📤 Загружаю клип…")
    try:
        payload = await _fetch_project_payload(studio, project_id)
    except Exception as exc:
        await _notify_remote_error(callback, exc, is_callback=True)
        return
    clips = [c for c in (payload.get("clips") or []) if isinstance(c, dict)]
    clip = None
    try:
        wanted = int(index_raw)
    except (TypeError, ValueError):
        wanted = None
    if wanted is not None:
        clip = next((c for c in clips if _clip_number(c) - 1 == wanted), None)
        if clip is None and 0 <= wanted < len(clips):
            clip = clips[wanted]
    if clip is None:
        await _reply_to_source(callback, "❌ Клип не найден в проекте.")
        return
    chat_id = _source_chat_id(callback)
    bot = _source_bot(callback)
    if chat_id is None or bot is None:
        await _reply_to_source(callback, "❌ Не удалось определить чат для отправки.")
        return
    try:
        await _send_remote_clip_file(bot, bot_cfg, sysinfo, chat_id, clip)
    except Exception as exc:
        log.warning("Отправка клипа из проекта не удалась: %s", exc)
        await _send_message(callback, f"❌ Клип не отправлен: {sanitize_diagnostic_text(str(exc))}")


async def _remote_callback(
    callback: CallbackQuery,
    data: str,
    *,
    studio: StudioClient | None = None,
    worker: Worker | None = None,
    bot_cfg=None,
    sysinfo=None,
) -> bool:
    parts = data.split(":")
    prefix = parts[0] if parts else ""
    if prefix not in {
        "rcard", "rjob", "rproj", "rplist", "rclips", "rclip", "rsendall",
        "rrand", "rdel", "rdelyes", "rdelno", "rset", "rbatch",
    }:
        return False
    client = _resolve_studio(studio)
    user_id = int(callback.from_user.id) if getattr(callback, "from_user", None) else 0
    if prefix == "rcard":
        action = parts[1] if len(parts) > 1 else ""
        d = REMOTE_DRAFTS.get(user_id)
        if d is None:
            await _answer_cb(callback, "Карточка устарела — пришлите ссылку заново.", show_alert=True)
            return True
        if action != "range":
            d.awaiting_range = False
        if action == "cancel":
            REMOTE_DRAFTS.pop(user_id, None)
            await _answer_cb(callback, "Отменено")
            await _edit_or_reply(callback, "❌ Черновик отменён.")
            return True
        if action in ("presets", "preset"):
            page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
            await _answer_cb(callback, "")
            text, markup, _ = _render_preset_picker(
                _effective_remote_presets(d.presets),
                d.preset_id,
                page,
                title="📂 Выбор пресета",
                back_hint="Выберите пресет кнопкой ниже — его настройки применятся к черновику.",
                settings_mode=False,
            )
            await _edit_or_reply(callback, text, markup)
            return True
        if action == "psel" and len(parts) > 2 and parts[2].isdigit():
            pool = _effective_remote_presets(d.presets)
            idx = int(parts[2])
            if 0 <= idx < len(pool):
                _apply_remote_preset(d, pool[idx])
                await _answer_cb(callback, f"Пресет: {d.preset_name}")
                await _refresh_remote_draft(callback, d)
            else:
                await _answer_cb(callback, "Пресет не найден", show_alert=True)
            return True
        if action in ("crops", "crop"):
            await _answer_cb(callback, "")
            text, markup = _render_draft_crops(d)
            await _edit_or_reply(callback, text, markup)
            return True
        if action == "retention":
            current_key = str(d.retention_selected or kb.DEFAULT_RETENTION_SELECTED)
            current_name = str(d.retention_selected_name or "")
            await _answer_cb(callback, "")
            try:
                text, markup = await _retention_picker_screen(
                    client,
                    user_id,
                    "draft",
                    current_key,
                    current_name,
                    title="🎮 Выбор залипалки",
                    back_hint="Выберите ролик или встроенный стиль — он применится к черновику.",
                    prefetched_retentions=d.retentions,
                )
            except Exception as exc:
                await _notify_remote_error(callback, exc, is_callback=True)
                return True
            await _edit_or_reply(callback, text, markup)
            return True
        if action == "rsel" and len(parts) > 2 and parts[2].isdigit():
            idx = int(parts[2])
            choices = _REMOTE_RETENTION_CHOICES.get((user_id, "draft"))
            if choices is None:
                try:
                    choices, _note = await _load_retention_choices(
                        client, prefetched_retentions=d.retentions
                    )
                except Exception as exc:
                    await _notify_remote_error(callback, exc, is_callback=True)
                    return True
                _REMOTE_RETENTION_CHOICES[(user_id, "draft")] = choices
            if 0 <= idx < len(choices):
                item = choices[idx]
                d.retention_selected = str(item.get("key") or kb.DEFAULT_RETENTION_SELECTED)
                d.retention_selected_name = str(
                    item.get("label") or kb.retention_label(d.retention_selected)
                )
                await _answer_cb(callback, f"Залипалка: {d.retention_selected_name}")
                await _refresh_remote_draft(callback, d)
            else:
                await _answer_cb(callback, "Залипалка не найдена", show_alert=True)
            return True
        if action == "csel" and len(parts) > 2:
            mode = parts[2]
            if mode in kb.REMOTE_CROP_CYCLE:
                d.crop_mode = mode
                await _answer_cb(callback, f"Режим кадра: {kb.REMOTE_CROP_TITLES.get(mode, mode)}")
                await _refresh_remote_draft(callback, d)
            else:
                await _answer_cb(callback, "Неизвестный режим кадра", show_alert=True)
            return True
        if action in ("counts", "count"):
            if len(parts) > 2 and parts[2].isdigit():
                n = int(parts[2])
                if n in kb.REMOTE_CLIP_CHOICES:
                    d.ai_count = n
                    await _answer_cb(callback, f"Клипов: {d.ai_count}")
                    await _refresh_remote_draft(callback, d)
                    return True
            await _answer_cb(callback, "")
            text, markup = _render_draft_counts(d)
            await _edit_or_reply(callback, text, markup)
            return True
        if action == "cset" and len(parts) > 2 and parts[2].isdigit():
            n = int(parts[2])
            if n in kb.REMOTE_CLIP_CHOICES:
                d.ai_count = n
                await _answer_cb(callback, f"Клипов: {d.ai_count}")
                await _refresh_remote_draft(callback, d)
            else:
                await _answer_cb(callback, "Недоступное количество клипов", show_alert=True)
            return True
        if action == "back":
            await _answer_cb(callback, "")
            await _refresh_remote_draft(callback, d)
            return True

        if action == "range":
            d.awaiting_range = True
            await _answer_cb(callback, "Пришлите диапазон сообщением")
            await _refresh_remote_draft(callback, d)
            return True
        if action == "range_reset":
            d.range_start = ""
            d.range_end = ""
            d.awaiting_range = False
            await _answer_cb(callback, "Диапазон сброшен")
            await _refresh_remote_draft(callback, d)
            return True
        if action == "range_cancel":
            d.awaiting_range = False
            await _answer_cb(callback, "Отмена")
            await _refresh_remote_draft(callback, d)
            return True
        if action == "t" and len(parts) > 2:
            key = parts[2]
            if key in ("subs_enabled", "hook_enabled", "ai_search", "randomize_style_per_clip"):
                setattr(d, key, not bool(getattr(d, key)))
                await _answer_cb(callback, f"{'Вкл' if getattr(d, key) else 'Выкл'}")
            else:
                await _answer_cb(callback, "Неизвестный переключатель", show_alert=True)
            await _refresh_remote_draft(callback, d)
            return True
        if action == "go":
            await _remote_launch_draft(callback, d, client, bot_cfg=bot_cfg, sysinfo=sysinfo)
            return True
        await _answer_cb(callback, "Неизвестное действие")
        return True

    if prefix == "rjob" and len(parts) > 2 and parts[1] == "cancel":
        await _remote_cancel_callback(callback, client, parts[2])
        return True

    if prefix == "rproj":
        action = parts[1] if len(parts) > 1 else ""
        if action == "cancel" and len(parts) > 2:
            await _remote_cancel_callback(callback, client, parts[2])
            return True
        if action == "open" and len(parts) > 2:
            page = int(parts[3]) if len(parts) > 3 and parts[3].lstrip("-").isdigit() else 0
            await _answer_cb(callback, "Обновлено")
            await _show_remote_project(callback, client, parts[2], page, edit=True)
            return True
        if action == "rand" and len(parts) > 2:
            await _remote_randomize_callback(callback, client, parts[2], bot_cfg=bot_cfg, sysinfo=sysinfo)
            return True
        await _answer_cb(callback, "Неизвестное действие проекта")
        return True

    if prefix == "rplist":
        page = int(parts[1]) if len(parts) > 1 and parts[1].lstrip("-").isdigit() else 0
        await _answer_cb(callback, "Обновлено")
        try:
            payload = await _fetch_projects_payload(client)
        except Exception as exc:
            await _notify_remote_error(callback, exc, is_callback=True)
            return True
        text, markup, _ = _render_remote_projects(payload, page)
        await _edit_or_reply(callback, text, markup)
        return True

    if prefix == "rclips":
        if len(parts) > 1:
            pid = parts[1]
            page = int(parts[2]) if len(parts) > 2 and parts[2].lstrip("-").isdigit() else 0
            await _answer_cb(callback, "")
            await _show_remote_clips(callback, client, pid, page, edit=True)
            return True
        await _answer_cb(callback, "Не указан проект", show_alert=True)
        return True

    if prefix == "rclip":
        if len(parts) > 2:
            await _remote_clip_send_callback(
                callback, client, parts[1], parts[2], bot_cfg=bot_cfg, sysinfo=sysinfo
            )
            return True
        await _answer_cb(callback, "Не указан клип", show_alert=True)
        return True

    if prefix == "rsendall":
        if len(parts) < 2:
            await _answer_cb(callback, "Не указан проект", show_alert=True)
            return True
        pid = parts[1]
        await _answer_cb(callback, "📤 Отправляю клипы…")
        chat_id = _source_chat_id(callback)
        bot = _source_bot(callback)
        if chat_id is None or bot is None:
            await _reply_to_source(callback, "❌ Не удалось определить чат для отправки.")
            return True
        try:
            sent, total = await _send_all_project_clips(
                bot, bot_cfg, sysinfo, chat_id, client, pid
            )
        except Exception as exc:
            await _notify_remote_error(callback, exc, is_callback=True)
            return True
        if total == 0:
            await _send_message(callback, "В проекте пока нет клипов.")
        elif sent == 0:
            await _send_message(callback, "Готовых клипов для отправки пока нет.")
        else:
            await _send_message(callback, f"✅ Отправлено клипов: {sent}/{total}")
        return True

    if prefix == "rrand":
        pid = parts[1] if len(parts) > 1 else None
        await _remote_randomize_callback(callback, client, pid, bot_cfg=bot_cfg, sysinfo=sysinfo)
        return True

    if prefix in ("rdel", "rdelyes", "rdelno"):
        if len(parts) < 2:
            await _answer_cb(callback, "Не указан проект", show_alert=True)
            return True
        pid = parts[1]
        page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        if prefix == "rdel":
            await _answer_cb(callback, "")
            await _send_message(
                callback,
                f"🗑 Удалить проект {pid}? Это действие нельзя отменить.",
                kb.remote_delete_confirm_keyboard(pid, page),
            )
            return True
        await _remote_delete_callback(callback, client, pid, page, confirmed=(prefix == "rdelyes"))
        return True

    if prefix == "rset":
        action = parts[1] if len(parts) > 1 else ""
        settings = load_remote_settings()
        if action == "t" and len(parts) > 2:
            key = parts[2]
            if key not in (
                "subs_enabled", "sub_outline_enabled", "sub_highlight_enabled",
                "hook_enabled", "ai_search", "randomize_style_per_clip",
                "retention_random_start", "auto_send_clips",
            ):
                await _answer_cb(callback, "Неизвестная настройка", show_alert=True)
                return True
            settings[key] = not bool(settings.get(key))
            save_remote_settings(settings)
            await _answer_cb(callback, f"{'Вкл' if settings[key] else 'Выкл'}")
            await _show_remote_settings(callback, client, edit=True)
            return True
        if action in ("presets", "preset"):
            if action == "preset" and len(parts) > 2 and parts[2].isdigit():
                idx = int(parts[2])
                try:
                    presets = await asyncio.wait_for(
                        _fetch_studio_presets(client, timeout=REMOTE_CARD_FETCH_TIMEOUT),
                        timeout=REMOTE_CARD_FETCH_TIMEOUT + 0.25,
                    )
                except Exception as exc:
                    await _notify_remote_error(callback, exc, is_callback=True)
                    return True
                pool = _effective_remote_presets(presets)
                if 0 <= idx < len(pool):
                    selected = pool[idx]
                    settings["preset_id"] = str(selected.get("id") or "")
                    settings["preset_name"] = str(selected.get("name") or settings["preset_id"])
                    save_remote_settings(settings)
                    await _answer_cb(callback, f"Пресет: {settings['preset_name']}")
                    await _show_remote_settings(callback, client, edit=True)
                else:
                    await _answer_cb(callback, "Пресет не найден", show_alert=True)
                return True
            page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
            await _answer_cb(callback, "")
            try:
                presets = await asyncio.wait_for(
                    _fetch_studio_presets(client, timeout=REMOTE_CARD_FETCH_TIMEOUT),
                    timeout=REMOTE_CARD_FETCH_TIMEOUT + 0.25,
                )
            except Exception:
                presets = []
            pool = _effective_remote_presets(presets)
            text, markup, _ = _render_preset_picker(
                pool,
                str(settings.get("preset_id") or ""),
                page,
                title="📂 Пресет по умолчанию",
                back_hint="Выберите пресет для новых запусков из бота.",
                settings_mode=True,
            )
            await _edit_or_reply(callback, text, markup)
            return True
        if action == "psel" and len(parts) > 2 and parts[2].isdigit():
            idx = int(parts[2])
            try:
                presets = await asyncio.wait_for(
                    _fetch_studio_presets(client, timeout=REMOTE_CARD_FETCH_TIMEOUT),
                    timeout=REMOTE_CARD_FETCH_TIMEOUT + 0.25,
                )
            except Exception:
                presets = []
            pool = _effective_remote_presets(presets)
            if 0 <= idx < len(pool):
                selected = pool[idx]
                settings["preset_id"] = str(selected.get("id") or "")
                settings["preset_name"] = str(selected.get("name") or settings["preset_id"])
                save_remote_settings(settings)
                await _answer_cb(callback, f"Пресет: {settings['preset_name']}")
                await _show_remote_settings(callback, client, edit=True)
            else:
                await _answer_cb(callback, "Пресет не найден", show_alert=True)
            return True
        if action == "crops":
            await _answer_cb(callback, "")
            text, markup = _render_settings_crops(settings)
            await _edit_or_reply(callback, text, markup)
            return True
        if action == "retention":
            current_key = str(
                settings.get("retention_selected") or kb.DEFAULT_RETENTION_SELECTED
            )
            current_name = str(settings.get("retention_selected_name") or "")
            await _answer_cb(callback, "")
            try:
                text, markup = await _retention_picker_screen(
                    client,
                    user_id,
                    "settings",
                    current_key,
                    current_name,
                    title="🎮 Залипалка по умолчанию",
                    back_hint="Выберите залипалку для новых запусков из бота.",
                )
            except Exception as exc:
                await _notify_remote_error(callback, exc, is_callback=True)
                return True
            await _edit_or_reply(callback, text, markup)
            return True
        if action == "rsel" and len(parts) > 2 and parts[2].isdigit():
            idx = int(parts[2])
            choices = _REMOTE_RETENTION_CHOICES.get((user_id, "settings"))
            if choices is None:
                try:
                    choices, _note = await _load_retention_choices(client)
                except Exception as exc:
                    await _notify_remote_error(callback, exc, is_callback=True)
                    return True
                _REMOTE_RETENTION_CHOICES[(user_id, "settings")] = choices
            if 0 <= idx < len(choices):
                item = choices[idx]
                key = str(item.get("key") or kb.DEFAULT_RETENTION_SELECTED)
                settings["retention_selected"] = key
                settings["retention_selected_name"] = str(
                    item.get("label") or kb.retention_label(key)
                )
                save_remote_settings(settings)
                await _answer_cb(callback, f"Залипалка: {settings['retention_selected_name']}")
                await _show_remote_settings(callback, client, edit=True)
            else:
                await _answer_cb(callback, "Залипалка не найдена", show_alert=True)
            return True
        if action == "csel" and len(parts) > 2:
            mode = parts[2]
            if mode in kb.REMOTE_CROP_CYCLE:
                settings["remote_crop_mode"] = mode
                save_remote_settings(settings)
                await _answer_cb(callback, f"Режим кадра: {kb.REMOTE_CROP_TITLES.get(mode, mode)}")
                await _show_remote_settings(callback, client, edit=True)
            else:
                await _answer_cb(callback, "Неизвестный режим кадра", show_alert=True)
            return True
        if action == "back":
            await _answer_cb(callback, "")
            await _show_remote_settings(callback, client, edit=True)
            return True
        await _answer_cb(callback, "Неизвестное действие настроек")
        return True

    if prefix == "rbatch":
        if len(parts) > 2 and parts[1] == "cancel":
            pid = parts[2]
            try:
                fn = getattr(client, "cancel_batch_rerender", None)
                if callable(fn):
                    await fn(pid)
                await _answer_cb(callback, "⏹ Перерендер остановлен")
                await _send_message(callback, "⏹ Отмена перерендера запрошена.")
            except Exception as exc:
                await _notify_remote_error(callback, exc, is_callback=True)
            return True
        await _answer_cb(callback, "Неизвестное действие")
        return True

    return False


def card_text(d: Draft) -> str:
    s = d.settings
    lines = [
        "🎛 Задача нарезки",
        f"Источник: {d.src}",
        f"Режим: {kb.MODE_LABELS[s['source_mode']]} | поиск: автопоиск (локальный)",
        f"Формат: {kb.CROP_LABELS.get(s['crop_mode'], s['crop_mode'])}",
    ]
    if s["crop_mode"] == "split":
        cx, cy, cw, ch = s["region"]
        lines.append(
            f"Вебка: {'сверху' if s['cam_top'] else 'снизу'}, {s['cam_pct']}% | "
            f"регион x={cx:.2f} y={cy:.2f} w={cw:.2f} h={ch:.2f}"
            + (f" | пресет: {s['preset']}" if s["preset"] else ""))
    lines.append(f"Баннер: {s['banner'] or 'нет'}"
                 + (f" ({kb.KEY_MODE_LABELS.get(s.get('key_mode', 'off'))}, "
                    f"{s.get('banner_position', 'top')}, {s.get('banner_scale', 60)}%)"
                    if s["banner"] else ""))
    lines.append(f"Клипов: {s['clips']} | субтитры: {s['subs']}")
    lines.append("⚡ - сразу в очередь с этими настройками.")
    return "\n".join(lines)


def job_config_from(d: Draft, sysinfo) -> JobConfig:
    s = d.settings
    subs = s["subs"]
    banner = None
    banners_dir = Path(d.settings.get("_banners_dir", ""))
    fix_missing_banner(s, banners_dir, [])
    if s["banner"]:
        path = resolve_bot_banner(banners_dir, s["banner"])
        if path is not None:
            banner = BannerSettings(
                path=str(path), position=s["banner_position"],
                offset_y=int(s["banner_offset"]), scale_pct=int(s["banner_scale"]),
                key_mode=s.get("key_mode", "off"))
    banner_mode = s.get("banner_mode", "loop")
    split = None
    if s["crop_mode"] == "split":
        split = SplitSettings(
            region=tuple(float(v) for v in s["region"]),
            cam_top=bool(s["cam_top"]), cam_pct=int(s["cam_pct"]),
            separator=bool(s["separator"]), sep_color=s["sep_color"])
    return JobConfig(
        src=d.src, mode=s["mode"], hybrid=bool(s["hybrid"]),
        crop_mode=s["crop_mode"], banner=banner,
        out_dir=paths.OUTPUT_DIR,
        subs_enabled=subs != "Выкл",
        sub_style="Караоке" if subs.startswith("Караоке") else "Фразы",
        ai_subs_mode="Выкл",
        ai_count=int(s["clips"]),
        source_mode=s["source_mode"], split=split,
        banner_mode=banner_mode,
        banner_duck_volume=float(s.get("banner_duck", 0.2)),
        ffmpeg=sysinfo.ffmpeg, ffprobe=sysinfo.ffprobe, encoder=sysinfo.encoder,
    )


async def _refresh(callback: CallbackQuery, d: Draft) -> None:
    if d.view == "banner":
        text = "🖼 Баннер: выберите файл из папки бота."
        markup = kb.banner_keyboard(d.banners, d.settings)
    elif d.view == "presets":
        text = "📂 Пресеты вебки (общие с десктопом)."
        markup = kb.presets_keyboard(d.presets)
    else:
        text = card_text(d)
        markup = kb.card_keyboard(d.settings)
    try:
        await callback.bot.edit_message_text(
            text, chat_id=callback.message.chat.id, message_id=d.card_id,
            reply_markup=markup)
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc):
            log.warning("карточка не обновлена: %s", exc)


def _draw_region(png: Path, region) -> Path:
    from PIL import Image, ImageDraw

    img = Image.open(png).convert("RGB")
    w, h = img.size
    cx, cy, cw, ch = region
    box = [cx * w, cy * h, (cx + cw) * w, (cy + ch) * h]
    draw = ImageDraw.Draw(img)
    for pad in range(4):
        draw.rectangle([box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad],
                       outline=(0, 255, 80))
    out = png.with_name(png.stem + "_box.jpg")
    img.save(out, quality=88)
    return out


async def _auto_webcam(
    callback: CallbackQuery, d: Draft, t: float, sysinfo, use_base_time: bool = False
) -> None:
    d.busy = True
    chat_id = callback.message.chat.id
    note = None

    async def _safe_edit_note(text: str) -> None:
        if note is None:
            return
        try:
            await note.edit_text(text)
        except Exception as exc:
            log.warning("Не удалось обновить служебное сообщение вебки: %s", exc)

    try:
        note = await callback.bot.send_message(
            chat_id,
            f"🔍 Ищу вебку на кадре ({t / 60:.0f} мин)…",
        )
        cfg = ai.load_config()
        ff_dir = Path(sysinfo.ffmpeg).parent
        png = paths.TEMP_DIR / "tg_webcam.png"
        try:
            def run_detect():
                import cv2

                frames = webcam_detect.grab_probe_frames(
                    d.src, count=4, ffmpeg_location=ff_dir,
                    base_time=t if use_base_time else None,
                    log=lambda m: log.info(m),
                )
                if frames:
                    png.parent.mkdir(parents=True, exist_ok=True)
                    ok, buf = cv2.imencode(".png", frames[0])
                    if ok:
                        png.write_bytes(buf.tobytes())
                if not png.is_file():
                    grab_frame(d.src, t, png, ff_dir, log=lambda m: log.info(m))
                    if not frames:
                        img = runtime.cv2_imread_unicode(png)
                        if img is not None:
                            frames = [img]
                return webcam_detect.detect_webcam_with_fallback(
                    frames, image_path=png, cfg=cfg, log=lambda m: log.info(m)
                )

            res = await asyncio.to_thread(run_detect)
        except Exception as exc:
            log.warning("Ошибка определения вебки в боте: %s", exc)
            await _safe_edit_note(f"❌ Не удалось получить кадры: {sanitize_diagnostic_text(str(exc))}")
            return

        region = (res["cx"], res["cy"], res["cw"], res["ch"]) if res else None
        d.webcam = {"t": t, "region": region}
        photo = _draw_region(png, region) if region else png
        if region:
            src_label = "локально (OpenCV)" if res.get("source") == "local" else "через Qwen-VL"
            caption = (
                f"✅ Вебка найдена {src_label}: "
                f"x={region[0]:.2f} y={region[1]:.2f} w={region[2]:.2f} h={region[3]:.2f}"
            )
        else:
            caption = "Вебка не найдена на этом кадре: попробуйте другой кадр (+5 мин), пресет или назад."
        await callback.bot.send_photo(
            chat_id, FSInputFile(photo), caption=caption,
            reply_markup=kb.webcam_keyboard(bool(region)))
        if note is not None:
            try:
                await note.delete()
            except Exception as exc:
                log.warning("Не удалось удалить служебное сообщение вебки: %s", exc)
    except Exception as exc:
        log.exception("Ошибка _auto_webcam: %s", exc)
        await _safe_edit_note(f"❌ Не удалось определить вебку: {sanitize_diagnostic_text(str(exc))}")
    finally:
        d.busy = False


# ------------------------------------------------------------------ команды
PROJECTS_PAGE_SIZE = 8
_PROJECTS_DB_LOCK = threading.Lock()
_PROJECTS_DB_CACHE: StudioDB | None = None
_PROJECTS_DB_EXPECTED: Path | None = None


def _projects_db() -> StudioDB:
    global _PROJECTS_DB_CACHE, _PROJECTS_DB_EXPECTED
    expected = (paths.STORAGE_ROOT / "studio.db").expanduser().resolve()
    with _PROJECTS_DB_LOCK:
        if _PROJECTS_DB_CACHE is None or expected != _PROJECTS_DB_EXPECTED:
            _PROJECTS_DB_CACHE = StudioDB()
            _PROJECTS_DB_EXPECTED = expected
        return _PROJECTS_DB_CACHE


def _render_projects_text(projects: list[dict], total: int, page: int, total_pages: int) -> str:
    if not projects:
        return (
            "📂 Пока нет экспортированных проектов.\n"
            "Откройте любой проект в boCut Studio и нажмите «📤 Отправить в бота»."
        )
    lines = [f"📂 Мои проекты ({total}, стр. {page + 1}/{max(1, total_pages)}):"]
    for proj in projects:
        created = str(proj.get("created_at") or "")[:10]
        cnt = int(proj.get("clip_count") or 0)
        tag = str(proj.get("tag") or "").strip()
        lines.append(f"• {proj['name']} · {cnt} клипов · {created} {tag}".rstrip())
    return "\n".join(lines)


async def _show_projects_list(message: Message, page: int = 0, edit: bool = False) -> None:
    db = _projects_db()
    page = max(0, int(page))
    offset = page * PROJECTS_PAGE_SIZE
    projects, total = db.list_tg_projects(limit=PROJECTS_PAGE_SIZE, offset=offset)
    total_pages = max(1, (total + PROJECTS_PAGE_SIZE - 1) // PROJECTS_PAGE_SIZE)
    if page >= total_pages and total > 0:
        page = total_pages - 1
        projects, total = db.list_tg_projects(limit=PROJECTS_PAGE_SIZE, offset=page * PROJECTS_PAGE_SIZE)
    text = _render_projects_text(projects, total, page, total_pages)
    markup = kb.projects_list_keyboard(projects, page, total_pages)
    if edit:
        try:
            await message.edit_text(text, reply_markup=markup)
            return
        except TelegramBadRequest:
            pass
    await message.answer(text, reply_markup=markup)


async def _project_callback(callback: CallbackQuery, parts: list[str]) -> bool:
    act = parts[0] if parts else ""
    if act == "noop":
        await callback.answer()
        return True
    if act == "pjp":
        page = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        await callback.answer()
        if callback.message:
            await _show_projects_list(callback.message, page=page, edit=True)
        return True
    if act == "pdelask" and len(parts) >= 2 and parts[1].isdigit():
        page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        await callback.answer()
        if callback.message:
            await callback.message.answer(
                "Убрать проект из списка бота? Файлы на компьютере сохранятся.",
                reply_markup=kb.yes_no_keyboard(f"pdel:{int(parts[1])}:{page}", f"pjp:{page}", yes_text="Удалить из списка"),
            )
        return True
    if act == "pdel" and len(parts) >= 2 and parts[1].isdigit():
        tg_pid = int(parts[1])
        page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        deleted = _projects_db().delete_tg_project(tg_pid)
        await callback.answer("Проект удалён" if deleted else "Проект не найден")
        if callback.message:
            await callback.message.answer(
                "🗑 Проект удалён из списка." if deleted else "Проект уже удалён."
            )
            await _show_projects_list(callback.message, page=page, edit=False)
        return True
    if act == "pj" and len(parts) >= 2 and parts[1].isdigit():
        tg_pid = int(parts[1])
        page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        db = _projects_db()
        proj = db.get_tg_project(tg_pid)
        if not proj:
            await callback.answer("Проект не найден", show_alert=True)
            return True
        clips = db.list_tg_project_clips(tg_pid)
        await callback.answer(f"Отправляю: {proj['name']}")
        if not callback.message:
            return True
        await callback.message.answer(
            f"📁 Проект: {proj['name']} ({len(clips)} клипов) · {proj.get('tag') or ''}".strip()
        )
        sent = 0
        for item in clips:
            caption = (item.get("caption") or item.get("title") or "")[:1024]
            fid = str(item.get("file_id") or "").strip()
            fpath = str(item.get("file_path") or "").strip()
            try:
                if fid:
                    try:
                        await callback.message.answer_document(document=fid, caption=caption)
                    except TelegramBadRequest as exc:
                        # Old catalogues contain video IDs that cannot be sent as documents.
                        if "type" not in str(exc).lower() and "file identifier" not in str(exc).lower():
                            raise
                        await callback.message.answer_video(video=fid, caption=caption)
                elif fpath and Path(fpath).is_file():
                    await callback.message.answer_document(document=FSInputFile(fpath), caption=caption)
                else:
                    raise FileNotFoundError("Нет файла и копии в Telegram")
                sent += 1
            except Exception as exc:
                await callback.message.answer(f"⚠️ Клип не отправлен. {sanitize_diagnostic_text(str(exc))[:250]}")
        await callback.message.answer(
            f"Отправлено клипов: {sent}/{len(clips)}",
            reply_markup=kb.project_actions_keyboard(tg_pid, page=page),
        )
        return True
    return False


WELCOME_TIPS_TEXT = (
    "❓ Памятка перед работой\n\n"
    "1. 💻 ПК и boCut Studio должны быть включены, пока вы управляете нарезкой через бота.\n"
    "2. 🌐 Проверьте VPN на компьютере, если YouTube не открывается или выдаёт ошибку загрузки.\n"
    "3. 🚀 Как начать: просто отправьте ссылку на видео (YouTube, Twitch или прямой файл) "
    "прямо в этот чат, выберите пресет и режим кадра из списка и нажмите "
    "«🚀 Запустить нарезку».\n"
    "4. 🎞 Качество без сжатия: готовые клипы отправляются файлом (документом), "
    "чтобы Telegram не портил битрейт.\n"
    "5. 🛠 Если нарезка упала или YouTube перестал качать вдали от дома — нажмите "
    "«🛠 Починить с ИИ» для удалённой диагностики, обновления yt-dlp и перезапуска."
)


@router.message(Command("start", "menu"))
async def cmd_start(
    message: Message,
    worker: Worker | None = None,
    sysinfo=None,
    studio: StudioClient | None = None,
) -> None:
    mode = "Studio API подключён" if _studio_remote_enabled(studio) else "автономный режим"
    encoder = "NVENC" if bool(getattr(sysinfo, "nvenc", False)) else "CPU x264"
    await message.answer(
        "🎬 boCut Studio — пульт управления нарезкой с телефона.\n"
        f"Режим: {mode}. Кодировщик: {encoder}.\n\n"
        f"{WELCOME_TIPS_TEXT}\n\n"
        "Главное меню: ➕ Новая нарезка · 📋 Проекты и очередь · ⚙️ Настройки · "
        "📊 Статус · 🛠 Починить с ИИ · ❓ Памятка.\n"
        "Команды: /projects, /settings, /status, /repair, /tips, /cancel, /accounts, /clean.",
        reply_markup=kb.main_menu_keyboard(),
    )


@router.message(Command("tips", "help"))
@router.message(F.text == "❓ Памятка")
async def cmd_tips(message: Message) -> None:
    await message.answer(WELCOME_TIPS_TEXT, reply_markup=kb.main_menu_keyboard())


@router.message(Command("projects"))
@router.message(F.text == "📋 Проекты и очередь")
async def cmd_projects(
    message: Message,
    studio: StudioClient | None = None,
    worker: Worker | None = None,
    bot_cfg: BotConfig | None = None,
    sysinfo=None,
) -> None:
    client = _resolve_studio(studio)
    if not _studio_remote_enabled(studio):
        await _show_projects_list(message, page=0, edit=False)
        return
    await _show_remote_projects(message, client, page=0, edit=False)


@router.message(Command("settings"))
@router.message(F.text == "⚙️ Настройки")
async def cmd_settings(message: Message, studio: StudioClient | None = None) -> None:
    await _show_remote_settings(message, _resolve_studio(studio), edit=False)


@router.message(F.text == "➕ Новая нарезка")
async def cmd_new_cut_hint(message: Message) -> None:
    await message.answer(
        "Просто отправьте ссылку на YouTube, Twitch или прямое видео прямо в этот чат — "
        "откроется карточка настройки нарезки."
    )


@router.message(F.text == "📂 Мои проекты")
async def cmd_legacy_projects(message: Message) -> None:
    await _show_projects_list(message, page=0, edit=False)


@router.message(F.text == "📊 Статус")
async def menu_status(
    message: Message,
    worker: Worker | None = None,
    bot_cfg: BotConfig | None = None,
    sysinfo=None,
    studio: StudioClient | None = None,
) -> None:
    await cmd_status(message, worker, bot_cfg, sysinfo, studio=studio)


@router.message(Command("accounts"))
async def cmd_accounts(message: Message, worker: Worker) -> None:
    try:
        accounts = await asyncio.to_thread(publisher.list_accounts)
    except publisher.SessionExpiredError as exc:
        await message.answer(f"🔑 {sanitize_diagnostic_text(str(exc))}")
        return
    except Exception as exc:
        await message.answer(f"❌ Zernio недоступен: {sanitize_diagnostic_text(str(exc))}")
        return
    if not accounts:
        await message.answer("В Zernio нет подключённых аккаунтов.",
                             reply_markup=kb.accounts_keyboard())
        return
    lines = ["📡 Аккаунты Zernio:"]
    for acc in accounts:
        status = "active" if acc.get("isActive", True) else "inactive"
        lines.append(f"{acc.get('platform')}: @{acc.get('username')} "
                     f"({acc.get('displayName') or '-'}) - {status}")
    await message.answer("\n".join(lines), reply_markup=kb.accounts_keyboard())


@router.message(Command("status"))
async def cmd_status(
    message: Message,
    worker: Worker | None = None,
    bot_cfg: BotConfig | None = None,
    sysinfo=None,
    studio: StudioClient | None = None,
) -> None:
    client = _resolve_studio(studio)
    if _studio_remote_enabled(studio):
        await _show_remote_status(
            message, client, worker=worker, bot_cfg=bot_cfg, sysinfo=sysinfo
        )
        return
    storage_drive = paths.TEMP_DIR.drive or "?"
    system_drive = Path(PROJECT_ROOT.drive + "/") if PROJECT_ROOT.drive else PROJECT_ROOT
    free_storage = shutil.disk_usage(paths.TEMP_DIR).free / (1024 ** 3)
    free_system = shutil.disk_usage(system_drive).free / (1024 ** 3)
    current = worker.current if worker is not None else None
    lines = [
        "📊 Статус boCut Studio",
        "Studio API: offline (бот запущен автономно)",
        f"Текущая задача: {current.config.src if current else 'нет'}",
        f"В очереди: {worker.queue.qsize() if worker is not None else 0}",
        f"Диск хранения ({storage_drive}): {free_storage:.1f} ГБ свободно",
        f"Системный диск ({system_drive.drive or '?'}): {free_system:.1f} ГБ свободно",
        f"FFmpeg: {'есть' if getattr(sysinfo, 'ffmpeg', '') else 'нет'} | "
        f"NVENC: {'да' if getattr(sysinfo, 'nvenc', False) else 'нет'}",
        f"Лимит отправки: {getattr(bot_cfg, 'max_upload_mb', 48)} МБ | автоочистка: "
        f"{'вкл' if getattr(bot_cfg, 'auto_clean', True) else 'выкл'}",
    ]
    await message.answer("\n".join(lines), reply_markup=kb.status_inline_keyboard())


@router.message(Command("cancel"))
async def cmd_cancel(
    message: Message,
    worker: Worker | None = None,
    studio: StudioClient | None = None,
) -> None:
    client = _resolve_studio(studio)
    if _studio_remote_enabled(studio):
        try:
            payload = await _fetch_projects_payload(client)
        except Exception as exc:
            await message.answer(_friendly_studio_error(exc))
            return
        projects = [p for p in (payload.get("projects") or []) if isinstance(p, dict)]
        active = next(
            (p for p in projects if str(p.get("status") or "") in
             ("running", "downloading", "transcribing", "rendering", "queued")),
            None,
        )
        if not active or not active.get("id"):
            await message.answer("Сейчас в Studio нет активных задач.")
            return
        try:
            await client.cancel_project(str(active["id"]))
        except Exception as exc:
            await message.answer(_friendly_studio_error(exc))
            return
        await message.answer(
            f"⛔ Отменяю задачу: {active.get('title') or active.get('id')}."
        )
        return
    if worker is not None and worker.cancel_current():
        await message.answer("⛔ Отменяю текущую задачу (FFmpeg завершается).",
                             reply_markup=kb.cancel_keyboard())
    else:
        await message.answer("Сейчас ничего не выполняется.",
                             reply_markup=kb.cancel_keyboard())


@router.message(Command("clean"))
async def cmd_clean(message: Message, worker: Worker) -> None:
    try:
        freed = await asyncio.to_thread(worker.clean_temp)
    except RuntimeError as exc:
        await message.answer(f"🚫 {sanitize_diagnostic_text(str(exc))}")
        return
    await message.answer(f"🧹 temp очищен: освобождено {freed:.1f} МБ.")


@router.message(Command("repair"))
@router.message(F.text == "🛠 Починить с ИИ")
async def cmd_repair(
    message: Message,
    studio: StudioClient | None = None,
    worker: Worker | None = None,
    bot_cfg: BotConfig | None = None,
    sysinfo=None,
) -> None:
    client = _resolve_studio(studio)
    await _show_service_screen(message, client, _service_ctx("main"), edit=False)


# ------------------------------------------------------------------ ссылка
@router.message(F.text.regexp(URL_RE, mode="search"))
async def on_url(
    message: Message,
    worker: Worker | None = None,
    bot_cfg: BotConfig | None = None,
    sysinfo=None,
    studio: StudioClient | None = None,
) -> None:
    url = extract_url(str(message.text or ""))
    # Сразу подтверждаем получение ссылки: пользователь не должен видеть тишину,
    # пока грузятся вспомогательные данные Studio API.
    progress = await _send_progress_message(message)
    try:
        if not url:
            raise ValueError("в сообщении не найдена ссылка")
        client = _resolve_studio(studio)
        if _studio_remote_enabled(studio):
            await _open_remote_draft(
                message, client, src=url, status_message=progress
            )
            return
        if bot_cfg is None:
            await _show_card_in_message(
                message, progress, STUDIO_UNAVAILABLE_MESSAGE, None
            )
            return
        settings = load_last_settings()
        if "twitch.tv" in url.lower():
            settings["source_mode"] = "stream"
        elif downloader.is_vk_url(url) or downloader.is_kick_url(url):
            settings["source_mode"] = "video"
        settings["_banners_dir"] = str(bot_cfg.banners_dir)
        banners = list_banners(bot_cfg)
        fix_missing_banner(settings, bot_cfg.banners_dir, banners)
        d = Draft(src=url, settings=settings, banners=banners, presets=list_presets())
        DRAFTS[message.from_user.id] = d
        card_id = await _show_card_in_message(
            message, progress, card_text(d), kb.card_keyboard(settings)
        )
        if card_id is not None:
            d.card_id = card_id
        elif progress is not None:
            d.card_id = getattr(progress, "message_id", None)
    except Exception as exc:
        log.exception("Не удалось открыть карточку нарезки по ссылке %s", url)
        await _show_url_error(message, progress, exc)


# ------------------------------------------------------------------ автопостинг
async def _platforms_available() -> set[str]:
    try:
        ig = await asyncio.to_thread(publisher.instagram_accounts)
        return {"instagram"} if ig else set()
    except Exception:
        return set()


async def _do_publish(callback: CallbackQuery, clip_id: str, platforms: list[str],
                      schedule_at, force: bool, account_id: str | None = None) -> None:
    entry = clips_store.get_clip(clip_id)
    if entry is None:
        await callback.answer("Клип не найден в реестре (запись старше 7 дней?).",
                              show_alert=True)
        return
    path = Path(entry["mp4_path"])
    if not path.is_file():
        await callback.message.answer("❌ Файл клипа не найден на диске (был очищен?).")
        return
    already = [p for p in platforms if clips_store.is_published(clip_id, p)]
    if already and not force:
        await callback.message.answer(
            "Уже публиковалось в Instagram Reels. Повторить?",
            reply_markup=kb.yes_no_keyboard(f"pubf:ig:{clip_id}", f"back:{clip_id}"))
        return
    if account_id:
        ids = [account_id]
    else:
        ids_map = await asyncio.to_thread(publisher.account_ids_for, ["instagram"])
        ids = ids_map.get("instagram", [])[:1]
    if not ids:
        await callback.message.answer("❌ Нет подключённого Instagram-аккаунта в Zernio.")
        return
    status = await callback.message.answer("⏳ Загружаю оригинал в Zernio (Reels)...")
    try:
        result = await asyncio.to_thread(
            publisher.publish_clip,
            path,
            ids,
            entry["caption"],
            schedule_at,
        )
    except publisher.SessionExpiredError as exc:
        await status.edit_text(f"🔑 {sanitize_diagnostic_text(str(exc))}")
        return
    except Exception as exc:
        await status.edit_text(f"❌ Публикация не удалась: {sanitize_diagnostic_text(str(exc))}")
        return
    post_id = str(result.get("_id") or result.get("id") or "")
    clips_store.mark_published(clip_id, "instagram", post_id)
    if schedule_at is not None:
        when = schedule_at.astimezone().strftime("%d.%m %H:%M")
        await status.edit_text(f"🗓 Запланировано в Instagram Reels на {when}\n\n{REELS_ONLY_NOTE}")
    else:
        await status.edit_text(f"✅ Опубликовано в Instagram Reels\n\n{REELS_ONLY_NOTE}")


async def _clip_callback(callback: CallbackQuery, parts: list[str]) -> bool:
    key = parts[0]
    if key == "accrefresh":
        try:
            accounts = await asyncio.to_thread(publisher.instagram_accounts, True)
            lines = ["📡 Instagram Reels аккаунты Zernio (обновлено):"]
            for acc in accounts:
                lines.append(f"instagram: @{acc.get('username')}")
            if not accounts:
                lines.append("Нет активных Instagram-аккаунтов.")
            await callback.message.edit_text("\n".join(lines),
                                             reply_markup=kb.accounts_keyboard())
        except Exception as exc:
            await callback.message.answer(f"❌ Zernio недоступен: {sanitize_diagnostic_text(str(exc))}")
        await callback.answer()
        return True
    if key not in ("pub", "pubf", "puba", "sch", "sch1", "sch3", "sch6", "sch12",
                 "cap", "regen", "own", "back"):
        return False
    clip_id = parts[-1]
    entry = clips_store.get_clip(clip_id)
    if entry is None and key != "back":
        await callback.answer("Клип не найден в реестре.", show_alert=True)
        return True
    if key in ("pub", "pubf"):
        await callback.answer()
        await _do_publish(callback, clip_id, ["instagram"], None, force=key == "pubf")
        return True
    if key == "puba":
        ig_accs = await asyncio.to_thread(publisher.instagram_accounts)
        acc_idx = int(parts[1]) if len(parts) > 2 and parts[1].isdigit() else 0
        acc_id = str(ig_accs[acc_idx]["_id"]) if acc_idx < len(ig_accs) else None
        await callback.answer()
        await _do_publish(callback, clip_id, ["instagram"], None, force=False, account_id=acc_id)
        return True
    if key == "sch":
        await callback.answer()
        await callback.message.answer("🕒 Когда опубликовать в Instagram Reels?",
                                      reply_markup=kb.schedule_keyboard(clip_id))
        return True
    if key in ("sch1", "sch3", "sch6", "sch12"):
        from datetime import datetime, timedelta
        now = datetime.now().astimezone()
        if key == "sch12":
            when = (now + timedelta(days=1)).replace(hour=12, minute=0, second=0,
                                                     microsecond=0)
        else:
            when = now + timedelta(hours=int(key[3:]))
        if not await _platforms_available():
            await callback.message.answer("❌ Нет подключённых Instagram-аккаунтов Zernio.")
            return True
        await callback.answer()
        await _do_publish(callback, clip_id, ["instagram"], when, force=False)
        return True
    if key == "cap":
        await callback.answer()
        await callback.message.answer(
            f"✏️ Подпись клипа:\n{entry['caption'][:900]}",
            reply_markup=kb.caption_keyboard(clip_id))
        return True
    if key == "regen":
        await callback.answer("Генерирую…")
        caption = await asyncio.to_thread(
            ai.generate_social_caption, entry.get("title") or "Клип",
            entry.get("transcript", ""))
        clips_store.update_clip(clip_id, caption=caption)
        await callback.message.answer(f"🔄 Новая подпись:\n{caption[:900]}")
        return True
    if key == "own":
        CAPTION_EDIT[callback.from_user.id] = clip_id
        await callback.answer()
        await callback.message.answer("✍️ Пришлите текст подписи следующим сообщением.")
        return True
    if key == "back":
        platforms = await _platforms_available()
        ig_accs = await asyncio.to_thread(publisher.instagram_accounts) if platforms else []
        await callback.answer()
        if entry is not None:
            await callback.message.answer(
                f"🎬 {entry.get('title') or clip_id}\n\n{REELS_ONLY_NOTE}",
                reply_markup=kb.clip_keyboard(clip_id, platforms, ig_accounts=ig_accs))
        return True
    return False


@router.message(F.text, ~F.text.regexp(URL_RE, mode="search"))
async def on_plain_text(
    message: Message,
    worker: Worker | None = None,
    studio: StudioClient | None = None,
) -> None:
    user_id = int(message.from_user.id)
    remote_draft = REMOTE_DRAFTS.get(user_id)
    if remote_draft is not None and remote_draft.awaiting_range:
        try:
            start, end = parse_time_range(str(message.text or ""))
        except ValueError as exc:
            await message.answer(
                f"❌ {sanitize_diagnostic_text(str(exc))}\nПопробуйте ещё раз, например: 01:00:00-02:00:00 или 10:00-20:00"
            )
            return
        remote_draft.range_start = start
        remote_draft.range_end = end
        remote_draft.awaiting_range = False
        await message.answer(f"⏱ Диапазон установлен: {start}-{end}")
        bot = getattr(message, "bot", None)
        if bot is not None:
            await _safe_edit_text(
                bot,
                remote_draft.chat_id,
                remote_draft.message_id,
                remote_card_text(remote_draft),
                kb.remote_draft_keyboard(remote_draft),
            )
        return
    clip_id = CAPTION_EDIT.pop(message.from_user.id, None)
    if not clip_id:
        return
    text = message.text.strip()[:1024]
    entry = clips_store.update_clip(clip_id, caption=text)
    if entry is None:
        await message.answer("Клип не найден в реестре.")
        return
    platforms = await _platforms_available()
    ig_accs = await asyncio.to_thread(publisher.instagram_accounts) if platforms else []
    await message.answer("✏️ Подпись обновлена.",
                         reply_markup=kb.clip_keyboard(clip_id, platforms, ig_accounts=ig_accs))


# ------------------------------------------------------------------ карточка
@router.callback_query()
async def on_callback(
    callback: CallbackQuery,
    worker: Worker | None = None,
    bot_cfg: BotConfig | None = None,
    sysinfo=None,
    studio: StudioClient | None = None,
) -> None:
    data = callback.data or ""
    try:
        if await _remote_callback(
            callback,
            data,
            studio=studio,
            worker=worker,
            bot_cfg=bot_cfg,
            sysinfo=sysinfo,
        ):
            return
        if await _service_callback(
            callback,
            data,
            studio=studio,
            worker=worker,
            bot_cfg=bot_cfg,
            sysinfo=sysinfo,
        ):
            return
    except Exception as exc:
        log.exception("Ошибка обработки remote callback %r", data)
        await _notify_remote_error(callback, exc, is_callback=True)
        return
    if await _clip_callback(callback, data.split(":")):
        return
    if await _project_callback(callback, data.split(":")):
        return
    key, _, idx_s = data.partition(":")
    idx = int(idx_s) if idx_s.isdigit() else None
    user_id = callback.from_user.id
    d = DRAFTS.get(user_id)

    if key == "qc":
        removed = worker.clear_queue()
        await callback.answer(f"Очередь очищена: {removed}")
        await callback.message.answer(f"🧹 Из очереди убрано задач: {removed}.")
        return
    if d is None:
        await callback.answer("Карточка устарела - пришлите ссылку заново.", show_alert=True)
        return
    if d.busy:
        await callback.answer("Подождите: идёт поиск вебки…")
        return
    s = d.settings

    if key in ("q", "g"):
        problems = paths.check_free_space()
        if problems:
            await callback.answer("Мало места на диске хранения", show_alert=True)
            await callback.message.answer(
                "🚫 Задача не поставлена в очередь:\n" + "\n".join(problems))
            return
        save_last_settings(s)
        job = Job(config=job_config_from(d, sysinfo), chat_id=callback.message.chat.id)
        position = worker.enqueue(job)
        DRAFTS.pop(user_id, None)
        await callback.answer("В очереди")
        await callback.bot.edit_message_text(
            f"🚀 Задача добавлена в очередь (#{position}).\n{d.src}",
            chat_id=callback.message.chat.id, message_id=d.card_id)
        return
    if key == "x":
        DRAFTS.pop(user_id, None)
        await callback.answer("Отменено")
        await callback.bot.edit_message_text(
            "❌ Черновик отменён.", chat_id=callback.message.chat.id, message_id=d.card_id)
        return
    if key == "m":
        s["source_mode"] = "stream" if s["source_mode"] == "video" else "video"
    elif key == "f":
        cur_crop = s.get("crop_mode", kb.CROP_CYCLE[0])
        cur_idx = kb.CROP_CYCLE.index(cur_crop) if cur_crop in kb.CROP_CYCLE else -1
        s["crop_mode"] = kb.CROP_CYCLE[(cur_idx + 1) % len(kb.CROP_CYCLE)]
    elif key == "o":
        s["cam_top"] = not s["cam_top"]
    elif key == "c":
        cur_c = s["clips"]
        c_idx = kb.CLIP_CHOICES.index(cur_c) if cur_c in kb.CLIP_CHOICES else -1
        s["clips"] = kb.CLIP_CHOICES[(c_idx + 1) % len(kb.CLIP_CHOICES)]
    elif key == "s":
        s["subs"] = kb.SUBS_CHOICES[(kb.SUBS_CHOICES.index(s["subs"]) + 1)
                                    % len(kb.SUBS_CHOICES)]
    elif key == "b":
        d.view = "banner"
    elif key == "bb":
        d.view = "card"
    elif key == "bp" and idx is not None and idx < len(d.banners):
        s["banner"] = d.banners[idx]
    elif key == "bn":
        s["banner"] = ""
    elif key == "bpos" and idx_s in kb.BANNER_POSITIONS:
        s["banner_position"] = kb.BANNER_POSITIONS[idx_s]
        save_last_settings(s)
    elif key == "bsc" and idx is not None and idx in kb.BANNER_SCALES:
        s["banner_scale"] = idx
        save_last_settings(s)
    elif key == "bkey":
        cycle = ["off", "green", "black"]
        s["key_mode"] = cycle[(cycle.index(s.get("key_mode", "off")) + 1) % len(cycle)]
        save_last_settings(s)
    elif key == "bmode":
        s["banner_mode"] = "loop" if s.get("banner_mode", "loop") == "timed" else "timed"
        save_last_settings(s)
    elif key == "p":
        d.presets = list_presets()
        d.view = "presets"
    elif key == "pb":
        d.view = "card"
    elif key == "pp" and idx is not None and idx < len(d.presets):
        name = d.presets[idx]
        region = preset_region(name)
        if region:
            s["region"], s["preset"] = region, name
        d.view = "card"
    elif key == "a":
        await callback.answer("Ищу вебку локально…")
        t = 300.0 if s["source_mode"] == "stream" else 60.0
        asyncio.create_task(_auto_webcam(callback, d, t, sysinfo, use_base_time=False))
        return
    elif key == "wa" and d.webcam and d.webcam.get("region"):
        s["region"] = list(d.webcam["region"])
        s["preset"] = ""
        d.view = "card"
    elif key == "wn" and d.webcam:
        await callback.answer("Другой кадр…")
        asyncio.create_task(_auto_webcam(callback, d, d.webcam["t"] + 300.0, sysinfo, use_base_time=True))
        return
    elif key == "wp":
        d.presets = list_presets()
        d.view = "presets"
    elif key == "wb":
        d.view = "card"
    await callback.answer()
    await _refresh(callback, d)
