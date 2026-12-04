"""Транскрибация речи через faster-whisper и генерация ASS-субтитров для шортсов.

Модель работает на CPU (ctranslate2 на Windows не поддерживает CUDA).
Субтитры оформляются крупными фразами по 3-4 слова в нижней трети кадра.
"""
from __future__ import annotations

import gc
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from core import paths
from core.processor import CancelledError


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

_ASS_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Shorts,{font},{size},&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,4,0,2,60,60,{margin_v},1
{extra_styles}
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def _hex_to_ass_bgr(hex_color: str, fallback: str = "FFFFFF") -> str:
    clean = (hex_color or "").strip().lstrip("#")
    if len(clean) != 6 or any(c not in "0123456789abcdefABCDEF" for c in clean):
        clean = fallback
    clean = clean.upper()
    return "&H00" + clean[4:6] + clean[2:4] + clean[0:2]


def _hook_style_and_event(hook: dict | None, duration: float, font_name: str = "Montserrat ExtraBold") -> tuple[str, str]:
    if not hook or not hook.get("enabled") or not str(hook.get("text") or "").strip():
        return "", ""
    text = str(hook["text"]).strip().replace("{", "(").replace("}", ")").replace("\n", "\\N")
    size = max(24, min(140, int(hook.get("size", 64))))
    y = max(40, min(1860, int(hook.get("y", 220))))
    primary = _hex_to_ass_bgr(str(hook.get("color") or "#FFFFFF"))
    font = (font_name or "Montserrat ExtraBold").replace(",", " ").strip() or "Montserrat ExtraBold"
    style = (
        f"Style: Hook,{font},{size},{primary},&H00FFFFFF,&H00000000,&H80000000,"
        "-1,0,0,0,100,100,0,0,1,5,2,8,60,60,60,1"
    )
    end_ts = _ass_time(max(0.2, duration))
    event = f"Dialogue: 1,0:00:00.00,{end_ts},Hook,,0,0,0,,{{\\an5\\pos(540,{y})}}{text}"
    return style, event


def _fmt_mmss(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _load_whisper_model(
    WhisperModel,
    model_size: str,
    device: str,
    compute_type: str,
    cpu_threads: int,
    log: Callable[[str], None],
):
    kwargs: dict = {
        "device": device,
        "compute_type": compute_type,
        "download_root": str(paths.MODELS_CACHE_DIR),
    }
    if cpu_threads > 0 and device == "cpu":
        kwargs["cpu_threads"] = int(cpu_threads)
    try:
        return WhisperModel(model_size, **kwargs)
    except Exception as exc:
        if device == "cuda":
            raise
        # Сеть/VPN может оборвать проверку ревизии на HuggingFace;
        # если модель уже в кэше, работаем полностью офлайн.
        log(f"Онлайн-проверка модели не удалась ({exc}), пробую локальный кэш…")
        return WhisperModel(model_size, local_files_only=True, **kwargs)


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
) -> list[Word]:
    from faster_whisper import WhisperModel

    log = log or (lambda _msg: None)
    model = None
    using_mock = model_size in _MODELS
    cache_key = (model_size, device, compute_type, int(cpu_threads))
    active_device = device

    def _run_with_model(mdl, dev_label: str) -> tuple[list[Word], object]:
        log(f"Транскрибация речи (faster-whisper · {dev_label})…")
        if progress:
            progress(f"Анализ аудио и VAD ({model_size})…", 0.02)
        segments, info = mdl.transcribe(
            str(video_path),
            language=language,
            word_timestamps=True,
            vad_filter=True,
        )
        total_dur = max(0.0, float(duration or getattr(info, "duration", 0.0) or 0.0))
        out_words: list[Word] = []
        last_report = 0.0
        last_progress_t = 0.0
        t0 = time.monotonic()
        for segment in segments:
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledError("Транскрибация отменена пользователем")
            for w in segment.words or []:
                text = w.word.strip()
                if text:
                    out_words.append(Word(w.start, w.end, text))
            now = time.monotonic()
            if progress and (now - last_progress_t >= 0.5):
                last_progress_t = now
                elapsed = max(0.2, now - t0)
                speed_x = segment.end / elapsed
                if total_dur > 0:
                    frac = min(1.0, segment.end / total_dur)
                    eta = max(0.0, (total_dur - segment.end) / max(0.05, speed_x))
                    progress(
                        f"Речь ({model_size}): {_fmt_mmss(segment.end)} / {_fmt_mmss(total_dur)} "
                        f"({frac:.0%}) · {speed_x:.1f}× · ~{_fmt_mmss(eta)}",
                        frac,
                    )
                else:
                    progress(f"Речь ({model_size}): {_fmt_mmss(segment.end)} · {speed_x:.1f}×", 0.5)
            if segment.end - last_report >= 30:
                log(f"Распознано до {segment.end:.0f} сек…")
                last_report = segment.end
        return out_words, info

    try:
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
                        WhisperModel, model_size, device, compute_type, cpu_threads, log
                    )
                    _MODELS[cache_key] = model
            except Exception as exc:
                if device != "cuda":
                    raise
                log(f"CUDA для Whisper недоступен ({exc}), переключаюсь на CPU (int8)…")
                active_device = "cpu"
                cache_key = (model_size, "cpu", "int8", int(cpu_threads))
                model = _load_whisper_model(
                    WhisperModel, model_size, "cpu", "int8", cpu_threads, log
                )
                _MODELS[cache_key] = model

        try:
            words, info = _run_with_model(model, active_device)
        except CancelledError:
            raise
        except Exception as exc:
            if active_device != "cuda" or using_mock:
                raise
            log(f"Сбой Whisper на CUDA ({exc}), повтор на CPU (int8)…")
            _MODELS.pop(cache_key, None)
            del model
            gc.collect()
            active_device = "cpu"
            cache_key = (model_size, "cpu", "int8", int(cpu_threads))
            model = _load_whisper_model(
                WhisperModel, model_size, "cpu", "int8", cpu_threads, log
            )
            _MODELS[cache_key] = model
            words, info = _run_with_model(model, "cpu")
    finally:
        # Освобождаем модель из VRAM/RAM до старта тяжёлого рендера FFmpeg.
        if not using_mock:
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
        if out and (text[0] in "-." or (out[-1].text[-1] in "-." and text[0].isdigit())):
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
    centis = max(0, int(round(seconds * 100)))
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
) -> Path:
    """ASS-файл для одного клипа из готовых событий; тайминги сдвигаются к началу клипа.

    margin_v - отступ текста снизу (safe zone соцсетей); в сплите с вебкой
    снизу вызывающий поднимает текст над стыком зон.
    """
    font = (font_name or "Arial").replace(",", " ").strip() or "Arial"
    size = max(24, min(160, int(font_size)))
    hook_style, hook_event = _hook_style_and_event(hook, max(0.2, clip_end - clip_start), font_name=font)
    extra_styles = (hook_style + "\n") if hook_style else ""
    lines = [_ASS_HEADER.format(margin_v=margin_v, font=font, size=size, extra_styles=extra_styles)]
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
                text = " ".join("***" if w.get("censored") else str(w.get("word") or w.get("text") or "") for w in vis)
            else:
                text = "***" if ev.get("censored") else str(ev.get("text") or ev.get("word") or "")
        else:
            start, end, text = ev[0], ev[1], str(ev[2])
        if not text.strip():
            continue
        if end > clip_start and start < clip_end:
            shifted_start = max(start, clip_start) - clip_start
            shifted_end = min(end, clip_end) - clip_start
            text = text.replace("{", "(").replace("}", ")")
            lines.append(
                f"Dialogue: 0,{_ass_time(shifted_start)},{_ass_time(shifted_end)},"
                f"Shorts,,0,0,0,,{text}"
            )
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path


