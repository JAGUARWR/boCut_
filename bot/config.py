"""Конфиг бота: TG_* из .env и последние настройки пользователя (1 тап)."""
from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from core import paths, runtime
from core.fs_utils import safe_replace_file

LAST_SETTINGS_PATH = runtime.bot_last_settings_path()
PRESETS_PATH = runtime.presets_path()
_SETTINGS_LOCK = threading.RLock()

DEFAULT_SETTINGS = {
    "source_mode": "video",        # video | stream
    "mode": "local",               # режим поиска моментов как в десктопе
    "hybrid": True,
    "crop_mode": "center",         # center | blur | split
    "cam_top": True,
    "cam_pct": 35,
    "region": [0.69, 0.66, 0.30, 0.33],
    "preset": "",
    "separator": False,
    "sep_color": "white",
    "banner": "demo_banner.png",   # демо-баннер по умолчанию (assets/banners)
    "key_mode": "off",             # off | green | black - удаление фона баннера
    "banner_mode": "loop",         # loop | timed (вставка с озвучкой 10-20 с)
    "banner_duck": 0.2,            # громкость фона во время озвучки баннера
    "banner_position": "top",
    "banner_offset": 320,
    "banner_scale": 60,
    "clips": 5,
    "subs": "Караоке",             # Караоке + ИИ | Караоке | Фразы | Выкл
    # Настройки пульта управления Studio через Telegram-бота.
    "preset_id": "",
    "preset_name": "",
    "subs_enabled": True,
    "sub_outline_enabled": True,
    "sub_highlight_enabled": True,
    "hook_enabled": False,
    "ai_search": False,
    "randomize_style_per_clip": False,
    "retention_random_start": False,
    "retention_selected": "ring_escape",
    "retention_selected_name": "Побег из колец",
    "auto_send_clips": False,
    "remote_crop_mode": "blur",
}

REMOTE_SETTING_KEYS = (
    "preset_id",
    "preset_name",
    "subs_enabled",
    "sub_outline_enabled",
    "sub_highlight_enabled",
    "hook_enabled",
    "ai_search",
    "randomize_style_per_clip",
    "retention_random_start",
    "retention_selected",
    "retention_selected_name",
    "auto_send_clips",
    "remote_crop_mode",
)

REMOTE_BOOL_KEYS = frozenset({
    "subs_enabled",
    "sub_outline_enabled",
    "sub_highlight_enabled",
    "hook_enabled",
    "ai_search",
    "randomize_style_per_clip",
    "retention_random_start",
    "auto_send_clips",
})


BOT_ID_ERROR = (
    "Указан ID самого бота, а не ваш личный Telegram ID. "
    "Узнайте свой ID через @userinfobot и вставьте его в поле Telegram ID."
)


class BotConfigError(RuntimeError):
    pass


def extract_bot_id(token: str | None) -> str | None:
    raw = str(token or "").strip()
    if ":" not in raw:
        return None
    head = raw.split(":", 1)[0].strip()
    return head if head.isdigit() else None


@dataclass
class BotConfig:
    token: str
    allowed_ids: set[int]
    banners_dir: Path
    auto_clean: bool
    max_upload_mb: int


def load_bot_config() -> BotConfig:
    token = (os.environ.get("TG_BOT_TOKEN") or "").strip()
    if not token:
        raise BotConfigError("TG_BOT_TOKEN не задан в .env - получите токен у @BotFather.")
    raw = (os.environ.get("TG_ALLOWED_USER_IDS") or "").strip()
    if not raw:
        raise BotConfigError(
            "TG_ALLOWED_USER_IDS пуст - бот не стартует: укажите свой Telegram user_id в .env.")
    # Разрешаем запятую, пробел, перевод строки и точку с запятой: пользователь
    # часто вставляет список из нескольких ID подряд.
    parts = [part for part in re.split(r"[,;\s]+", raw) if part]
    try:
        allowed = {int(part) for part in parts}
    except ValueError:
        raise BotConfigError(
            "TG_ALLOWED_USER_IDS: ожидаются целые user_id через запятую или пробел."
        )
    if not allowed:
        raise BotConfigError("TG_ALLOWED_USER_IDS не содержит ни одного user_id.")
    bot_id = extract_bot_id(token)
    if bot_id and int(bot_id) in allowed:
        raise BotConfigError(BOT_ID_ERROR)
    banners_raw = (os.environ.get("TG_BANNERS_DIR") or "").strip()
    if banners_raw:
        banners = Path(banners_raw)
        if not banners.is_absolute():
            banners = runtime.app_dir() / banners
    else:
        banners = runtime.banners_dir()
    auto_clean = (os.environ.get("TG_AUTO_CLEAN_TEMP") or "true").strip().lower() in (
        "1", "true", "yes", "on")
    try:
        max_mb = int((os.environ.get("TG_MAX_UPLOAD_MB") or "48").strip())
    except ValueError:
        max_mb = 48
    return BotConfig(token=token, allowed_ids=allowed, banners_dir=banners,
                     auto_clean=auto_clean, max_upload_mb=max(1, max_mb))


