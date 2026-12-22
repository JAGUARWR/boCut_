"""Транскрибация речи через faster-whisper и генерация ASS-субтитров для шортсов.

Модель работает на CPU (ctranslate2 на Windows не поддерживает CUDA).
Субтитры оформляются крупными фразами по 3-4 слова в нижней трети кадра.
"""
from __future__ import annotations

import contextlib
import gc
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from core import network, paths, runtime
from core.processor import CancelledError


class WhisperDownloadError(RuntimeError):
    """Модель речи не скачана ни с huggingface.co, ни с зеркала."""


HF_MIRROR_ENDPOINT = "https://hf-mirror.com"
HF_PRIMARY_ENDPOINT = "https://huggingface.co"
# Полная модель речи весит сотни МБ; обрывок < 10 МБ считаем недокачанным.
_MIN_MODEL_BIN_BYTES = 10 * 1024 * 1024
_WHISPER_ALLOW_PATTERNS = (
    "config.json",
    "preprocessor_config.json",
    "model.bin",
    "tokenizer.json",
    "vocabulary.*",
)
_WHISPER_DOWNLOAD_ERR_MSG = (
    "Не удалось скачать модель речи (нет доступа к Hugging Face). "
    "Включите системный VPN на 1–2 минуты для первого запуска — дальше модель работает офлайн"
)


@dataclass(frozen=True)
class Word:
    start: float
    end: float
    text: str
    hidden: bool = False
    censored: bool = False


# Встроенный словарь русских матерных корней без ложных срабатываний на «оскорблять»,
# «ребёнок», «хлеб», «команда», «художник», «подстрахуй», «рубля» и т.п.
_RU_MAT_PATTERNS = (
    re.compile(
        r"^(?:по|на|за|о|об|от|до|вы|при|раз|рас|пере|в|у|с|ни)?ху"
        r"(?:й[а-яё]*|я[а-яё]*|ю[а-яё]*|ё[а-яё]*|е(?:в|ё|и|й|л|м|н|р|с|т|ш)[а-яё]*"
        r"|и(?:л|м|т|ш|щ)[а-яё]*|ли[а-яё]{0,2}|ня[а-яё]*)$"
    ),
    re.compile(r"^[а-яё]*пизд[аеёиоуыюя][а-яё]*$"),
    re.compile(
        r"^(?:вы|в|до|за|из|ис|на|недо|о|об|от|пере|по|под|при|про|раз|рас|с|съ|у|"
        r"долбо|мозго|козло|мудо)?"
        r"(?:еб(?:а[лнст][а-яё]*|ё[бмнш][а-яё]*|у[йчт][а-яё]*|и[сщт][а-яё]*|"
        r"ут[а-яё]*|ну[а-яё]*|он[а-яё]*|л(?:а[нв][а-яё]*|о|и)|к[аиу])|"
        r"ёб(?:а[а-яё]*|н[а-яё]*|т[а-яё]*|у[а-яё]*|ы[а-яё]*|$)|"
        r"(?:у|за|съ|въ|объ|разъ|подъ|вые|до|на|по|про)ёб[а-яё]*)$"
    ),
    re.compile(r"^(?:вы|от)?бля(?:$|ть$|д[а-яё]*|ц[а-яё]*|х[а-яё]*)$"),
    re.compile(r"^(?:сук[аиу]|суч(?:к[аиу]|ар[аы]))$"),
    re.compile(
        r"^(?:пид[оа]?р[а-яё]*|пидр[а-яё]*|педик[а-яё]*|гондон[а-яё]*|"
        r"гандон[а-яё]*|шлюх[аеиуо][а-яё]*|муд(?:ак[а-яё]*|ил[аоы][а-яё]*|озвон[а-яё]*))$"
    ),
)


def is_profane_ru(text: str) -> bool:
    """Проверяет отдельное слово на русский мат (без ложных срабатываний на обычные корни)."""
    clean = re.sub(r"^[^a-zA-Zа-яА-ЯёЁ0-9]+|[^a-zA-Zа-яА-ЯёЁ0-9]+$", "", (text or "").lower())
    if not clean:
        return False
    # Токены с дефисом проверяем по частям («блять-то», «по-ебаному»).
    for part in clean.split("-"):
        if not part:
            continue
        # Исключаем редкое слово «хулиган» (ловит шаблон хули*).
        if part.startswith("хулиган"):
            continue
        if any(rx.match(part) for rx in _RU_MAT_PATTERNS):
            return True
    return False


def auto_censor_words(words: list[dict]) -> list[dict]:
    """Помечает слова с матерными корнями флагом censored=True."""
    out: list[dict] = []
    for w in words:
        item = dict(w)
        if is_profane_ru(str(item.get("word") or "")):
            item["censored"] = True
        out.append(item)
    return out


_MODELS: dict = {}

# Чанкованная транскрибация длинных VOD (фикс OOM на 4-часовых стримах).
# faster-whisper.decode_audio() читает весь файл одним float32-массивом:
# 4 часа @ 16 кГц = 233 548 117 сэмплов = ~891 МиБ. Короткие файлы идут
# прежним путём (один вызов transcribe), длинные режутся на куски.
WHISPER_CHUNK_THRESHOLD_SEC = 1200.0   # > 20 мин -> чанки
WHISPER_CHUNK_SEC = 900.0              # длина куска, 15 мин
WHISPER_CHUNK_OVERLAP_SEC = 2.0        # перекрытие соседних кусков, сек
WHISPER_DEDUPE_MARGIN_SEC = 0.15       # запас на стыке при дедупликации слов
_MIN_TAIL_CHUNK_SEC = 2.0              # хвост короче этого не режем отдельным чанком


def _chunk_step_sec() -> float:
    return max(1.0, WHISPER_CHUNK_SEC - WHISPER_CHUNK_OVERLAP_SEC)


def _is_tail_chunk_too_short(remaining_sec: float) -> bool:
    """Хвост <= перекрытия/2 с: предыдущий чанк уже дотянулся до конца файла."""
    return remaining_sec <= max(WHISPER_CHUNK_OVERLAP_SEC, _MIN_TAIL_CHUNK_SEC)


def count_long_audio_chunks(total_sec: float) -> int:
    """Число чанков по тем же правилам, что и цикл (без микро-хвоста в конце)."""
    total = max(0.0, float(total_sec))
    step = _chunk_step_sec()
    count = 0
    start = 0.0
    while start < total - 0.05:
        if _is_tail_chunk_too_short(total - start):
            break
        count += 1
        start += step
    return max(1, count)

# Библиотеки CUDA, без которых ctranslate2 падает на первом transcribe()
# (RuntimeError: Library cublas64_12.dll is not found or cannot be loaded).
_CUDA_RUNTIME_LIBS = ("cublas64_12.dll", "cudnn64_9.dll")

# Handle'ы os.add_dll_directory: их нельзя терять, иначе каталог перестаёт
# учитываться в поиске DLL. Регистрация выполняется один раз за процесс.
_DLL_DIR_HANDLES: list = []
_DLL_DIRS_READY = False

# Разовая автодокачка CUDA: не пытаемся повторять её на каждом проекте.
_CUDA_AUTO_INSTALL_TRIED = False


def _auto_cuda_enabled() -> bool:
    return (os.environ.get("BOCUT_AUTO_CUDA") or "1").strip().lower() not in ("0", "false", "off", "no")


def _nvidia_gpu_present() -> bool:
    """Есть ли карта NVIDIA (без требования установленных CUDA-библиотек)."""
    try:
        from core import cuda_installer

        return cuda_installer.has_nvidia_gpu()
    except Exception:
        return False

_ASS_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Shorts,{font},{size},{primary},{secondary},{outline},&H80000000,-1,0,0,0,100,100,0,0,1,{outline_width},{shadow_width},2,60,60,{margin_v},1
{extra_styles}
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def _hex_to_ass_bgr(hex_color: str, fallback: str = "FFFFFF") -> str:
    """#RRGGBB / #RGB -> &H00BBGGRR с переворотом R/B и безопасным фолбэком."""
    clean = (hex_color or "").strip().lstrip("#")
    if len(clean) == 3 and all(c in "0123456789abcdefABCDEF" for c in clean):
        clean = "".join(ch * 2 for ch in clean)
    if len(clean) != 6 or any(c not in "0123456789abcdefABCDEF" for c in clean):
        clean = (fallback or "FFFFFF").strip().lstrip("#")
        if len(clean) == 3:
            clean = "".join(ch * 2 for ch in clean)
        if len(clean) != 6 or any(c not in "0123456789abcdefABCDEF" for c in clean):
            clean = "FFFFFF"
    clean = clean.upper()
    return "&H00" + clean[4:6] + clean[2:4] + clean[0:2]


def _hex_to_ass_abgr(hex_color: str, opacity: float = 1.0, fallback: str = "000000") -> str:
    clean = str(hex_color or "").strip().lstrip("#")
    if len(clean) != 6 or any(c not in "0123456789abcdefABCDEF" for c in clean):
        clean = fallback
    clean = clean.upper()
    op = max(0.0, min(1.0, float(opacity)))
    alpha = max(0, min(255, round((1.0 - op) * 255)))
    return f"&H{alpha:02X}" + clean[4:6] + clean[2:4] + clean[0:2]


def _sanitize_ass_text(value: object) -> str:
    """Нормализует пользовательский текст для ASS: без CR/LF, обратных слэшей и {...}."""
    text = str(value if value is not None else "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]*\n[ \t]*", " ", text)
    # Полноширинный обратный слэш безопасно нейтрализует \N, \n, \h и теги.
    text = text.replace("\\", "\uFF3C")
    return text.replace("{", "(").replace("}", ")")


def wrap_hook_text(
    text: str,
    max_width_pct: int = 84,
    font_size: int = 58,
    uppercase: bool = False,
) -> str:
    """Переносит текст хука на 2-3 строки с учётом ширины и размера шрифта."""
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    raw = raw.replace("\\", "\uFF3C").replace("{", "(").replace("}", ")")
    if uppercase:
        raw = raw.upper()
    if not raw:
        return ""
    if "\n" in raw:
        return "\\N".join(part.strip() for part in raw.splitlines() if part.strip())
    max_px = 1080.0 * (max(50, min(96, int(max_width_pct))) / 100.0)
    approx_chars = max(10, int(max_px / max(12.0, float(font_size) * 0.56)))
    words = raw.split()
    if len(raw) <= approx_chars or len(words) <= 1:
        return raw
    lines: list[str] = []
    cur: list[str] = []
    for w in words:
        cand = " ".join(cur + [w])
        if cur and len(cand) > approx_chars and len(lines) < 2:
            lines.append(" ".join(cur))
            cur = [w]
        else:
            cur.append(w)
    if cur:
        lines.append(" ".join(cur))
    return "\\N".join(lines[:3])


