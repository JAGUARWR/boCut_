"""Интеграция с Qwen API (OpenAI-совместимые эндпоинты DashScope / Token Plan).

Функции:
- find_highlights: выбор самых интересных моментов из расшифровки речи;
- select_highlights: гибридный режим - ИИ ранжирует кандидатов локального скоринга;
- improve_texts: исправление пунктуации и ошибок распознавания в субтитрах.

Приоритет ключа: DASHSCOPE_API_KEY из окружения/.env -> config.local.json ->
BAILIAN_TOKEN_PLAN_API_KEY. Ключ никогда не попадает в код и логи.
Важно: ключ Token Plan (sk-sp-) не работает на хостах DashScope (401),
поэтому при DASHSCOPE_API_KEY base_url переключается на Model Studio.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Callable

from core.processor import CancelledError
from core.splitter import Segment, format_ts
from utils.system_check import PROJECT_ROOT

CONFIG_PATH = PROJECT_ROOT / "config.local.json"
DEFAULT_BASE_URL = "https://token-plan.maas.qwencloudapi.com/compatible-mode/v1"
DEFAULT_DASHSCOPE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DEFAULT_MODEL = "qwen3.8-flash"
MODEL_CHOICES = ["qwen3.8-flash", "qwen3.7-plus", "qwen3.8-max", "qwen3.8-omni-flash"]
DEFAULT_VL_MODEL = "qwen3-vl-flash"
VL_MODEL_CHOICES = ["qwen3-vl-flash", "qwen3-vl-plus"]
MIN_HIGHLIGHT_SECONDS = 5.0
IMPROVE_BATCH_SIZE = 60


def _clean_key(value: str | None) -> str:
    """Пустые и замаскированные (sk-sp-***…) значения ключом не считаются."""
    key = (value or "").strip()
    if not key or "*" in key or "…" in key:
        return ""
    return key


def load_config() -> dict:
    cfg: dict = {}
    if CONFIG_PATH.exists():
        try:
            cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            cfg = {}
    dash_key = _clean_key(os.environ.get("DASHSCOPE_API_KEY"))
    if dash_key:
        cfg["api_key"] = dash_key
        # Ключ Token Plan (sk-sp-) живёт только на token-plan-хостах, обычный
        # DashScope-ключ - на Model Studio. Явно заданный в config/UI base_url
        # не перетираем.
        if dash_key.startswith("sk-sp-"):
            default_host = DEFAULT_BASE_URL
        else:
            default_host = os.environ.get("DASHSCOPE_BASE_URL") or DEFAULT_DASHSCOPE_URL
        if not cfg.get("base_url") or cfg["base_url"] in (DEFAULT_BASE_URL, DEFAULT_DASHSCOPE_URL):
            cfg["base_url"] = default_host
    elif not cfg.get("api_key"):
        env_key = _clean_key(os.environ.get("BAILIAN_TOKEN_PLAN_API_KEY"))
        if env_key:
            cfg["api_key"] = env_key
    cfg.setdefault("base_url", DEFAULT_BASE_URL)
    cfg.setdefault("model", os.environ.get("DASHSCOPE_MODEL") or DEFAULT_MODEL)
    cfg.setdefault("vl_model", os.environ.get("DASHSCOPE_VL_MODEL") or DEFAULT_VL_MODEL)
    return cfg


def save_config(cfg: dict) -> None:
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def has_key(cfg: dict) -> bool:
    return bool(cfg.get("api_key"))


def _parse_json(raw: str) -> dict:
    """JSON из ответа модели, в том числе обёрнутый в ```json-ограждение."""
    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
    return json.loads(text.strip())


def _chat(cfg: dict, system: str, user: str) -> str:
    from openai import OpenAI

    client = OpenAI(
        api_key=cfg["api_key"],
        base_url=cfg["base_url"],
        timeout=180.0,
        max_retries=2,
    )
    omni = "omni" in cfg["model"]
    kwargs: dict = {
        "model": cfg["model"],
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    # Omni-модели DashScope отдают только streaming и не принимают
    # response_format: JSON просим промптом и разбираем терпимо к ограждениям.
    if not omni:
        kwargs["response_format"] = {"type": "json_object"}
    # Эндпоинты Token Plan/DashScope принимают enable_thinking; прочие
    # OpenAI-совместимые провайдеры отклоняют это поле - гейтим по хостам.
    if not omni and any(h in cfg["base_url"] for h in
                        ("qwencloudapi", "maas.aliyuncs", "dashscope.aliyuncs")):
        kwargs["extra_body"] = {"enable_thinking": False}
    if omni:
        kwargs["stream"] = True
        chunks: list[str] = []
        for chunk in client.chat.completions.create(**kwargs):
            if chunk.choices and chunk.choices[0].delta.content:
                chunks.append(chunk.choices[0].delta.content)
        return "".join(chunks)
    response = client.chat.completions.create(**kwargs)
    return response.choices[0].message.content


def parse_highlights(data: dict, duration: float, count: int) -> list[Segment]:
    segments: list[Segment] = []
    for item in data.get("highlights", []):
        try:
            start = float(item["start"])
            end = float(item["end"])
        except (KeyError, TypeError, ValueError):
            continue
        start = max(0.0, start)
        end = min(end, duration)
        if end - start >= MIN_HIGHLIGHT_SECONDS:
            segments.append(Segment(start, end))
    segments.sort(key=lambda s: s.start)
    if not segments:
        raise ValueError("ИИ не вернул корректные таймкоды хайлайтов")
    return segments[:count]


def find_highlights(
    events: list[tuple[float, float, str]],
    count: int,
    duration: float,
    cfg: dict,
    log: Callable[[str], None] | None = None,
    cancel_event=None,
) -> list[Segment]:
    log = log or (lambda _msg: None)
    system = (
        "Ты опытный монтажёр вирусных вертикальных шортсов (Shorts/Reels). "
        "Ты выбираешь моменты, которые удерживают внимание: сильные заявления, "
        "эмоции, конфликты, полезные советы, кульминации историй. "
        "Жёсткие правила: каждый клип посвящён ОДНОЙ законченной теме, "
        "не склеивай конец одной темы и начало следующей. Начало и конец клипа "
        "строго на границах целых предложений: не обрывай мысль посередине ради "
        "лимита длительности, лучше клип длиннее, но с законченной мыслью. "
        "Полностью исключай любые рекламные интеграции и спонсорские сегменты, "
        "даже если в отрезке нет слов 'промокод' или 'ссылка': нативные вставки "
        "(переходы 'а ещё', упоминания чужих игр, сервисов, обновлений, "
        "персонажей, подарков) - тоже реклама."
    )

    def _run_chunk(chunk_events: list[tuple[float, float, str]], target_n: int) -> list[Segment]:
        transcript = "\n".join(
            f"[{format_ts(start)} - {format_ts(end)}] {text}" for start, end, text in chunk_events
        )
        user = (
            f"Ниже расшифровка видео длительностью {format_ts(duration)} с таймкодами.\n"
            f"Выбери до {target_n} самых интересных моментов для шортсов. "
            "Каждый момент 20-60 секунд (мягкий ориентир: законченная мысль важнее "
            "лимита), начало и конец на границах целых предложений "
            "(не обрывай мысль посередине). Моменты не должны пересекаться.\n\n"
            f"{transcript}\n\n"
            'Верни строго JSON: {"highlights": [{"start": секунды, "end": секунды, '
            '"title": "короткое название"}]}'
        )
        raw = _chat(cfg, system, user)
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError("Отменено пользователем")
        data = _parse_json(raw)
        segs = parse_highlights(data, duration, target_n)
        titles: dict[tuple[float, float], str] = {}
        for item in data.get("highlights", []):
            try:
                key = (max(0.0, float(item["start"])), min(float(item["end"]), duration))
                titles[key] = str(item.get("title", ""))
            except (KeyError, TypeError, ValueError):
                continue
        for seg in segs:
            title = titles.get((seg.start, seg.end), "")
            log(f"Хайлайт {format_ts(seg.start)} - {format_ts(seg.end)}: {title}")
        return segs

    total_chars = sum(len(t) + 24 for _, _, t in events)
    if total_chars <= 35000 and count <= 25:
        log("ИИ ищет хайлайты в расшифровке…")
        return _run_chunk(events, count)

    # Для длинных стримов (1-3+ ч) и 25-100+ клипов режем расшифровку на части
    chunks: list[list[tuple[float, float, str]]] = []
    cur: list[tuple[float, float, str]] = []
    cur_len = 0
    for ev in events:
        ev_len = len(ev[2]) + 24
        if cur and cur_len + ev_len > 25000:
            chunks.append(cur)
            cur = []
            cur_len = 0
        cur.append(ev)
        cur_len += ev_len
    if cur:
        chunks.append(cur)

    log(f"ИИ ищет до {count} хайлайтов по {len(chunks)} частям расшифровки…")
    collected: list[Segment] = []
    seen_bounds: set[tuple[int, int]] = set()
    for ch in chunks:
        quota = max(2, math.ceil(count * len(ch) / max(1, len(events))))
        for seg in _run_chunk(ch, quota):
            key = (int(round(seg.start)), int(round(seg.end)))
            if key not in seen_bounds:
                seen_bounds.add(key)
                collected.append(seg)
    return collected[:count]


def validate_phrases(arr, batch: list[str]) -> bool:
    return (
        isinstance(arr, list)
        and len(arr) == len(batch)
        and all(isinstance(x, str) and x.strip() for x in arr)
    )


def improve_texts(
    texts: list[str],
    cfg: dict,
    log: Callable[[str], None] | None = None,
    cancel_event=None,
) -> list[str]:
    """Исправляет пунктуацию/ошибки распознавания, сохраняя число и порядок фраз.

    Тайминги не меняются: ИИ правит только текст, поэтому рассинхрона не будет.
    При некорректном ответе ИИ батч остаётся с оригинальным текстом.
    """
    log = log or (lambda _msg: None)
    result: list[str] = []
    for offset in range(0, len(texts), IMPROVE_BATCH_SIZE):
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError("Отменено пользователем")
        batch = texts[offset:offset + IMPROVE_BATCH_SIZE]
        system = (
            "Ты редактор субтитров. Исправляй пунктуацию, заглавные буквы и "
            "очевидные ошибки распознавания речи. Не меняй смысл, не добавляй "
            "и не удаляй фразы, сохраняй разговорный стиль."
        )
        numbered = "\n".join(f"{i + 1}. {t}" for i, t in enumerate(batch))
        user = (
            f"Исправь эти {len(batch)} фраз субтитров. Верни строго JSON "
            f'{{"phrases": [строки]}} ровно из {len(batch)} элементов '
            "в том же порядке:\n\n" + numbered
        )
        try:
            arr = _parse_json(_chat(cfg, system, user)).get("phrases")
        except Exception as exc:
            log(f"ИИ-улучшение не удалось ({exc}), оставлен оригинал")
            arr = None
        if validate_phrases(arr, batch):
            result.extend(arr)
        else:
            log("ИИ вернул несовпадающий список фраз, оставлен оригинал")
            result.extend(batch)
    return result


def correct_texts(
    texts: list[str],
    cfg: dict,
    log: Callable[[str], None] | None = None,
    cancel_event=None,
    glossary: str = "",
) -> list[str]:
    """Авто-коррекция ошибок распознавания Whisper перед генерацией ASS.

    В отличие от improve_texts (стиль/пунктуация), здесь цель - починить
    неверно услышанные слова: имена, бренды, термины, омонимы. Глоссарий
    задаёт правильные написания. Число и порядок фраз сохраняются, тайминги
    не меняются; при некорректном ответе батч остаётся с оригиналом.
    """
    log = log or (lambda _msg: None)
    result: list[str] = []
    glossary_line = (
        f"Глоссарий правильных написаний (используй их): {glossary.strip()}\n"
        if glossary.strip() else ""
    )
    for offset in range(0, len(texts), IMPROVE_BATCH_SIZE):
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError("Отменено пользователем")
        batch = texts[offset:offset + IMPROVE_BATCH_SIZE]
        system = (
            "Ты корректор субтитров после распознавания речи (Whisper). "
            "Исправляй неверно распознанные слова: имена, бренды, термины, "
            "омонимы и окончания. Сохраняй разговорный стиль и смысл. "
            "Не меняй число и порядок фраз, не добавляй и не удаляй фразы."
        )
        numbered = "\n".join(f"{i + 1}. {t}" for i, t in enumerate(batch))
        user = (
            glossary_line
            + f"Исправь ошибки распознавания в этих {len(batch)} фразах субтитров. "
            f'Верни строго JSON {{"phrases": [строки]}} ровно из {len(batch)} '
            "элементов в том же порядке:\n\n" + numbered
        )
        try:
            arr = _parse_json(_chat(cfg, system, user)).get("phrases")
        except Exception as exc:
            log(f"ИИ-коррекция не удалась ({exc}), оставлен оригинал")
            arr = None
        if validate_phrases(arr, batch):
            result.extend(arr)
        else:
            log("ИИ вернул несовпадающий список фраз, оставлен оригинал")
            result.extend(batch)
    return result


def select_highlights(
    candidates: list,
    count: int,
    cfg: dict,
    log: Callable[[str], None] | None = None,
    cancel_event=None,
) -> list:
    """Гибридный режим: ИИ выбирает лучшие из кандидатов локального скоринга.

    candidates - объекты с полями start/end/score/title/text (local_analyze.Candidate).
    В облако уходят только таймкоды и текст, не видео. При сбое API или
    некорректном ответе возвращается локальный топ (fallback без потери работы).
    """
    log = log or (lambda _msg: None)
    pool = candidates[:max(count * 2, count + 3)]
    if not pool:
        return []
    system = (
        "Ты опытный монтажёр вирусных вертикальных шортсов (Shorts/Reels). "
        "Тебе даны кандидаты, найденные локальным алгоритмом по речи и громкости. "
        "Выбери те, что лучше удержат внимание: сильная завязка, эмоция, конфликт, "
        "польза, завершённая мысль. Не выбирай рекламу и обрывки мыслей. "
        "Жёсткие правила: каждый клип посвящён ОДНОЙ законченной теме, "
        "не склеивай конец одной темы и начало следующей; клип не обрывается "
        "посередине предложения ради длительности. Полностью исключай любые "
        "рекламные интеграции и спонсорские сегменты, даже если в отрезке нет "
        "слов 'промокод' или 'ссылка': нативные вставки (переходы 'а ещё', "
        "упоминания чужих игр, сервисов, обновлений, персонажей, подарков) - "
        "тоже реклама."
    )

    def _rank_batch(batch: list, target_n: int) -> list:
        lines = "\n".join(
            f"{i + 1}. [{format_ts(c.start)} - {format_ts(c.end)}] "
            f"score={c.score:.2f} {c.text[:280]}"
            for i, c in enumerate(batch)
        )
        user = (
            f"Кандидаты ({len(batch)}):\n{lines}\n\n"
            f"Выбери до {target_n} лучших. Верни строго JSON: "
            '{"selected": [{"index": номер кандидата, "title": "короткое название"}]}'
        )
        try:
            raw = _chat(cfg, system, user)
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledError("Отменено пользователем")
            items = _parse_json(raw).get("selected")
            if not isinstance(items, list):
                raise ValueError("нет списка selected")
            batch_picked: list = []
            seen: set[int] = set()
            for item in items:
                idx = int(item["index"]) - 1
                if not 0 <= idx < len(batch) or idx in seen:
                    continue
                seen.add(idx)
                cand = batch[idx]
                title = str(item.get("title") or "").strip()
                if title:
                    cand.title = title
                batch_picked.append(cand)
                if len(batch_picked) >= target_n:
                    break
            if not batch_picked:
                raise ValueError("пустой выбор")
            return batch_picked
        except CancelledError:
            raise
        except Exception as exc:
            log(f"ИИ-ранжирование батча не удалось ({exc}), взят локальный топ")
            return batch[:target_n]

    log("ИИ ранжирует локальных кандидатов…")
    if len(pool) <= 45:
        picked = _rank_batch(pool, count)
    else:
        picked = []
        chunk_size = 40
        for offset in range(0, len(pool), chunk_size):
            batch = pool[offset:offset + chunk_size]
            quota = max(1, math.ceil(count * len(batch) / len(pool)))
            picked.extend(_rank_batch(batch, quota))

    picked.sort(key=lambda c: c.score, reverse=True)
    picked = picked[:count]
    for c in picked:
        log(f"Хайлайт {format_ts(c.start)} - {format_ts(c.end)}: {c.title}")
    return picked


# --- Автопоиск вебки через Qwen-VL --------------------------------------------

def _image_data_uri(image_path) -> str:
    """Стоп-кадр в data URI: ширина <=1280 px, JPEG q80 (экономия токенов vision)."""
    import base64

    import cv2
    import numpy as np

    data = np.fromfile(str(image_path), dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"не удалось прочитать кадр: {image_path}")
    height, width = img.shape[:2]
    if width > 1280:
        img = cv2.resize(img, (1280, int(height * 1280 / width)),
                         interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
    if not ok:
        raise ValueError("не удалось сжать кадр в JPEG")
    return "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode()


def _vl_chat(cfg: dict, system: str, user: str, image_uri: str) -> str:
    from openai import OpenAI

    client = OpenAI(
        api_key=cfg["api_key"],
        base_url=cfg["base_url"],
        timeout=180.0,
        max_retries=2,
    )
    kwargs: dict = {
        "model": cfg.get("vl_model") or DEFAULT_VL_MODEL,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": [
                {"type": "text", "text": user},
                {"type": "image_url", "image_url": {"url": image_uri}},
            ]},
        ],
    }
    # Vision-модели могут не принимать response_format: JSON просим промптом
    # и разбираем терпимо к ограждениям (_parse_json).
    if any(h in cfg["base_url"] for h in
           ("qwencloudapi", "maas.aliyuncs", "dashscope.aliyuncs")):
        kwargs["extra_body"] = {"enable_thinking": False}
    response = client.chat.completions.create(**kwargs)
    return response.choices[0].message.content


def _webcam_region_from_bbox(data: dict) -> tuple[float, float, float, float] | None:
    """bbox_1000 -> доли (cx, cy, cw, ch); невалидные и не-вебки отсекаются."""
    if not isinstance(data, dict) or not data.get("found"):
        return None
    bbox = data.get("bbox_1000")
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        return None
    try:
        x1, y1, x2, y2 = (float(v) for v in bbox)
    except (TypeError, ValueError):
        return None
    if not (0 <= x1 < x2 <= 1000 and 0 <= y1 < y2 <= 1000):
        return None
    area = (x2 - x1) * (y2 - y1) / 1_000_000
    if not 0.02 <= area <= 0.55:
        return None
    cx, cy = x1 / 1000, y1 / 1000
    cw, ch = (x2 - x1) / 1000, (y2 - y1) / 1000
    if data.get("type") == "chromakey":
        # Вырезанный по хромакею стример двигается: запас по краям, clamp 0..1.
        pad = 0.025
        nx1, ny1 = max(0.0, cx - pad), max(0.0, cy - pad)
        nx2, ny2 = min(1.0, cx + cw + pad), min(1.0, cy + ch + pad)
        cx, cy, cw, ch = nx1, ny1, nx2 - nx1, ny2 - ny1
    return (round(cx, 4), round(cy, 4), round(cw, 4), round(ch, 4))


def detect_webcam_bbox(
    image_path,
    cfg: dict | None = None,
    log: Callable[[str], None] | None = None,
    cancel_event=None,
) -> dict:
    """Ищет вебку стримера на стоп-кадре через Qwen-VL.

    Возвращает {"found": True, "region": (cx, cy, cw, ch), "type": ...} либо
    {"found": False, "message": ...}; ошибки API не роняют вызывающий UI.
    """
    log = log or (lambda _msg: None)
    cfg = cfg if cfg is not None else load_config()
    if not has_key(cfg):
        return {"found": False, "message": "Ключ Qwen API не задан"}
    try:
        uri = _image_data_uri(image_path)
    except Exception as exc:
        return {"found": False, "message": f"Кадр не прочитан: {exc}"}
    system = (
        "Ты анализируешь кадры стримов и видео. Найди на кадре область "
        "веб-камеры стримера: это может быть прямоугольная рамка с фоном "
        "комнаты или вырезанный по хромакею стример без рамки в углу экрана. "
        "Если веб-камеры нет ИЛИ она занимает почти весь экран (режим Just "
        "Chatting без игры/контента), верни found=false."
    )
    user = (
        "Верни СТРОГО JSON с координатами вебки в шкале 0..1000: "
        '{"found": true, "bbox_1000": [x1, y1, x2, y2], '
        '"type": "framed" или "chromakey"}. '
        'Если вебки нет: {"found": false}.'
    )
    log("Авто-вебка: Qwen-VL ищет камеру на кадре…")
    try:
        raw = _vl_chat(cfg, system, user, uri)
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError("Отменено пользователем")
        data = _parse_json(raw)
    except CancelledError:
        raise
    except Exception as exc:
        log(f"Авто-вебка: ИИ не ответил ({str(exc)[:160]})")
        return {"found": False, "message": f"ИИ не ответил: {str(exc)[:160]}"}
    region = _webcam_region_from_bbox(data)
    if region is None:
        if isinstance(data, dict) and data.get("found"):
            return {"found": False,
                    "message": "ИИ вернул некорректную рамку, обведи вручную"}
        return {"found": False,
                "message": "Вебка не найдена на этом кадре, попробуй другой кадр или обведи вручную"}
    kind = str(data.get("type") or "framed")
    log(f"Авто-вебка найдена ({kind}): {region}")
    return {"found": True, "region": region, "type": kind}


def generate_social_caption(
    title: str,
    transcript: str,
    cfg: dict | None = None,
    log: Callable[[str], None] | None = None,
) -> str:
    """Подпись для YouTube Shorts и Instagram Reels: 1-2 цепляющих предложения + 5-7 хештегов.

    Язык подписи - язык видео (модель определяет по расшифровке).
    При ошибке API - fallback: заголовок + базовые хештеги.
    """
    log = log or (lambda _msg: None)
    cfg = cfg if cfg is not None else load_config()
    fallback = f"{title}\n#shorts #reels #youtube #видео #рекомендации"
    if not has_key(cfg):
        return fallback
    system = (
        "Ты SMM-копирайтер вертикальных видео. Пиши цепляющие подписи для "
        "YouTube Shorts и Instagram Reels на языке видео (добавляй #shorts и #reels)."
    )
    user = (
        f"Заголовок клипа: {title}\nРасшифровка (фрагмент): {transcript[:1500]}\n"
        "Напиши подпись: 1-2 цепляющих предложения и 5-7 хештегов на языке видео. "
        'Верни строго JSON {"caption": "текст подписи с хештегами"}'
    )
    try:
        data = _parse_json(_chat(cfg, system, user))
        caption = str(data.get("caption") or "").strip()
        if caption:
            return caption
    except Exception as exc:
        log(f"Подпись не сгенерирована ({str(exc)[:160]}), использован fallback")
    return fallback