def _quarantine_last_settings() -> None:
    try:
        if not LAST_SETTINGS_PATH.is_file():
            return
        backup = LAST_SETTINGS_PATH.with_name(
            f"{LAST_SETTINGS_PATH.name}.corrupt-{int(time.time())}"
        )
        if not backup.exists():
            safe_replace_file(LAST_SETTINGS_PATH, backup)
    except OSError:
        pass


def load_last_settings() -> dict:
    settings = dict(DEFAULT_SETTINGS)
    try:
        data = json.loads(LAST_SETTINGS_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return settings
    except (OSError, ValueError):
        _quarantine_last_settings()
        return settings
    if not isinstance(data, dict):
        _quarantine_last_settings()
        return settings
    for key in DEFAULT_SETTINGS:
        if key in data:
            settings[key] = data[key]
    return settings


def save_last_settings(settings: dict) -> None:
    with _SETTINGS_LOCK:
        payload = {key: settings.get(key, default) for key, default in DEFAULT_SETTINGS.items()}
        LAST_SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = LAST_SETTINGS_PATH.with_name(
            f"{LAST_SETTINGS_PATH.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        )
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            safe_replace_file(tmp, LAST_SETTINGS_PATH)
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise


def load_remote_settings() -> dict:
    """Настройки пульта бота для новых запусков из Telegram."""
    all_settings = load_last_settings()
    return {key: all_settings.get(key, DEFAULT_SETTINGS[key]) for key in REMOTE_SETTING_KEYS}


def save_remote_settings(settings: dict) -> dict:
    """Обновляет только remote-ключи, не затирая старые локальные настройки."""
    with _SETTINGS_LOCK:
        merged = load_last_settings()
        for key in REMOTE_SETTING_KEYS:
            if key not in settings:
                continue
            value = settings[key]
            if key in REMOTE_BOOL_KEYS:
                value = bool(value)
            elif key in (
                "preset_id",
                "preset_name",
                "remote_crop_mode",
                "retention_selected",
                "retention_selected_name",
            ):
                value = str(value or "")
            merged[key] = value
        save_last_settings(merged)
        return {key: merged.get(key, DEFAULT_SETTINGS[key]) for key in REMOTE_SETTING_KEYS}


def resolve_bot_banner(banners_dir: Path | str, name: str) -> Path | None:
    """Безопасно разрешает имя баннера строго внутри папки баннеров."""
    clean = str(name or "").strip()
    if (
        not clean
        or clean in (".", "..")
        or any(ord(c) < 32 for c in clean)
        or "/" in clean
        or "\\" in clean
        or ":" in clean
        or ".." in Path(clean).parts
    ):
        return None
    try:
        base = Path(banners_dir).resolve()
        cand = (base / clean).resolve()
        if not cand.is_relative_to(base) or not cand.is_file():
            return None
        if cand.suffix.lower() not in paths.BANNER_EXTENSIONS:
            return None
        return cand
    except OSError:
        return None


def fix_missing_banner(settings: dict, banners_dir: Path, available: list[str]) -> None:
    """Сохранённый баннер мог быть удалён/переименован - подставляем основной."""
    name = settings.get("banner", "")
    if name and resolve_bot_banner(banners_dir, name) is not None:
        return
    default = DEFAULT_SETTINGS["banner"]
    if default and resolve_bot_banner(banners_dir, default) is not None:
        settings["banner"] = default
    elif available:
        settings["banner"] = available[0]
    else:
        settings["banner"] = ""
        return
    # Оформление относилось к старому баннеру - берём дефолты нового.
    for key in ("key_mode", "banner_mode", "banner_position",
                "banner_offset", "banner_scale"):
        settings[key] = DEFAULT_SETTINGS[key]


def list_banners(cfg: BotConfig) -> list[str]:
    if not cfg.banners_dir.is_dir():
        return []
    return sorted(p.name for p in cfg.banners_dir.iterdir()
                  if p.is_file() and p.suffix.lower() in paths.BANNER_EXTENSIONS)


def list_presets() -> list[str]:
    try:
        data = json.loads(PRESETS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    return sorted(name for name, item in data.items()
                  if isinstance(item, dict) and isinstance(item.get("region"), list)
                  and len(item["region"]) == 4)


def preset_region(name: str) -> list[float] | None:
    try:
        data = json.loads(PRESETS_PATH.read_text(encoding="utf-8"))
        region = data[name]["region"]
        return [float(v) for v in region]
    except (OSError, ValueError, KeyError, TypeError):
        return None