def _hook_style_and_event(
    hook: dict | None,
    duration: float,
    font_name: str = "Montserrat ExtraBold",
    top_badge: str | dict | None = None,
) -> tuple[str, str]:
    styles: list[str] = []
    events: list[str] = []
    font = (font_name or "Montserrat ExtraBold").replace(",", " ").strip() or "Montserrat ExtraBold"
    end_ts = _ass_time(max(0.2, duration))

    if isinstance(top_badge, dict):
        badge_enabled = bool(top_badge.get("enabled", True))
        badge_clean = _sanitize_ass_text(top_badge.get("text") or "").strip()
        if badge_enabled and badge_clean:
            styles.append(
                f"Style: PartBadge,{font},58,&H00FFFFFF,&H00FFFFFF,&H00121212,&HB0000000,"
                "-1,0,0,0,100,100,1,0,3,14,0,8,60,60,60,1"
            )
            badge_y = max(40, min(1750, int(top_badge.get("y", 140))))
            x_custom = top_badge.get("x")
            x_align = str(top_badge.get("x_align") or "center")
            if x_custom is not None:
                badge_x = max(40, min(1040, int(x_custom)))
                an = 5
            elif x_align == "left":
                badge_x, an = 70, 4
            elif x_align == "right":
                badge_x, an = 1010, 6
            else:
                badge_x, an = 540, 5
            events.append(
                f"Dialogue: 2,0:00:00.00,{end_ts},PartBadge,,0,0,0,,{{\\an{an}\\pos({badge_x},{badge_y})}}{badge_clean}"
            )
    else:
        badge_clean = _sanitize_ass_text(top_badge or "").strip()
        if badge_clean:
            styles.append(
                f"Style: PartBadge,{font},58,&H00FFFFFF,&H00FFFFFF,&H00121212,&HB0000000,"
                "-1,0,0,0,100,100,1,0,3,14,0,8,60,60,60,1"
            )
            badge_y = 175 if (hook and hook.get("enabled") and str(hook.get("text") or "").strip()) else 235
            events.append(
                f"Dialogue: 2,0:00:00.00,{end_ts},PartBadge,,0,0,0,,{{\\an5\\pos(540,{badge_y})}}{badge_clean}"
            )

    if hook and hook.get("enabled") and str(hook.get("text") or "").strip():
        size = max(24, min(140, int(hook.get("font_size") or hook.get("size") or 58)))
        max_w_pct = max(50, min(96, int(hook.get("max_width_pct") or 84)))
        uppercase = bool(hook.get("uppercase", False))
        text = wrap_hook_text(str(hook["text"]), max_width_pct=max_w_pct, font_size=size, uppercase=uppercase)
        hook_font = (str(hook.get("font_name") or "") or font).replace(",", " ").strip() or font
        if hook_font.lower() == "montserrat":
            hook_font = "Montserrat ExtraBold"

        if hook.get("x_pct") is not None:
            x_pct = max(10.0, min(90.0, float(hook["x_pct"])))
            pos_x = round(1080.0 * x_pct / 100.0)
        else:
            pos_x = 540

        if hook.get("y_pct") is not None:
            y_pct = max(8.0, min(88.0, float(hook["y_pct"])))
            pos_y = round(1920.0 * y_pct / 100.0)
        else:
            pos_y = max(40, min(1860, int(hook.get("y", 220))))

        primary = _hex_to_ass_bgr(str(hook.get("text_color") or hook.get("color") or "#FFFFFF"))
        bg_style = str(hook.get("bg_style") or ("none" if "bg_style" not in hook else "dark_box")).strip().lower()
        bg_opacity = max(0.0, min(1.0, float(hook.get("bg_opacity", 0.75))))
        outline_w = max(0, min(8, int(hook.get("outline_width", 3))))

        if hook.get("duration_sec") is not None:
            h_dur = max(0.2, min(float(duration), max(1.5, min(10.0, float(hook["duration_sec"])))))
            hook_end_ts = _ass_time(h_dur)
        else:
            hook_end_ts = end_ts

        if bg_style == "none":
            styles.append(
                f"Style: Hook,{hook_font},{size},{primary},&H00FFFFFF,&H00000000,&H80000000,"
                f"-1,0,0,0,100,100,0,0,1,{outline_w},2,5,60,60,60,1"
            )
        else:
            default_bg = "#FFFFFF" if bg_style == "light_box" else ("#FACC15" if bg_style == "accent_box" else "#000000")
            bg_hex = str(hook.get("bg_color") or default_bg)
            box_abgr = _hex_to_ass_abgr(bg_hex, opacity=bg_opacity, fallback="000000")
            styles.append(
                f"Style: Hook,{hook_font},{size},{primary},&H00FFFFFF,{box_abgr},{box_abgr},"
                "-1,0,0,0,100,100,0,0,3,12,0,5,60,60,60,1"
            )
        events.append(
            f"Dialogue: 2,0:00:00.00,{hook_end_ts},Hook,,0,0,0,,{{\\an5\\pos({pos_x},{pos_y})\\fad(150,250)}}{text}"
        )

    return "\n".join(styles), "\n".join(events)


def _fmt_mmss(seconds: float) -> str:
    sec = max(0, round(seconds))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _whisper_repo_id(model_size: str) -> str:
    if model_size == "large-v3-turbo":
        try:
            from faster_whisper import utils as fw_utils

            if "large-v3-turbo" in getattr(fw_utils, "_MODELS", {}):
                return fw_utils._MODELS["large-v3-turbo"]
        except Exception:
            pass
        return "deepdml/faster-whisper-large-v3-turbo-ct2"
    try:
        from faster_whisper import utils as fw_utils

        if "/" in model_size:
            return model_size
        return fw_utils._MODELS.get(model_size, f"Systran/faster-whisper-{model_size}")
    except Exception:
        return model_size if "/" in model_size else f"Systran/faster-whisper-{model_size}"


def resolve_whisper_model(
    requested: str | None = None,
    *,
    cuda_available: bool | None = None,
    vram_mb: int | None = None,
) -> str:
    """Выбирает модель Whisper: 'auto' -> 'large-v3-turbo' при CUDA и VRAM >= 6000 МБ, иначе 'small'."""
    req = (requested or os.environ.get("WHISPER_MODEL") or "auto").strip().lower()
    if req in ("small", "medium", "large-v3-turbo"):
        return req
    if cuda_available is None:
        try:
            import ctranslate2

            cuda_available = int(ctranslate2.get_cuda_device_count()) > 0
        except Exception:
            cuda_available = False
    if not cuda_available:
        return "small"
    vram = runtime.get_nvidia_vram_mb() if vram_mb is None else int(vram_mb)
    return "large-v3-turbo" if vram >= 6000 else "small"


_OOM_MARKERS = (
    "out of memory",
    "outofmemory",
    "cuda out of memory",
    "failed to allocate",
    "insufficient memory",
    "not enough memory",
    "недостаточно памяти",
)


def is_oom_error(exc: BaseException | str) -> bool:
    """Реальный OOM (а не любая CUDA-ошибка) — только он разрешает понижение модели."""
    low = str(exc or "").lower()
    return any(marker in low for marker in _OOM_MARKERS)


def _is_valid_model_dir(model_dir: Path) -> bool:
    """Целостность модели: model.bin > 10 МБ, config.json и tokenizer.json на месте."""
    bin_path = model_dir / "model.bin"
    cfg_path = model_dir / "config.json"
    tok_path = model_dir / "tokenizer.json"
    try:
        return (
            bin_path.is_file()
            and bin_path.stat().st_size > _MIN_MODEL_BIN_BYTES
            and cfg_path.is_file()
            and tok_path.is_file()
        )
    except OSError:
        return False