def write_ass(words: list[Word], clip_start: float, clip_end: float, out_path,
              margin_v: int = 400, font_name: str = "Arial", font_size: int = 72,
              hook: dict | None = None) -> Path:
    """ASS-файл для одного клипа: тайминги слов сдвигаются относительно начала клипа."""
    return write_ass_events(phrases_to_events(group_words(words)), clip_start, clip_end,
                            out_path, margin_v=margin_v, font_name=font_name,
                            font_size=font_size, hook=hook)


def write_ass_hook(
    duration: float,
    out_path,
    hook: dict,
    font_name: str = "Montserrat ExtraBold",
) -> Path:
    """ASS-файл только с верхней надписью (хуком), если субтитры выключены."""
    return write_ass_events([], 0.0, duration, out_path, font_name=font_name, hook=hook)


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
Style: Karaoke,{font},{size},{primary},&H00FFFFFF,&H00000000,&H80000000,0,0,0,0,100,100,1,0,1,7,3,2,70,70,{margin_v},1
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
) -> Path:
    """ASS с караоке-подсветкой \\k по словам; по умолчанию Montserrat ExtraBold (assets/fonts)."""
    hexcol = KARAOKE_ACCENTS.get(accent, KARAOKE_ACCENTS["Жёлтый"])
    primary = "&H00" + hexcol[4:6] + hexcol[2:4] + hexcol[0:2]
    font = (font_name or "Montserrat ExtraBold").replace(",", " ").strip() or "Montserrat ExtraBold"
    inferred_dur = max([clip_duration] + [float(c.get("end", 0.0)) for c in cues])
    hook_style, hook_event = _hook_style_and_event(hook, max(0.2, inferred_dur), font_name=font)
    extra_styles = (hook_style + "\n") if hook_style else ""
    lines = [_KARAOKE_HEADER.format(size=size, primary=primary, margin_v=margin_v, font=font, extra_styles=extra_styles)]
    if hook_event:
        lines.append(hook_event)
    for cue in cues:
        visible_words = [w for w in cue.get("words", []) if not w.get("hidden")]
        if not visible_words:
            continue
        tokens = [
            ("***" if w.get("censored") else (w["word"].upper() if uppercase else w["word"]))
            .replace("{", "(").replace("}", ")")
            for w in visible_words
        ]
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
        rendered = [" ".join(f"{{\\k{karaoke[ti]}}}{tokens[ti]}" for ti in g) for g in groups]
        body = "\\N".join(rendered)
        widest = max(len(" ".join(tokens[i] for i in g)) for g in groups)
        size_tag = f"\\fs{max(40, int(round(size * 24 / widest)))}" if widest > 24 else ""
        # \pos перебивает MarginV: 1920-margin_v = safe zone над интерфейсом соцсетей.
        tags = (f"\\an2\\pos(540,{1920 - margin_v})\\fad(90,130){size_tag}"
                f"\\fscx104\\fscy104\\t(0,170,\\fscx100\\fscy100)")
        lines.append(
            f"Dialogue: 0,{_ass_time(cue['start'])},{_ass_time(cue['end'])},"
            f"Karaoke,,0,0,0,,{{{tags}}}{body}"
        )
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path