def _find_valid_cached_snapshot(model_size: str, cache_dir: Path) -> Path | None:
    """Возвращает полный локальный снапшот из cache_dir, если в нём реально есть model.bin."""
    direct = Path(model_size)
    if direct.is_dir() and _is_valid_model_dir(direct):
        return direct
    repo_id = _whisper_repo_id(model_size)
    snap_root = cache_dir / f"models--{repo_id.replace('/', '--')}" / "snapshots"
    if not snap_root.is_dir():
        return None
    try:
        candidates = sorted(
            (p for p in snap_root.iterdir() if p.is_dir() and _is_valid_model_dir(p)),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return None
    return candidates[0] if candidates else None


def _configure_hf_timeouts() -> None:
    os.environ["HF_HUB_DOWNLOAD_TIMEOUT"] = "120"
    os.environ["HF_HUB_ETAG_TIMEOUT"] = "60"
    try:
        import huggingface_hub.constants as hf_constants

        hf_constants.HF_HUB_DOWNLOAD_TIMEOUT = 120
        hf_constants.HF_HUB_ETAG_TIMEOUT = 60
    except Exception:
        pass


@contextlib.contextmanager
def _hf_download_env(endpoint: str | None, proxy: str | None):
    """Выставляет HF_ENDPOINT и прокси на время скачивания, восстанавливает в finally."""
    import huggingface_hub.constants as hf_constants

    proxy_vars = ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
    with network.HF_ENV_LOCK:
        saved_env = {k: os.environ.get(k) for k in ("HF_ENDPOINT", *proxy_vars)}
        saved_endpoint = hf_constants.ENDPOINT
        try:
            if endpoint:
                os.environ["HF_ENDPOINT"] = endpoint
                hf_constants.ENDPOINT = endpoint
            if proxy:
                for k in proxy_vars:
                    os.environ[k] = proxy
            else:
                # Прямая попытка: убираем прокси, чтобы huggingface_hub не ушёл через VPN.
                for k in proxy_vars:
                    os.environ.pop(k, None)
            yield
        finally:
            for k, v in saved_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            hf_constants.ENDPOINT = saved_endpoint


def _whisper_download_strategies(proxy: str | None) -> list[tuple[str, str, str | None]]:
    """До 4 маршрутов: HF через прокси -> HF напрямую -> зеркало напрямую -> зеркало через прокси."""
    strategies: list[tuple[str, str, str | None]] = []
    if proxy:
        strategies.append(("huggingface.co через прокси", HF_PRIMARY_ENDPOINT, proxy))
    strategies.append(("huggingface.co напрямую", HF_PRIMARY_ENDPOINT, None))
    strategies.append(("hf-mirror.com напрямую", HF_MIRROR_ENDPOINT, None))
    if proxy:
        strategies.append(("hf-mirror.com через прокси", HF_MIRROR_ENDPOINT, proxy))
    return strategies


def _short_error_reason(exc: Exception | None) -> str:
    """Короткая понятная причина сбоя для лога/отчёта (таймаут / SSL / DNS / 403…)."""
    if exc is None:
        return "неизвестная ошибка"
    text = " ".join(str(exc).split())
    low = text.lower()
    if isinstance(exc, TimeoutError) or "timed out" in low or "timeout" in low:
        kind = "таймаут"
    elif "ssl" in low or "eof" in low or "handshake" in low:
        kind = "SSL/обрыв соединения"
    elif "getaddrinfo" in low or "name or service not known" in low or "dns" in low:
        kind = "DNS"
    elif "403" in low:
        kind = "403 Forbidden"
    elif "401" in low:
        kind = "401 Unauthorized"
    elif "429" in low:
        kind = "429 Too Many Requests"
    else:
        kind = type(exc).__name__
    return f"{kind}: {text[:160]}"


def _make_hf_tqdm_class(
    model_size: str,
    progress: Callable[[str, float], None] | None,
    log: Callable[[str], None] | None,
    cancel_event=None,
    progress_bytes: Callable[[float, float, str], None] | None = None,
):
    try:
        from tqdm.auto import tqdm as _BaseTqdm
    except Exception:
        return None

    state = {"last_emit": 0.0, "last_log": 0.0}

    class _HFProgressTqdm(_BaseTqdm):
        def __init__(self, *args, **kwargs):
            kwargs.setdefault("disable", True)
            super().__init__(*args, **kwargs)
            self._t0 = time.monotonic()
            self._cur = float(getattr(self, "n", 0) or 0)

        def update(self, n=1):
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledError("Скачивание модели отменено пользователем")
            res = super().update(n)
            self._cur += float(n or 0)
            total = float(self.total or 0)
            cur = max(float(self.n or 0), self._cur)
            now = time.monotonic()
            # Отслеживаем байтовые прогресс-бары (>10 КБ), чтобы не перебивать счётчик файлов
            if total > 10240 and (now - state["last_emit"] >= 0.35 or cur >= total):
                state["last_emit"] = now
                elapsed = max(0.1, now - self._t0)
                speed_bps = cur / elapsed
                frac = min(1.0, max(0.0, cur / total))
                cur_mb = cur / (1024 * 1024)
                tot_mb = total / (1024 * 1024)
                spd_mbs = speed_bps / (1024 * 1024)
                eta_s = max(0.0, (total - cur) / max(1.0, speed_bps))
                msg = (
                    f"Скачивание модели {model_size}: {frac:.0%} · "
                    f"{cur_mb:.0f} / {tot_mb:.0f} МБ · {spd_mbs:.1f} МБ/с · ETA {_fmt_mmss(eta_s)}"
                )
                if progress:
                    progress(msg, frac)
                if progress_bytes:
                    progress_bytes(cur, total, str(getattr(self, "desc", "") or ""))
                if log and (now - state["last_log"] >= 5.0):
                    state["last_log"] = now
                    log(msg)
            return res

    return _HFProgressTqdm


def _download_whisper_snapshot(
    repo_id: str,
    cache_dir: Path,
    endpoint: str | None,
    proxy: str | None = None,
    *,
    model_size: str = "small",
    progress: Callable[[str, float], None] | None = None,
    log: Callable[[str], None] | None = None,
    cancel_event=None,
    progress_bytes: Callable[[float, float, str], None] | None = None,
) -> Path:
    import huggingface_hub

    _configure_hf_timeouts()
    tqdm_cls = _make_hf_tqdm_class(
        model_size, progress, log, cancel_event=cancel_event, progress_bytes=progress_bytes
    )
    dl_kwargs: dict = {
        "cache_dir": str(cache_dir),
        "allow_patterns": list(_WHISPER_ALLOW_PATTERNS),
        "etag_timeout": 60,
        "max_workers": 4,
        "endpoint": endpoint,
    }
    if tqdm_cls is not None:
        dl_kwargs["tqdm_class"] = tqdm_cls
    with _hf_download_env(endpoint, proxy):
        local_path = Path(huggingface_hub.snapshot_download(repo_id, **dl_kwargs))
    if not _is_valid_model_dir(local_path):
        raise RuntimeError(f"Скачивание неполное — отсутствует полный model.bin в {local_path}")
    return local_path


def _is_network_or_incomplete_error(exc: Exception) -> bool:
    low = str(exc).lower()
    markers = (
        "ssl", "timeout", "timed out", "handshake", "eof", "connection",
        "maxretriesexceeded", "connecttimeout", "readtimeout", "network",
        "model.bin", "localentrynotfound", "offline", "cannot find", "403", "429", "502", "503", "504",
    )
    return any(m in low for m in markers) or isinstance(exc, (TimeoutError, ConnectionError, OSError))


def _load_whisper_model(
    WhisperModel,
    model_size: str,
    device: str,
    compute_type: str,
    cpu_threads: int,
    log: Callable[[str], None],
    progress: Callable[[str, float], None] | None = None,
    cancel_event=None,
):
    cache_dir = Path(paths.MODELS_CACHE_DIR)
    cache_dir.mkdir(parents=True, exist_ok=True)
    _configure_hf_timeouts()
    eff_threads = int(cpu_threads) if cpu_threads > 0 else max(2, min(8, os.cpu_count() or 4))
    base_kwargs: dict = {
        "device": device,
        "compute_type": compute_type,
        "download_root": str(cache_dir),
    }
    if device == "cpu":
        base_kwargs["cpu_threads"] = eff_threads

    direct = Path(model_size)
    if direct.is_dir() and _is_valid_model_dir(direct):
        if progress:
            progress(f"Загрузка модели в память ({device}/{compute_type})…", 0.01)
        return WhisperModel(str(direct), local_files_only=True, **base_kwargs)

    from core import models_manager

    bundled = models_manager.resolve_bundled_whisper_dir(model_size)
    if bundled is not None:
        try:
            log(f"Использую встроенную офлайн-модель Whisper ({model_size})…")
            if progress:
                progress(f"Загрузка модели в память ({device}/{compute_type})…", 0.01)
            return WhisperModel(str(bundled), local_files_only=True, **base_kwargs)
        except Exception as b_exc:
            if device == "cuda" and not _is_network_or_incomplete_error(b_exc):
                raise
            log(f"Встроенная модель Whisper не открылась ({b_exc}), проверяю кэш…")

    # Если полноценный снапшот с model.bin уже скачан — сразу открываем офлайн без лишних запросов
    cached = _find_valid_cached_snapshot(model_size, cache_dir)
    if cached is not None:
        try:
            log(f"Использую локальный кэш Whisper ({cached.parent.parent.name})…")
            if progress:
                progress(f"Загрузка модели в память ({device}/{compute_type})…", 0.01)
            return WhisperModel(str(cached), local_files_only=True, **base_kwargs)
        except Exception as cache_exc:
            if device == "cuda" and not _is_network_or_incomplete_error(cache_exc):
                raise
            log(f"Локальный кэш не открылся ({cache_exc}), пробую докачать…")

    # Последовательный перебор маршрутов с таймаутами и логом каждой попытки.
    repo_id = _whisper_repo_id(model_size)
    proxy = network.resolve_active_proxy(probe_local=True)
    last_exc: Exception | None = None
    for label, endpoint, use_proxy in _whisper_download_strategies(proxy):
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError("Скачивание модели отменено пользователем")
        cached = _find_valid_cached_snapshot(model_size, cache_dir)
        if cached is not None:
            try:
                if progress:
                    progress(f"Загрузка модели в память ({device}/{compute_type})…", 0.01)
                return WhisperModel(str(cached), local_files_only=True, **base_kwargs)
            except Exception:
                pass
        log(f"Скачивание модели {model_size} ({label})…")
        if progress:
            progress(f"Скачивание модели {model_size} ({label})…", 0.0)
        try:
            local_path = _download_whisper_snapshot(
                repo_id,
                cache_dir,
                endpoint,
                proxy=use_proxy,
                model_size=model_size,
                progress=progress,
                log=log,
                cancel_event=cancel_event,
            )
            if progress:
                progress(f"Загрузка модели в память ({device}/{compute_type})…", 0.01)
            return WhisperModel(str(local_path), local_files_only=True, **base_kwargs)
        except Exception as exc:
            last_exc = exc
            if device == "cuda" and not _is_network_or_incomplete_error(exc):
                raise
            log(f"Маршрут «{label}» не удался: {_short_error_reason(exc)}")
            continue

    reason = _short_error_reason(last_exc)
    log(f"Модель речи не скачана ни одним маршрутом. Последняя ошибка: {reason}")
    raise WhisperDownloadError(f"{_WHISPER_DOWNLOAD_ERR_MSG}. Последняя ошибка: {reason}") from last_exc


def _site_packages_dirs() -> list[Path]:
    """Каталоги site-packages, где pip раскладывает пакеты nvidia-*."""
    dirs: list[Path] = []
    try:
        import sysconfig

        purelib = sysconfig.get_paths().get("purelib")
        if purelib:
            dirs.append(Path(purelib))
    except Exception:
        pass
    try:
        import site

        dirs.extend(Path(p) for p in site.getsitepackages())
        user_site = site.getusersitepackages()
        if user_site:
            dirs.append(Path(user_site))
    except Exception:
        pass
    return dirs


def _cuda_lib_dirs() -> list[Path]:
    """Где искать cublas64_12.dll / cudnn, если их нет в системном PATH.

    Приоритет: папка данных приложения (%LOCALAPPDATA%\\boCut\\bin, куда их
    докачивает cuda_installer) -> каталог пакета ctranslate2 (там wheel кладёт
    свои DLL) -> wheel-пакеты nvidia-* -> bin рядом с приложением.
    """
    dirs: list[Path] = []
    try:
        dirs.append(runtime.user_data_dir() / "bin")
    except Exception:
        pass
    try:
        import ctranslate2

        ct2_dir = Path(ctranslate2.__file__).resolve().parent
        dirs.append(ct2_dir)
        dirs.append(ct2_dir / "bin")
    except Exception:
        pass
    try:
        import importlib.util

        for pkg in ("nvidia.cublas", "nvidia.cudnn"):
            try:
                spec = importlib.util.find_spec(pkg)
            except (ImportError, ValueError):
                spec = None
            origin = getattr(spec, "origin", None) if spec is not None else None
            if origin:
                dirs.append(Path(origin).resolve().parent / "bin")
    except Exception:
        pass
    for sp in _site_packages_dirs():
        dirs.append(sp / "nvidia" / "cublas" / "bin")
        dirs.append(sp / "nvidia" / "cudnn" / "bin")
    try:
        for base in (runtime.bundle_dir(), runtime.app_dir()):
            dirs.append(base / "bin")
    except Exception:
        pass

    unique: list[Path] = []
    seen: set[str] = set()
    for d in dirs:
        key = str(d).lower()
        if key not in seen:
            seen.add(key)
            unique.append(d)
    return unique


def _ensure_cuda_dll_dirs() -> None:
    """Один раз за процесс добавляет каталоги CUDA в DLL search path Windows.

    os.add_dll_directory() возвращает handle: если его потерять, каталог
    перестанет учитываться, поэтому handle'ы живут в модульном списке.
    """
    global _DLL_DIRS_READY
    if _DLL_DIRS_READY or os.name != "nt":
        return
    _DLL_DIRS_READY = True
    for directory in _cuda_lib_dirs():
        try:
            if directory.is_dir():
                _DLL_DIR_HANDLES.append(os.add_dll_directory(str(directory)))
        except (OSError, AttributeError):
            continue


def refresh_cuda_dll_dirs() -> None:
    """Повторно регистрирует каталоги DLL и сбрасывает кэш моделей.

    Нужна после докачки CUDA: без неё ctranslate2 останется на CPU до
    перезапуска студии, потому что путь уже «проверен» при старте процесса,
    а загруженная CPU-модель закэширована в _MODELS.
    """
    global _DLL_DIRS_READY
    _DLL_DIRS_READY = False
    _ensure_cuda_dll_dirs()
    try:
        _MODELS.clear()
    except Exception:
        pass


def _cuda_runtime_problem() -> str | None:
    """Pre-flight проверка CUDA-библиотек до загрузки модели и декодирования.

    ctranslate2 грузит cublas64_12.dll лениво, при первом mdl.transcribe(), поэтому
    без этой проверки прогон сначала полностью декодирует аудио (на 4-часовом VOD
    это минуты), и только потом падает. Возвращает имя недостающей библиотеки
    или None, если всё на месте (и на не-Windows платформах).
    """
    if os.name != "nt":
        return None
    import ctypes

    # pip-пакеты nvidia-* кладут DLL вне PATH: без add_dll_directory их не видно.
    _ensure_cuda_dll_dirs()
    for lib in _CUDA_RUNTIME_LIBS:
        try:
            ctypes.WinDLL(lib)
        except (OSError, AttributeError):
            return lib
    return None


def _release_model(model, cache_key=None):
    """Снимает ссылки на модель, чтобы VRAM/RAM освободились до загрузки CPU-копии.

    Возвращает None: вызывающая сторона обязана присвоить результат обратно,
    иначе локальная ссылка на GPU-модель останется живой и память не вернётся.
    """
    if cache_key is not None:
        _MODELS.pop(cache_key, None)
    del model
    gc.collect()


def _ffmpeg_bin() -> str | None:
    try:
        from utils.system_check import check_system

        return check_system().ffmpeg or None
    except Exception:
        return None


def _probe_media_duration(src: Path) -> float:
    try:
        from core import splitter
        from utils.system_check import check_system

        ffprobe = check_system().ffprobe
        if not ffprobe:
            return 0.0
        return max(0.0, float(splitter.probe_duration(ffprobe, src)))
    except Exception:
        return 0.0


def _norm_word_token(text: str) -> str:
    return re.sub(r"[^\w]", "", (text or "").lower())


def _dedupe_chunk_boundary(
    existing_words: list[Word],
    chunk_words: list[Word],
    prev_end: float,
) -> list[Word]:
    """Фильтрует стык чанков: убирает дубли в [prev_end-0.15..prev_end] и спасает обрезанные на границе слова."""
    keep_from = prev_end - WHISPER_DEDUPE_MARGIN_SEC
    tail = [w for w in existing_words[-16:] if w.end >= prev_end - 1.0]
    last_tail_end = tail[-1].end if tail else 0.0

    def _is_dup(w: Word) -> bool:
        norm_w = _norm_word_token(w.text)
        mid = (w.start + w.end) / 2.0
        for prev in tail:
            if min(w.end, prev.end) - max(w.start, prev.start) > 0.04:
                return True
            norm_p = _norm_word_token(prev.text)
            if norm_w and norm_w == norm_p and abs(w.start - prev.start) <= 0.35:
                return True
            if prev.end >= keep_from and mid <= prev.end - 0.02:
                return True
        return False

    kept: list[Word] = []
    for w in chunk_words:
        mid = (w.start + w.end) / 2.0
        if mid < keep_from:
            # Слово из зоны перекрытия берём только если оно попало точно на срез
            # (конец >= prev_end - 0.08), предыдущий чанк дотянулся до границы и это не дубль.
            if tail and w.end >= prev_end - 0.08 and w.start >= last_tail_end - 0.02 and not _is_dup(w):
                kept.append(w)
            continue
        if w.start <= prev_end + 0.5 and _is_dup(w):
            continue
        kept.append(w)
    return kept


_CHUNK_DECODE_ERROR = threading.local()


def _record_chunk_decode_error(text: str) -> None:
    _CHUNK_DECODE_ERROR.text = (text or "").strip()[-800:]


def take_chunk_decode_error() -> str:
    """Возвращает и очищает причину последнего сбоя декодирования (на поток)."""
    text = getattr(_CHUNK_DECODE_ERROR, "text", "")
    _CHUNK_DECODE_ERROR.text = ""
    return text


def _decode_err_text(raw) -> str:
    if not raw:
        return ""
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace").strip()
    return str(raw).strip()


def _chunk_pipe_cmd(
    ffmpeg_bin: str,
    src: Path,
    start: float,
    dur: float,
    *,
    accurate: bool = False,
    ignore_err: bool = False,
) -> list[str]:
    cmd = [ffmpeg_bin, "-nostdin", "-v", "error"]
    if ignore_err:
        # Битый/обрезанный хвост VOD: игнорируем ошибки декодера.
        cmd += ["-err_detect", "ignore_err"]
    seek = ["-ss", f"{max(0.0, start):.3f}", "-t", f"{max(0.05, dur):.3f}"]
    if accurate:
        # Точный seek: вход открывается до -ss, иначе на VOD у EOF бывает пусто.
        cmd += ["-i", str(src), *seek]
    else:
        cmd += [*seek, "-i", str(src)]
    cmd += ["-vn", "-ac", "1", "-ar", "16000", "-acodec", "pcm_s16le", "-f", "s16le", "pipe:1"]
    return cmd


def _run_pipe_cmd(
    cmd: list[str],
    timeout_s: float,
    cancel_event=None,
) -> tuple[int | None, bytes, str]:
    """Запускает ffmpeg, читает stdout+stderr без дедлока. Возвращает (rc, out, err)."""
    from utils.system_check import run_hidden

    if cancel_event is None:
        proc = run_hidden(cmd, capture_output=True, timeout=timeout_s)
        return proc.returncode, proc.stdout or b"", _decode_err_text(proc.stderr)

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=runtime.clean_subprocess_env(),
        **runtime.subprocess_hidden_kwargs(),
    )
    out_buf: list[bytes] = []
    err_buf: list[bytes] = []

    def _drain(pipe, buf: list[bytes]) -> None:
        if pipe is None:
            return
        try:
            while True:
                block = pipe.read(256 * 1024)
                if not block:
                    break
                if not isinstance(block, (bytes, bytearray)):
                    # Защита от mock-объектов в тестах: Mock.read() всегда truthy.
                    break
                buf.append(bytes(block))
        except Exception:
            pass

    t_out = threading.Thread(target=_drain, args=(proc.stdout, out_buf), daemon=True)
    t_err = threading.Thread(target=_drain, args=(proc.stderr, err_buf), daemon=True)
    t_out.start()
    t_err.start()
    deadline = time.monotonic() + timeout_s
    try:
        while proc.poll() is None:
            if cancel_event.is_set():
                runtime.kill_process_tree(proc)
                t_out.join(timeout=2.0)
                t_err.join(timeout=2.0)
                raise CancelledError("Транскрибация отменена пользователем")
            if time.monotonic() >= deadline:
                runtime.kill_process_tree(proc)
                t_out.join(timeout=2.0)
                t_err.join(timeout=2.0)
                return None, b"", "ffmpeg не уложился в таймаут"
            cancel_event.wait(0.1)
        t_out.join(timeout=5.0)
        t_err.join(timeout=3.0)
        return proc.returncode, b"".join(out_buf), _decode_err_text(b"".join(err_buf))
    finally:
        if proc.poll() is None:
            runtime.kill_process_tree(proc)
        try:
            proc.wait(timeout=2.0)
        except Exception:
            pass
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except OSError:
                    pass


def _read_chunk_audio(ffmpeg_bin: str, src: Path, start: float, dur: float, cancel_event=None):
    """Декодирует кусок аудио в float32 ~55 МБ (15 мин @ 16 кГц).

    При ошибке ffmpeg делает один фолбэк: -err_detect ignore_err + точный seek
    после -i. Пустой успешный ответ (rc=0) — это EOF дорожки, а не сбой.
    """
    import numpy as np

    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError("Транскрибация отменена пользователем")

    take_chunk_decode_error()
    timeout_s = max(180.0, dur)
    cmd = _chunk_pipe_cmd(ffmpeg_bin, src, start, dur)
    rc, raw, err = _run_pipe_cmd(cmd, timeout_s, cancel_event)
    if rc is None:
        _record_chunk_decode_error(err)
        return None
    if rc != 0:
        fallback = _chunk_pipe_cmd(ffmpeg_bin, src, start, dur, accurate=True, ignore_err=True)
        rc2, raw2, err2 = _run_pipe_cmd(fallback, timeout_s, cancel_event)
        if rc2 != 0 or not raw2:
            _record_chunk_decode_error(err2 or err or f"ffmpeg код {rc2}")
            return None
        raw = raw2
    elif not raw:
        # Успешный ffmpeg без данных = физический конец аудиодорожки.
        _record_chunk_decode_error("ffmpeg вернул пустой поток (EOF)")
        return None

    chunk = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    del raw
    gc.collect()
    return chunk if chunk.size else None


def _extract_whisper_wav(src: Path, progress=None) -> Path | None:
    """Готовит 16 кГц mono WAV для коротких файлов (длинные идут чанками)."""
    if src.suffix.lower() == ".wav" or not src.is_file():
        return None
    wav_path: Path | None = None
    try:
        from utils.system_check import check_system, run_hidden
        ffmpeg_bin = check_system().ffmpeg
        if not ffmpeg_bin:
            return None
        wav_dir = Path(paths.TEMP_DIR) / "whisper_wav"
        wav_dir.mkdir(parents=True, exist_ok=True)
        wav_path = wav_dir / f"w_{os.getpid()}_{int(time.time() * 1000)}.wav"
        if progress:
            progress("Извлечение лёгкой аудиодорожки 16кГц (WAV)…", 0.01)
        proc = run_hidden(
            [
                ffmpeg_bin, "-y", "-nostdin", "-v", "error",
                "-i", str(src),
                "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
                str(wav_path),
            ],
            capture_output=True,
            text=True,
            timeout=300.0,
        )
        if proc.returncode == 0 and wav_path.is_file() and wav_path.stat().st_size > 1024:
            return wav_path
    except Exception:
        pass
    if wav_path is not None:
        try:
            wav_path.unlink(missing_ok=True)
        except OSError:
            pass
    return None


def normalize_whisper_backend(raw: str | None) -> str:
    val = (raw or "auto").strip().lower()
    if val in ("whisper_cpp_vulkan", "vulkan", "whisper_cpp"):
        return "whisper_cpp_vulkan"
    if val in ("faster_whisper", "faster-whisper", "cpu", "cuda"):
        return "faster_whisper"
    return "auto"


def _resolve_whisper_backend(whisper_backend: str | None, device: str) -> str:
    """Выбирает движок речи: faster_whisper или whisper_cpp_vulkan."""
    from core import cuda_installer, vulkan_whisper_installer

    pref = normalize_whisper_backend(
        whisper_backend if whisper_backend is not None else os.environ.get("WHISPER_BACKEND")
    )
    if pref == "faster_whisper":
        return "faster_whisper"
    if pref == "whisper_cpp_vulkan":
        return "whisper_cpp_vulkan"
    # auto: NVIDIA остаётся на faster-whisper CUDA; на AMD/Intel Vulkan
    # включается ТОЛЬКО если бинарник уже установлен пользователем.
    if device == "cuda" or cuda_installer.has_nvidia_gpu():
        return "faster_whisper"
    if vulkan_whisper_installer.find_vulkan_binary() is not None:
        return "whisper_cpp_vulkan"
    return "faster_whisper"


def _parse_whisper_ts_sec(raw: str | None) -> float:
    s = (raw or "").strip().replace(",", ".")
    if not s:
        return 0.0
    parts = s.split(":")
    try:
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
        if len(parts) == 2:
            return int(parts[0]) * 60 + float(parts[1])
        return float(s)
    except (ValueError, TypeError):
        return 0.0


def _is_whisper_special_token(text: str) -> bool:
    s = (text or "").strip()
    if not s:
        return True
    if (s.startswith("[_") and s.endswith("]")) or (s.startswith("<|") and s.endswith("|>")):
        return True
    return False


def parse_whisper_cpp_json(payload: dict, *, offset: float = 0.0) -> tuple[list[Word], str, float]:
    """Парсит -ojf JSON от whisper-cli.exe в список Word (склеивая субтокены и кириллицу)."""
    words: list[Word] = []
    result = payload.get("result") or {}
    lang = str(result.get("language") or payload.get("language") or "").strip()
    segments = payload.get("transcription") or []

    for seg in segments:
        if not isinstance(seg, dict):
            continue
        seg_offsets = seg.get("offsets") or {}
        seg_ts = seg.get("timestamps") or {}
        seg_start = (
            float(seg_offsets["from"]) / 1000.0
            if "from" in seg_offsets
            else _parse_whisper_ts_sec(seg_ts.get("from"))
        )
        seg_end = (
            float(seg_offsets["to"]) / 1000.0
            if "to" in seg_offsets
            else _parse_whisper_ts_sec(seg_ts.get("to"))
        )
        seg_start = max(0.0, seg_start)
        seg_end = max(seg_start + 0.02, seg_end)

        tokens = seg.get("tokens") or []
        seg_words: list[Word] = []
        cur_text = ""
        cur_start: float | None = None
        cur_end = 0.0

        def _flush(
            target: list[Word],
            text_val: str,
            start_val: float | None,
            end_val: float,
        ) -> None:
            cleaned = text_val.strip()
            if cleaned and start_val is not None:
                s_val = max(0.0, offset + start_val)
                e_val = max(s_val + 0.02, offset + end_val)
                target.append(Word(s_val, e_val, cleaned))

        for tok in tokens:
            if not isinstance(tok, dict):
                continue
            raw_txt = str(tok.get("text") or "")
            if _is_whisper_special_token(raw_txt):
                continue
            tok_offsets = tok.get("offsets") or {}
            tok_ts = tok.get("timestamps") or {}
            t0 = (
                float(tok_offsets["from"]) / 1000.0
                if "from" in tok_offsets
                else _parse_whisper_ts_sec(tok_ts.get("from"))
            )
            t1 = (
                float(tok_offsets["to"]) / 1000.0
                if "to" in tok_offsets
                else _parse_whisper_ts_sec(tok_ts.get("to"))
            )
            t0 = max(seg_start, t0)
            t1 = max(t0 + 0.02, t1)

            starts_new = raw_txt[0].isspace() or cur_start is None
            piece = raw_txt.strip() if starts_new else raw_txt
            if starts_new:
                if not piece:
                    continue
                _flush(seg_words, cur_text, cur_start, cur_end)
                cur_text = piece
                cur_start = t0
                cur_end = t1
            else:
                cur_text += piece
                cur_end = max(cur_end, t1)

        _flush(seg_words, cur_text, cur_start, cur_end)

        if not seg_words:
            fallback_tokens = [p for p in str(seg.get("text") or "").split() if not _is_whisper_special_token(p)]
            if fallback_tokens:
                step = (seg_end - seg_start) / len(fallback_tokens)
                for idx, tok_text in enumerate(fallback_tokens):
                    s_val = offset + seg_start + idx * step
                    e_val = max(s_val + 0.02, offset + seg_start + (idx + 1) * step)
                    seg_words.append(Word(s_val, e_val, tok_text))

        words.extend(seg_words)

    return words, (lang or "auto"), 1.0 if lang else 0.0


def _wav_segment_cmd(
    ffmpeg_bin: str,
    src: Path,
    start: float,
    dur: float,
    dst_wav: Path,
    *,
    accurate: bool = False,
    ignore_err: bool = False,
) -> list[str]:
    cmd = [ffmpeg_bin, "-y", "-nostdin", "-v", "error"]
    if ignore_err:
        cmd += ["-err_detect", "ignore_err"]
    seek = ["-ss", f"{max(0.0, start):.3f}", "-t", f"{max(0.05, dur):.3f}"]
    if accurate:
        cmd += ["-i", str(src), *seek]
    else:
        cmd += [*seek, "-i", str(src)]
    cmd += ["-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(dst_wav)]
    return cmd


def _run_ffmpeg_to_file(
    cmd: list[str],
    timeout_s: float,
    cancel_event,
    register_process: Callable[[subprocess.Popen], None] | None,
    unregister_process: Callable[[subprocess.Popen], None] | None,
) -> tuple[int | None, str]:
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        env=runtime.clean_subprocess_env(),
        **runtime.subprocess_hidden_kwargs(),
    )
    if register_process is not None:
        try:
            register_process(proc)
        except Exception:
            pass
    err_buf: list[bytes] = []

    def _drain() -> None:
        if proc.stderr is None:
            return
        try:
            while True:
                block = proc.stderr.read(64 * 1024)
                if not block:
                    break
                if not isinstance(block, (bytes, bytearray)):
                    break
                err_buf.append(bytes(block))
        except Exception:
            pass

    reader = threading.Thread(target=_drain, daemon=True)
    reader.start()
    deadline = time.monotonic() + timeout_s
    try:
        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                runtime.kill_process_tree(proc)
                reader.join(timeout=2.0)
                raise CancelledError("Транскрибация отменена пользователем")
            if time.monotonic() >= deadline:
                runtime.kill_process_tree(proc)
                reader.join(timeout=2.0)
                return None, "ffmpeg не уложился в таймаут"
            time.sleep(0.1)
        reader.join(timeout=3.0)
        return proc.returncode, _decode_err_text(b"".join(err_buf))
    finally:
        if proc.poll() is None:
            runtime.kill_process_tree(proc)
        if unregister_process is not None:
            try:
                unregister_process(proc)
            except Exception:
                pass
        if proc.stderr is not None:
            try:
                proc.stderr.close()
            except OSError:
                pass


def _extract_wav_segment(
    ffmpeg_bin: str,
    src: Path,
    start: float,
    dur: float,
    dst_wav: Path,
    *,
    cancel_event=None,
    register_process: Callable[[subprocess.Popen], None] | None = None,
    unregister_process: Callable[[subprocess.Popen], None] | None = None,
) -> bool:
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError("Транскрибация отменена пользователем")
    dst_wav.parent.mkdir(parents=True, exist_ok=True)
    take_chunk_decode_error()
    timeout_s = max(180.0, dur)
    cmd = _wav_segment_cmd(ffmpeg_bin, src, start, dur, dst_wav)
    rc, err = _run_ffmpeg_to_file(
        cmd, timeout_s, cancel_event, register_process, unregister_process
    )
    ok = rc == 0 and dst_wav.is_file() and dst_wav.stat().st_size > 1024
    if ok:
        return True
    if rc == 0:
        # Успешный ffmpeg с пустым WAV = физический конец дорожки.
        _record_chunk_decode_error("ffmpeg вернул пустой WAV (EOF)")
        return False
    fallback = _wav_segment_cmd(
        ffmpeg_bin, src, start, dur, dst_wav, accurate=True, ignore_err=True
    )
    rc2, err2 = _run_ffmpeg_to_file(
        fallback, timeout_s, cancel_event, register_process, unregister_process
    )
    if rc2 == 0 and dst_wav.is_file() and dst_wav.stat().st_size > 1024:
        return True
    _record_chunk_decode_error(err2 or err or f"ffmpeg код {rc2}")
    return False


def _run_whisper_cli_chunk(
    exe: Path,
    ggml_path: Path,
    wav_path: Path,
    out_prefix: Path,
    *,
    language: str | None = None,
    offset: float = 0.0,
    chunk_dur: float = 0.0,
    total_dur: float = 0.0,
    started_at: float | None = None,
    model_label: str = "small",
    progress: Callable[[str, float], None] | None = None,
    cancel_event=None,
    register_process: Callable[[subprocess.Popen], None] | None = None,
    unregister_process: Callable[[subprocess.Popen], None] | None = None,
) -> tuple[list[Word], str, float]:
    exe_arg = runtime.win_short_path(str(exe)) if not runtime.is_ascii_path(exe) else str(exe)
    mdl_arg = runtime.win_short_path(str(ggml_path)) if not runtime.is_ascii_path(ggml_path) else str(ggml_path)
    wav_arg = runtime.win_short_path(str(wav_path)) if not runtime.is_ascii_path(wav_path) else str(wav_path)
    pref_arg = runtime.win_short_path(str(out_prefix.parent)) + os.sep + out_prefix.name if not runtime.is_ascii_path(out_prefix.parent) else str(out_prefix)

    cmd = [
        exe_arg,
        "-m", mdl_arg,
        "-f", wav_arg,
        "-ojf",
        "-of", pref_arg,
        "-pp",
        "-l", (language or "auto"),
    ]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(exe.parent),
        env=runtime.clean_subprocess_env(),
        **runtime.subprocess_hidden_kwargs(),
    )
    if register_process is not None:
        try:
            register_process(proc)
        except Exception:
            pass
    logs_tail: list[str] = []
    t0 = started_at if started_at is not None else time.monotonic()

    def _reader() -> None:
        if proc.stdout is None:
            return
        try:
            for line in proc.stdout:
                txt = line.rstrip()
                if txt:
                    logs_tail.append(txt)
                    if len(logs_tail) > 40:
                        del logs_tail[:-40]
                m = re.search(r"progress\s*=\s*(\d+)%", txt)
                if m and progress is not None:
                    local_pct = max(0.0, min(1.0, int(m.group(1)) / 100.0))
                    if total_dur > 0 and chunk_dur > 0:
                        done_sec = min(total_dur, offset + local_pct * chunk_dur)
                        frac = min(1.0, done_sec / total_dur)
                        elapsed = max(0.2, time.monotonic() - t0)
                        speed_x = done_sec / elapsed
                        eta = max(0.0, (total_dur - done_sec) / max(0.05, speed_x))
                        progress(
                            f"Речь Vulkan ({model_label}): {_fmt_mmss(done_sec)} / {_fmt_mmss(total_dur)} "
                            f"({frac:.0%}) · {speed_x:.1f}× realtime · ETA {_fmt_mmss(eta)}",
                            frac,
                        )
                    else:
                        progress(f"Речь Vulkan ({model_label}): {local_pct:.0%}", local_pct)
        except Exception:
            pass

    reader_th = threading.Thread(target=_reader, daemon=True)
    reader_th.start()
    timeout_s = max(600.0, chunk_dur * 4.0 if chunk_dur > 0 else 1800.0)
    deadline = time.monotonic() + timeout_s
    try:
        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                runtime.kill_process_tree(proc)
                reader_th.join(timeout=2.0)
                raise CancelledError("Транскрибация отменена пользователем")
            if time.monotonic() >= deadline:
                runtime.kill_process_tree(proc)
                reader_th.join(timeout=2.0)
                raise RuntimeError(f"whisper-cli.exe превысил таймаут ({timeout_s:.0f} с)")
            time.sleep(0.1)
        reader_th.join(timeout=5.0)
        rc = proc.returncode
        json_path = out_prefix.with_name(f"{out_prefix.name}.json")
        if rc != 0:
            tail = " | ".join(logs_tail[-5:])[-280:]
            raise RuntimeError(f"whisper-cli.exe завершился с кодом {rc}: {tail}")
        if not json_path.is_file():
            raise RuntimeError("whisper-cli.exe не создал JSON с результатами")
        raw_payload = json.loads(json_path.read_text(encoding="utf-8", errors="replace"))
        words, lang, prob = parse_whisper_cpp_json(raw_payload, offset=offset)
        return words, lang, prob
    finally:
        if proc.poll() is None:
            runtime.kill_process_tree(proc)
        if unregister_process is not None:
            try:
                unregister_process(proc)
            except Exception:
                pass
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except OSError:
                pass


def _transcribe_with_whisper_cpp_vulkan(
    src: Path,
    model_size: str,
    *,
    language: str | None = None,
    duration: float = 0.0,
    log: Callable[[str], None] | None = None,
    cancel_event=None,
    progress: Callable[[str, float], None] | None = None,
    register_process: Callable[[subprocess.Popen], None] | None = None,
    unregister_process: Callable[[subprocess.Popen], None] | None = None,
) -> tuple[list[Word], object]:
    from types import SimpleNamespace

    from core import models_manager, vulkan_whisper_installer

    log = log or (lambda _m: None)
    exe = vulkan_whisper_installer.find_vulkan_binary()
    if exe is None:
        raise RuntimeError("whisper-cli.exe (Vulkan) не установлен")

    eff_model = resolve_whisper_model(model_size, cuda_available=True)
    log(f"Модель речи: {eff_model} (Vulkan, whisper.cpp)")
    if progress:
        progress(f"Подготовка GGML-модели ({eff_model}) для Vulkan…", 0.01)

    def _on_dl_prog(pct: float, dl_mb: float, tot_mb: float, stage: str) -> None:
        if progress:
            progress(f"{stage} ({pct:.0f}%)", min(0.05, pct / 2000.0))

    ggml_path = models_manager.ensure_ggml_model(
        eff_model,
        on_progress=_on_dl_prog,
        cancel_event=cancel_event,
        log_fn=log,
    )

    media_dur = float(duration or 0.0)
    if media_dur <= 0:
        media_dur = _probe_media_duration(src)
    use_chunks = media_dur > WHISPER_CHUNK_THRESHOLD_SEC

    work_dir = Path(tempfile.mkdtemp(prefix=".vulkan_tr_", dir=str(Path(paths.TEMP_DIR))))
    ffmpeg_bin = _ffmpeg_bin()
    started_at = time.monotonic()
    try:
        log(f"Транскрибация речи (whisper.cpp · Vulkan GPU · {eff_model})…")
        if progress:
            progress(f"Запуск Vulkan GPU ({eff_model})…", 0.02)

        if not use_chunks:
            wav_file: Path
            if src.suffix.lower() == ".wav" and src.is_file():
                wav_file = src
            else:
                if not ffmpeg_bin:
                    raise RuntimeError("ffmpeg недоступен для подготовки WAV для Vulkan")
                wav_file = work_dir / "audio_full.wav"
                ok = _extract_wav_segment(
                    ffmpeg_bin, src, 0.0, max(1.0, media_dur or 36000.0), wav_file,
                    cancel_event=cancel_event,
                    register_process=register_process,
                    unregister_process=unregister_process,
                )
                if not ok:
                    raise RuntimeError("Не удалось извлечь 16 кГц WAV для Vulkan")
            words, lang, prob = _run_whisper_cli_chunk(
                exe,
                ggml_path,
                wav_file,
                work_dir / "out_full",
                language=language,
                offset=0.0,
                chunk_dur=media_dur,
                total_dur=media_dur,
                started_at=started_at,
                model_label=eff_model,
                progress=progress,
                cancel_event=cancel_event,
                register_process=register_process,
                unregister_process=unregister_process,
            )
            return words, SimpleNamespace(language=lang or (language or "ru"), language_probability=prob)

        if not ffmpeg_bin:
            raise RuntimeError("ffmpeg недоступен для нарезки чанков Vulkan")
        step = _chunk_step_sec()
        chunk_count = count_long_audio_chunks(media_dur)
        log(f"Vulkan чанкинг длинного аудио: {chunk_count} чанков по {WHISPER_CHUNK_SEC / 60:.0f} мин")
        all_words: list[Word] = []
        detected_lang = language or ""
        lang_prob = 0.0
        prev_end = 0.0
        chunk_start = 0.0
        index = 0
        while chunk_start < media_dur - 0.05:
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledError("Транскрибация отменена пользователем")
            remaining = media_dur - chunk_start
            if _is_tail_chunk_too_short(remaining):
                log(
                    f"Хвост {remaining:.2f} с короче перекрытия — "
                    "добираю его в предыдущий чанк"
                )
                break
            dur = min(WHISPER_CHUNK_SEC, remaining)
            chunk_wav = work_dir / f"chunk_{index:03d}.wav"
            out_pref = work_dir / f"out_{index:03d}"
            chunk_json = out_pref.with_name(f"{out_pref.name}.json")
            try:
                if not _extract_wav_segment(
                    ffmpeg_bin, src, chunk_start, dur, chunk_wav,
                    cancel_event=cancel_event,
                    register_process=register_process,
                    unregister_process=unregister_process,
                ):
                    if index > 0 and index + 1 >= chunk_count:
                        log(
                            f"Достигнут конец аудиодорожки на чанке "
                            f"{index + 1}/{chunk_count} — завершаю распознавание"
                        )
                        break
                    reason = take_chunk_decode_error()
                    raise RuntimeError(
                        f"Не удалось извлечь WAV чанка {index + 1}"
                        + (f": {reason}" if reason else "")
                    )
                chunk_words, c_lang, c_prob = _run_whisper_cli_chunk(
                    exe,
                    ggml_path,
                    chunk_wav,
                    out_pref,
                    language=detected_lang or language,
                    offset=chunk_start,
                    chunk_dur=dur,
                    total_dur=media_dur,
                    started_at=started_at,
                    model_label=eff_model,
                    progress=progress,
                    cancel_event=cancel_event,
                    register_process=register_process,
                    unregister_process=unregister_process,
                )
            finally:
                chunk_wav.unlink(missing_ok=True)
                chunk_json.unlink(missing_ok=True)

            if not detected_lang and c_lang and c_lang != "auto":
                detected_lang = c_lang
                lang_prob = c_prob
            if index > 0:
                chunk_words = _dedupe_chunk_boundary(all_words, chunk_words, prev_end)
            all_words.extend(chunk_words)
            prev_end = chunk_start + dur
            log(f"Vulkan чанк {index + 1}/{chunk_count} готов: до {_fmt_mmss(prev_end)}")
            index += 1
            chunk_start += step
        return all_words, SimpleNamespace(language=detected_lang or "ru", language_probability=lang_prob)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def transcribe_words(
    video_path,
    model_size: str = "small",
    language: str | None = None,
    log: Callable[[str], None] | None = None,
    cancel_event=None,
    duration: float = 0.0,
    progress: Callable[[str, float], None] | None = None,
    device: str = "cpu",
    compute_type: str = "int8",
    cpu_threads: int = 0,
    whisper_backend: str | None = None,
    register_process: Callable[[subprocess.Popen], None] | None = None,
    unregister_process: Callable[[subprocess.Popen], None] | None = None,
    *,
    keep_model: bool = False,
) -> list[Word]:
    global _CUDA_AUTO_INSTALL_TRIED
    from faster_whisper import WhisperModel

    log = log or (lambda _msg: None)
    model = None
    using_mock = model_size in _MODELS
    chosen_backend = "faster_whisper" if using_mock else _resolve_whisper_backend(whisper_backend, device)
    if chosen_backend == "whisper_cpp_vulkan":
        try:
            vk_words, vk_info = _transcribe_with_whisper_cpp_vulkan(
                Path(video_path),
                model_size,
                language=language,
                duration=duration,
                log=log,
                cancel_event=cancel_event,
                progress=progress,
                register_process=register_process,
                unregister_process=unregister_process,
            )
            vk_words = merge_broken_tokens(vk_words)
            log(f"Транскрибация готова (Vulkan): {len(vk_words)} слов, язык: {vk_info.language}")
            if progress:
                progress(f"Речь распознана (Vulkan): {len(vk_words)} слов ({vk_info.language})", 1.0)
            return vk_words
        except CancelledError:
            raise
        except Exception as exc:
            log(f"⚠️ Vulkan whisper.cpp недоступен ({exc}) — откатываюсь на faster-whisper (CPU int8)…")
            device = "cpu"
            compute_type = "int8"
    if not using_mock and device == "cuda":
        # Pre-flight: ctranslate2 падает на первом transcribe() с "Library
        # cublas64_12.dll is not found", но только после полного декодирования
        # аудио. Проверяем заранее и сразу уходим на CPU, не теряя минуты.
        missing_lib = _cuda_runtime_problem()
        if missing_lib and _auto_cuda_enabled() and not _CUDA_AUTO_INSTALL_TRIED:
            _CUDA_AUTO_INSTALL_TRIED = True
            if _nvidia_gpu_present():
                log(
                    "⚡ Видеокарта NVIDIA обнаружена, разово загружаю ускорение CUDA "
                    "(ускорит речь в 10–15 раз)…"
                )
                if progress:
                    progress("Загрузка CUDA для GPU…", 0.0)
                last_logged = [-100]

                def _on_cuda_progress(pct: float, stage: str) -> None:
                    if pct - last_logged[0] >= 20:
                        last_logged[0] = pct
                        log(f"CUDA: {stage} ({pct:.0f}%)")

                try:
                    from core import cuda_installer

                    result = cuda_installer.install_cuda_dlls(
                        on_progress=_on_cuda_progress, cancel_event=cancel_event
                    )
                except Exception as exc:  # отмена приходит отдельным типом
                    try:
                        from core import cuda_installer

                        if isinstance(exc, cuda_installer.CudaInstallCancelled):
                            raise CancelledError("Транскрибация отменена пользователем") from exc
                    except ImportError:
                        pass
                    result = {"ok": False, "error": str(exc)}
                if result.get("ok") and _cuda_runtime_problem() is None:
                    log("✅ Ускорение NVIDIA CUDA установлено — запускаю распознавание на GPU")
                    if progress:
                        progress("CUDA установлена — распознавание на GPU", 0.02)
                else:
                    reason = str(result.get("error") or "не удалось загрузить библиотеки")[:160]
                    log(
                        f"⚠️ Не удалось загрузить CUDA ({reason}) — продолжаю на CPU (int8). "
                        "Установить позже можно в Настройках."
                    )
                    device = "cpu"
                    compute_type = "int8"
            else:
                device = "cpu"
                compute_type = "int8"
        elif missing_lib:
            log(
                f"⚠️ CUDA-библиотека {missing_lib} не найдена — переключаюсь на CPU (int8). "
                "Установить можно в Настройках."
            )
            device = "cpu"
            compute_type = "int8"
    if not using_mock:
        model_size = resolve_whisper_model(model_size, cuda_available=(device == "cuda"))
        log(
            f"Модель речи: {model_size} "
            f"({'CUDA' if device == 'cuda' else 'CPU'}, {compute_type})"
        )
    cache_key = (model_size, device, compute_type, int(cpu_threads))
    active_device = device

    def _run_with_model(
        mdl,
        dev_label: str,
        input_media,
        *,
        offset: float = 0.0,
        total_sec: float | None = None,
        lang: str | None = None,
        announce: bool = True,
        started_at: float | None = None,
    ) -> tuple[list[Word], object]:
        if announce:
            log(f"Транскрибация речи (faster-whisper · {dev_label})…")
            if progress:
                progress(f"Анализ аудио и VAD ({model_size})…", 0.02)
        beam = 1 if dev_label == "cpu" else 2
        segments, info = mdl.transcribe(
            input_media,
            language=lang if lang is not None else language,
            word_timestamps=True,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 500},
            beam_size=beam,
        )
        if total_sec is not None:
            total_dur = max(0.0, float(total_sec))
        else:
            total_dur = max(0.0, float(duration or getattr(info, "duration", 0.0) or 0.0))
        out_words: list[Word] = []
        last_report = 0.0
        last_progress_t = 0.0
        t0 = started_at if started_at is not None else time.monotonic()
        for segment in segments:
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledError("Транскрибация отменена пользователем")
            for w in segment.words or []:
                text = w.word.strip()
                if text:
                    # offset != 0 для чанков: слова возвращаются в абсолютной шкале.
                    out_words.append(Word(offset + w.start, offset + w.end, text))
            now = time.monotonic()
            end_abs = offset + segment.end
            if progress and (now - last_progress_t >= 0.5):
                last_progress_t = now
                elapsed = max(0.2, now - t0)
                speed_x = end_abs / elapsed if elapsed > 0 else 0.0
                if total_dur > 0:
                    frac = min(1.0, end_abs / total_dur)
                    eta = max(0.0, (total_dur - end_abs) / max(0.05, speed_x))
                    progress(
                        f"Речь ({model_size}): {_fmt_mmss(end_abs)} / {_fmt_mmss(total_dur)} "
                        f"({frac:.0%}) · {speed_x:.1f}× realtime · ETA {_fmt_mmss(eta)}",
                        frac,
                    )
                else:
                    progress(f"Речь ({model_size}): {_fmt_mmss(end_abs)} · {speed_x:.1f}× realtime", 0.5)
            if end_abs - last_report >= 30:
                log(f"Распознано до {end_abs:.0f} сек…")
                last_report = end_abs
        return out_words, info

    def _run_chunked(mdl, dev_label: str, src: Path, media_dur: float) -> tuple[list[Word], object]:
        """Транскрибация длинного VOD кусками по 15 мин с перекрытием 2 с."""
        ffmpeg_bin = _ffmpeg_bin()
        if not ffmpeg_bin:
            raise RuntimeError("ffmpeg недоступен: невозможно нарезать длинное аудио на чанки")
        total = max(0.0, float(media_dur))
        step = _chunk_step_sec()
        chunk_count = count_long_audio_chunks(total)
        if progress:
            progress(
                f"Длинное аудио ({_fmt_mmss(total)}): {chunk_count} чанков по "
                f"{WHISPER_CHUNK_SEC / 60:.0f} мин…",
                0.02,
            )
        log(
            f"Транскрибация длинного аудио: {chunk_count} чанков по {WHISPER_CHUNK_SEC / 60:.0f} мин "
            f"(перекрытие {WHISPER_CHUNK_OVERLAP_SEC:.0f} с, пик RAM ~55 МБ вместо ~{total * 16000 * 4 / (1024 ** 3):.2f} ГБ)."
        )

        all_words: list[Word] = []
        first_info = None
        detected_lang = language
        prev_end = 0.0
        chunk_start = 0.0
        index = 0
        chunk_t0 = time.monotonic()
        while chunk_start < total - 0.05:
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledError("Транскрибация отменена пользователем")
            remaining = total - chunk_start
            if _is_tail_chunk_too_short(remaining):
                log(
                    f"Хвост {remaining:.2f} с короче перекрытия — "
                    "добираю его в предыдущий чанк"
                )
                break
            dur = min(WHISPER_CHUNK_SEC, remaining)
            if cancel_event is None:
                chunk_audio = _read_chunk_audio(ffmpeg_bin, src, chunk_start, dur)
            else:
                chunk_audio = _read_chunk_audio(
                    ffmpeg_bin, src, chunk_start, dur, cancel_event=cancel_event
                )
            if chunk_audio is None:
                if index > 0 and index + 1 >= chunk_count:
                    log(
                        f"Достигнут конец аудиодорожки на чанке "
                        f"{index + 1}/{chunk_count} — завершаю распознавание"
                    )
                    break
                reason = take_chunk_decode_error()
                raise RuntimeError(
                    f"Не удалось декодировать чанк {index + 1} ({chunk_start:.0f} с)"
                    + (f": {reason}" if reason else "")
                )
            try:
                chunk_words, info = _run_with_model(
                    mdl,
                    dev_label,
                    chunk_audio,
                    offset=chunk_start,
                    total_sec=total,
                    lang=detected_lang,
                    announce=(index == 0),
                    started_at=chunk_t0,
                )
            finally:
                del chunk_audio
                gc.collect()
            if first_info is None:
                first_info = info
                if detected_lang is None:
                    detected_lang = getattr(info, "language", None)
            if index > 0:
                chunk_words = _dedupe_chunk_boundary(all_words, chunk_words, prev_end)
            all_words.extend(chunk_words)
            prev_end = chunk_start + dur
            log(f"Чанк {index + 1}/{chunk_count} готов: до {_fmt_mmss(prev_end)}")
            index += 1
            chunk_start += step
        return all_words, first_info

    tmp_wav: Path | None = None
    use_chunks = False
    media_duration = 0.0
    try:
        if not using_mock:
            # Длительность нужна ДО извлечения WAV: для длинных VOD полный WAV
            # (4 ч ≈ 460 МБ) не создаём вовсе, аудио читается кусками через pipe.
            media_duration = float(duration or 0.0)
            if media_duration <= 0:
                media_duration = _probe_media_duration(Path(video_path))
            use_chunks = media_duration > WHISPER_CHUNK_THRESHOLD_SEC
            if not use_chunks:
                tmp_wav = _extract_whisper_wav(Path(video_path), progress)
        effective_input = str(tmp_wav) if tmp_wav is not None else str(video_path)
        if using_mock:
            model = _MODELS[model_size]
        else:
            log(f"Загрузка модели Whisper '{model_size}' ({device}/{compute_type})…")
            if progress:
                progress(f"Загрузка модели Whisper ({model_size})…", 0.0)
            try:
                model = _MODELS.get(cache_key)
                if model is None:
                    model = _load_whisper_model(
                        WhisperModel, model_size, device, compute_type, cpu_threads, log,
                        progress=progress, cancel_event=cancel_event,
                    )
                    _MODELS[cache_key] = model
            except WhisperDownloadError as exc:
                if model_size != "large-v3-turbo":
                    raise
                log(
                    f"⚠️ Не удалось скачать Whisper large-v3-turbo ({exc}) — "
                    "откатываюсь на 'small'…"
                )
                model_size = "small"
                cache_key = (model_size, device, compute_type, int(cpu_threads))
                model = _load_whisper_model(
                    WhisperModel, model_size, device, compute_type, cpu_threads, log,
                    progress=progress, cancel_event=cancel_event,
                )
                _MODELS[cache_key] = model
            except Exception as exc:
                if model_size in ("large-v3-turbo", "medium") and is_oom_error(exc):
                    log(
                        f"⚠️ Модель {model_size} не поместилась в VRAM ({exc}) — "
                        "откатываюсь на 'small'…"
                    )
                    model_size = "small"
                    cache_key = (model_size, device, compute_type, int(cpu_threads))
                    model = _load_whisper_model(
                        WhisperModel, model_size, device, compute_type, cpu_threads, log,
                        progress=progress, cancel_event=cancel_event,
                    )
                    _MODELS[cache_key] = model
                elif device != "cuda":
                    raise
                else:
                    log(f"CUDA для Whisper недоступен ({exc}), переключаюсь на CPU (int8)…")
                    model = _release_model(model, cache_key)
                    active_device = "cpu"
                    cache_key = (model_size, "cpu", "int8", int(cpu_threads))
                    model = _load_whisper_model(
                        WhisperModel, model_size, "cpu", "int8", cpu_threads, log,
                        progress=progress, cancel_event=cancel_event,
                    )
                    _MODELS[cache_key] = model

        try:
            if use_chunks:
                words, info = _run_chunked(model, active_device, Path(video_path), media_duration)
            else:
                words, info = _run_with_model(model, active_device, effective_input)
        except CancelledError:
            raise
        except Exception as exc:
            if active_device != "cuda" or using_mock:
                raise
            log(f"Сбой Whisper на CUDA ({exc}), повтор…")
            # Обязательно освобождаем GPU-модель до загрузки CPU-копии: иначе
            # VRAM/RAM заняты обеими моделями, а на длинном VOD это добивает OOM.
            model = _release_model(model, cache_key)
            if model_size in ("large-v3-turbo", "medium") and is_oom_error(exc):
                log(
                    f"⚠️ CUDA out of memory на {model_size} ({exc}) — "
                    "откатываюсь на 'small'…"
                )
                model_size = "small"
                active_device = "cuda"
                cache_key = (model_size, "cuda", compute_type, int(cpu_threads))
            else:
                active_device = "cpu"
                cache_key = (model_size, "cpu", "int8", int(cpu_threads))
            model = _load_whisper_model(
                WhisperModel, model_size, active_device, compute_type if active_device == "cuda" else "int8", cpu_threads, log,
                progress=progress, cancel_event=cancel_event,
            )
            _MODELS[cache_key] = model
            if use_chunks:
                words, info = _run_chunked(model, active_device, Path(video_path), media_duration)
            else:
                words, info = _run_with_model(model, active_device, effective_input)
    finally:
        if tmp_wav is not None:
            tmp_wav.unlink(missing_ok=True)
        # Освобождаем модель из VRAM/RAM до старта тяжёлого рендера FFmpeg.
        # A short-lived speech worker can reuse the weights across selected ranges.
        if not using_mock and not keep_model:
            _MODELS.pop(cache_key, None)
            if model is not None:
                del model
            gc.collect()

    words = merge_broken_tokens(words)
    log(f"Транскрибация готова: {len(words)} слов, язык: {info.language} ({info.language_probability:.0%})")
    if progress:
        progress(f"Речь распознана: {len(words)} слов ({info.language})", 1.0)
    return words


def merge_broken_tokens(words: list[Word]) -> list[Word]:
    """Склеивает разорванные токены Whisper: '26'+'-го', '4'+'.7', 'что'+'-то'.

    Обрывок с ведущим дефисом/точкой (или цифра после дефиса/точки у
    предыдущего слова) присоединяется к предыдущему слову вместе с таймингами,
    чтобы такие токены не разрывались на разные экраны субтитров.
    """
    out: list[Word] = []
    for w in words:
        text = w.text.strip()
        if not text:
            continue
        # Видимый суффикс не должен возвращать в ASS скрытое в редакторе слово.
        if out and out[-1].hidden == w.hidden and (
            text[0] in "-." or (out[-1].text[-1] in "-." and text[0].isdigit())
        ):
            prev = out[-1]
            out[-1] = Word(
                prev.start,
                w.end,
                prev.text + text,
                hidden=prev.hidden and w.hidden,
                censored=prev.censored or w.censored,
            )
        else:
            out.append(Word(w.start, w.end, text, hidden=w.hidden, censored=w.censored))
    return out


def _ass_time(seconds: float) -> str:
    centis = max(0, round(seconds * 100))
    h, rem = divmod(centis, 360000)
    m, rem = divmod(rem, 6000)
    s, cs = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def group_words(
    words: list[Word],
    max_words: int = 4,
    max_duration: float = 2.8,
    max_gap: float = 0.6,
) -> list[list[Word]]:
    """Короткие фразы для чтения на телефоне: до 4 слов, до ~3 сек, разрыв по паузе."""
    words = [w for w in merge_broken_tokens(words) if not w.hidden]
    phrases: list[list[Word]] = []
    current: list[Word] = []
    for word in words:
        if current and (
            len(current) >= max_words
            or word.start - current[-1].end > max_gap
            or word.end - current[0].start > max_duration
        ):
            phrases.append(current)
            current = []
        current.append(word)
    if current:
        phrases.append(current)
    return phrases


def phrases_to_events(phrases: list[list[Word]]) -> list[tuple[float, float, str]]:
    """Фразы в события (начало, конец, текст) для ASS и ИИ-обработки."""
    events: list[tuple[float, float, str]] = []
    for phrase in phrases:
        visible = [w for w in phrase if not w.hidden]
        if not visible:
            continue
        joined = " ".join("***" if w.censored else w.text for w in visible)
        events.append((visible[0].start, visible[-1].end, joined))
    return events


def write_ass_events(
    events: list,
    clip_start: float,
    clip_end: float,
    out_path,
    margin_v: int = 400,
    font_name: str = "Arial",
    font_size: int = 72,
    hook: dict | None = None,
    top_badge: str | None = None,
    subtitle_y_pct: float | None = None,
    text_color: str = "#FFFFFF",
    accent_color: str = "",
    outline_color: str = "#000000",
    outline_enabled: bool = True,
    highlight_enabled: bool = True,
) -> Path:
    """ASS-файл для одного клипа из готовых событий; тайминги сдвигаются к началу клипа.

    margin_v - отступ текста снизу (safe zone соцсетей); в сплите с вебкой
    снизу вызывающий поднимает текст над стыком зон. Если задан subtitle_y_pct
    (10..92), субтитры центрируются на этой высоте и margin_v игнорируется.
    """
    font = (font_name or "Arial").replace(",", " ").strip() or "Arial"
    size = max(24, min(160, int(font_size)))
    # Ручная позиция субтитров (10..92% от 1920): центр блока на заданной высоте.
    sub_tag = ""
    if subtitle_y_pct is not None:
        sub_y = int(round(1920 * max(10.0, min(92.0, float(subtitle_y_pct))) / 100.0))
        sub_tag = f"{{\\an5\\pos(540,{sub_y})}}"
    hook_style, hook_event = _hook_style_and_event(
        hook, max(0.2, clip_end - clip_start), font_name=font, top_badge=top_badge
    )
    extra_styles = (hook_style + "\n") if hook_style else ""
    primary = _hex_to_ass_bgr(text_color, fallback="FFFFFF")
    secondary = _hex_to_ass_bgr(accent_color or "#FFE600", fallback="FFE600")
    outline = _hex_to_ass_bgr(outline_color, fallback="000000")
    lines = [
        _ASS_HEADER.format(
            margin_v=margin_v,
            font=font,
            size=size,
            primary=primary,
            secondary=secondary,
            outline=outline,
            outline_width=4 if outline_enabled else 0,
            shadow_width=0,
            extra_styles=extra_styles,
        )
    ]
    if hook_event:
        lines.append(hook_event)
    for ev in events:
        if isinstance(ev, dict):
            if ev.get("hidden"):
                continue
            start = float(ev["start"])
            end = float(ev["end"])
            if "words" in ev and isinstance(ev["words"], list):
                vis = [w for w in ev["words"] if not w.get("hidden")]
                if not vis:
                    continue
                text = " ".join(
                    "***" if w.get("censored")
                    else _sanitize_ass_text(w.get("word") or w.get("text") or "").strip()
                    for w in vis
                )
            else:
                text = (
                    "***" if ev.get("censored")
                    else _sanitize_ass_text(ev.get("text") or ev.get("word") or "")
                )
        else:
            start, end, text = ev[0], ev[1], _sanitize_ass_text(ev[2])
        if not text.strip():
            continue
        if end > clip_start and start < clip_end:
            shifted_start = max(start, clip_start) - clip_start
            shifted_end = min(end, clip_end) - clip_start
            lines.append(
                f"Dialogue: 0,{_ass_time(shifted_start)},{_ass_time(shifted_end)},"
                f"Shorts,,0,0,0,,{sub_tag}{text}"
            )
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path


def write_ass(words: list[Word], clip_start: float, clip_end: float, out_path,
              margin_v: int = 400, font_name: str = "Arial", font_size: int = 72,
              hook: dict | None = None, subtitle_y_pct: float | None = None,
              text_color: str = "#FFFFFF", accent_color: str = "",
              outline_color: str = "#000000", outline_enabled: bool = True,
              highlight_enabled: bool = True) -> Path:
    """ASS-файл для одного клипа: тайминги слов сдвигаются относительно начала клипа."""
    return write_ass_events(phrases_to_events(group_words(words)), clip_start, clip_end,
                            out_path, margin_v=margin_v, font_name=font_name,
                            font_size=font_size, hook=hook, subtitle_y_pct=subtitle_y_pct,
                            text_color=text_color, accent_color=accent_color,
                            outline_color=outline_color,
                            outline_enabled=outline_enabled,
                            highlight_enabled=highlight_enabled)


def write_ass_hook(
    duration: float,
    out_path,
    hook: dict | None = None,
    font_name: str = "Montserrat ExtraBold",
    top_badge: str | None = None,
) -> Path:
    """ASS-файл только с верхней надписью (хуком / бейджем «Часть N»), если субтитры выключены."""
    return write_ass_events([], 0.0, duration, out_path, font_name=font_name, hook=hook, top_badge=top_badge)


# --- Караоке-субтитры --------------------------------------------------------

SUBTITLE_FONTS = [
    "Montserrat ExtraBold",
    "Arial",
    "Impact",
    "Segoe UI",
    "Verdana",
]

KARAOKE_ACCENTS = {
    "Жёлтый": "FFE24A",
    "Белый": "FFFFFF",
    "Голубой": "3DC8FF",
    "Зелёный": "6BFF8C",
    "Розовый": "FF5C8A",
    "Оранжевый": "FF8A3D",
}

# PrimaryColour - цвет подсветки текущего слова, SecondaryColour - ещё не
# произнесённого текста: libass закрашивает слово ровно в его момент (\k).
_KARAOKE_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Karaoke,{font},{size},{primary},{secondary},{outline},&H80000000,0,0,0,0,100,100,1,0,1,{outline_width},{shadow_width},2,70,70,{margin_v},1
{extra_styles}
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def build_karaoke_cues(
    words: list[Word],
    clip_start: float,
    clip_end: float,
    max_words: int = 6,
    max_chars: int = 32,
    max_gap: float = 0.55,
) -> list[dict]:
    """Реплики караоке: до 6 слов / 32 символов, разрыв по паузе и пунктуации.

    Реплика висит ещё 0.6 с после речи (минимум 1.8 с) и не дольше следующей.
    Тайминги слов сдвинуты относительно начала клипа.
    """
    words = [w for w in merge_broken_tokens(words) if not w.hidden]
    local = []
    for w in words:
        if w.end <= clip_start or w.start >= clip_end:
            continue
        s = max(0.0, w.start - clip_start)
        e = max(min(w.end, clip_end) - clip_start, s + 0.05)
        token = "***" if w.censored else w.text.strip()
        if token:
            local.append({
                "word": token,
                "start": s,
                "end": e,
                "censored": bool(w.censored),
            })
    local.sort(key=lambda x: x["start"])

    cues: list[list[dict]] = []
    cur: list[dict] = []
    for w in local:
        if cur:
            gap = w["start"] - cur[-1]["end"]
            length = len(" ".join(x["word"] for x in cur)) + len(w["word"]) + 1
            if gap > max_gap or length > max_chars or len(cur) >= max_words:
                cues.append(cur)
                cur = []
        cur.append(w)
        if re.search(r"[.!?…]$", w["word"]):
            cues.append(cur)
            cur = []
    if cur:
        cues.append(cur)

    merged: list[list[dict]] = []
    for cue in cues:
        if merged:
            prev = merged[-1]
            fits = (len(prev) + len(cue) <= max_words
                    and len(" ".join(x["word"] for x in prev + cue)) <= max_chars)
            if cue[0]["start"] - prev[0]["start"] < 0.35 and fits:
                prev.extend(cue)
                continue
        merged.append(list(cue))

    clip_len = max(0.1, clip_end - clip_start)
    out: list[dict] = []
    for i, cue in enumerate(merged):
        start = cue[0]["start"]
        spoken = max(x["end"] for x in cue)
        nxt = merged[i + 1][0]["start"] if i + 1 < len(merged) else clip_len
        end = max(min(nxt, max(spoken + 0.6, start + 1.8), clip_len), start + 0.1)
        out.append({"start": start, "end": end, "words": cue})
    return out


def write_ass_karaoke(
    cues: list[dict],
    out_path,
    accent: str = "Жёлтый",
    uppercase: bool = True,
    size: int = 96,
    margin_v: int = 400,
    font_name: str = "Montserrat ExtraBold",
    hook: dict | None = None,
    clip_duration: float = 0.0,
    top_badge: str | None = None,
    subtitle_y_pct: float | None = None,
    text_color: str = "#FFFFFF",
    accent_color: str = "",
    outline_color: str = "#000000",
    outline_enabled: bool = True,
    highlight_enabled: bool = True,
) -> Path:
    """ASS с караоке-подсветкой \\k по словам; по умолчанию Montserrat ExtraBold (assets/fonts).

    subtitle_y_pct (10..92) ставит центр блока на заданную высоту и перебивает
    MarginV; хук остаётся на Layer=2 и не конфликтует.
    """
    accent_hex = (accent_color or "").strip().lstrip("#")
    valid = len(accent_hex) in (3, 6) and all(c in "0123456789abcdefABCDEF" for c in accent_hex)
    if not valid:
        accent_hex = KARAOKE_ACCENTS.get(accent, KARAOKE_ACCENTS["Жёлтый"])
    primary = _hex_to_ass_bgr(accent_hex, fallback="FFE600")
    secondary = _hex_to_ass_bgr(text_color, fallback="FFFFFF")
    if not highlight_enabled:
        primary = secondary
    outline = _hex_to_ass_bgr(outline_color, fallback="000000")
    font = (font_name or "Montserrat ExtraBold").replace(",", " ").strip() or "Montserrat ExtraBold"
    inferred_dur = max([clip_duration] + [float(c.get("end", 0.0)) for c in cues])
    hook_style, hook_event = _hook_style_and_event(
        hook, max(0.2, inferred_dur), font_name=font, top_badge=top_badge
    )
    extra_styles = (hook_style + "\n") if hook_style else ""
    lines = [
        _KARAOKE_HEADER.format(
            size=size,
            primary=primary,
            secondary=secondary,
            outline=outline,
            outline_width=7 if outline_enabled else 0,
            shadow_width=0,
            margin_v=margin_v,
            font=font,
            extra_styles=extra_styles,
        )
    ]
    if hook_event:
        lines.append(hook_event)
    for cue in cues:
        visible_words = [w for w in cue.get("words", []) if not w.get("hidden")]
        if not visible_words:
            continue
        tokens = []
        for w in visible_words:
            raw_token = "***" if w.get("censored") else str(w.get("word") or "")
            token = _sanitize_ass_text(raw_token).strip()
            tokens.append(token.upper() if uppercase else token)
        karaoke: list[int] = []
        for wi, w in enumerate(visible_words):
            nxt = visible_words[wi + 1]["start"] if wi + 1 < len(visible_words) else cue["end"]
            karaoke.append(max(0, round(min(nxt, cue["end"]) * 100) - round(w["start"] * 100)))
        groups = [list(range(len(tokens)))]
        total = sum(len(t) + 1 for t in tokens) - 1
        if total > 24 and len(tokens) > 1:
            best, best_score = None, None
            for split in range(1, len(tokens)):
                left = " ".join(tokens[:split])
                right = " ".join(tokens[split:])
                score = (max(len(left), len(right)), abs(len(left) - len(right)))
                if best_score is None or score < best_score:
                    best, best_score = split, score
            groups = [list(range(best)), list(range(best, len(tokens)))]
        if highlight_enabled:
            rendered = [" ".join(f"{{\\k{karaoke[ti]}}}{tokens[ti]}" for ti in g) for g in groups]
        else:
            rendered = [" ".join(tokens[ti] for ti in g) for g in groups]
        body = "\\N".join(rendered)
        widest = max(len(" ".join(tokens[i] for i in g)) for g in groups)
        size_tag = f"\\fs{max(40, round(size * 24 / widest))}" if widest > 24 else ""
        # \pos перебивает MarginV: 1920-margin_v = safe zone над интерфейсом соцсетей.
        # При ручной позиции центрируем блок на заданной высоте (subtitle_y_pct).
        if subtitle_y_pct is not None:
            sub_y = int(round(1920 * max(10.0, min(92.0, float(subtitle_y_pct))) / 100.0))
            anchor = f"\\an5\\pos(540,{sub_y})"
        else:
            anchor = f"\\an2\\pos(540,{1920 - margin_v})"
        tags = (f"{anchor}\\fad(90,130){size_tag}"
                f"\\fscx104\\fscy104\\t(0,170,\\fscx100\\fscy100)")
        lines.append(
            f"Dialogue: 0,{_ass_time(cue['start'])},{_ass_time(cue['end'])},"
            f"Karaoke,,0,0,0,,{{{tags}}}{body}"
        )
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path
