"""Гармоничный генератор случайных стилей субтитров.

Используется и при первом рендере батча (`randomize_style_per_clip`), и в
API `POST /api/projects/{project_id}/randomize-styles`. Пул тем специально
небольшой и выверенный: светлый читаемый текст + тёмная обводка + акцент,
который не сливается с текстом. Это не «полный random по RGB», а подбор
безопасных сочетаний.
"""
from __future__ import annotations

import random
from collections.abc import Iterable, Mapping
from typing import Any

# Держим в синхроне с core/transcriber.SUBTITLE_FONTS и фронтендом
# studio/web/src/utils/textStyleRandomizer.ts.
DEFAULT_TEXT_STYLE_FONTS = (
    "Montserrat ExtraBold",
    "Arial",
    "Impact",
    "Segoe UI",
    "Verdana",
)

# (название, цвет текста, имя акцента, HEX акцента/подсветки, цвет обводки)
TEXT_STYLE_THEMES: tuple[tuple[str, str, str, str, str], ...] = (
    ("Классика", "#FFFFFF", "Жёлтый", "#FFE24A", "#101014"),
    ("Небо", "#F8FAFC", "Голубой", "#3DC8FF", "#08111F"),
    ("Мята", "#FFFFFF", "Зелёный", "#6BFF8C", "#071A10"),
    ("Коралл", "#FFF7F7", "Розовый", "#FF5C8A", "#1B0A10"),
    ("Закат", "#FFFFFF", "Оранжевый", "#FF8A3D", "#1A0D05"),
    ("Лимон", "#FFFDF5", "Жёлтый", "#FFE24A", "#14120A"),
    ("Лёд", "#F8FAFC", "Голубой", "#7DD3FC", "#0B1220"),
    ("Изумруд", "#F8FFFB", "Зелёный", "#5EEAD4", "#05201C"),
    ("Роза", "#FFF7FA", "Розовый", "#F9A8D4", "#260B18"),
    ("Апельсин", "#FFFBF5", "Оранжевый", "#FDBA74", "#221004"),
)

TEXT_STYLE_KEYS = (
    "sub_font",
    "sub_color",
    "sub_accent",
    "sub_accent_color",
    "sub_outline_color",
    "sub_outline_enabled",
    "sub_highlight_enabled",
    "subtitle_y_pct",
    "sub_size",
)

_SUBTITLE_POSITIONS = (62.0, 66.0, 70.0, 74.0, 78.0, 82.0)
_SUBTITLE_SIZES = tuple(range(78, 117, 2))


def available_fonts(
    preferred: Iterable[str] | None = None,
) -> list[str]:
    raw = list(preferred) if preferred is not None else list(DEFAULT_TEXT_STYLE_FONTS)
    out: list[str] = []
    for item in raw:
        name = str(item or "").strip()
        if name and name not in out:
            out.append(name)
    return out or list(DEFAULT_TEXT_STYLE_FONTS)


def style_signature(style: Mapping[str, Any]) -> tuple[Any, ...]:
    return tuple(style.get(key) for key in TEXT_STYLE_KEYS)


def pick_text_style(
    rng: random.Random | None = None,
    *,
    avoid: Iterable[Mapping[str, Any]] | None = None,
    fonts: Iterable[str] | None = None,
    attempts: int = 60,
) -> dict[str, Any]:
    """Возвращает один валидный стиль текста, не совпадающий с `avoid`."""
    rnd = rng or random
    font_pool = available_fonts(fonts)
    avoid_sigs = {style_signature(item) for item in (avoid or ()) if isinstance(item, Mapping)}

    style: dict[str, Any] = {}
    for attempt in range(max(1, attempts)):
        _name, text_color, accent_name, accent_hex, outline_color = rnd.choice(TEXT_STYLE_THEMES)
        style = {
            "sub_font": rnd.choice(font_pool),
            "sub_color": text_color,
            "sub_accent": accent_name,
            "sub_accent_color": accent_hex,
            "sub_outline_color": outline_color,
            # Иногда оставляем только текст/подсветку, но оставляем читаемость:
            # цвета темы уже контрастные и без обводки/подсветки.
            "sub_outline_enabled": rnd.random() >= 0.12,
            "sub_highlight_enabled": rnd.random() >= 0.18,
            "subtitle_y_pct": rnd.choice(_SUBTITLE_POSITIONS),
            "sub_size": rnd.choice(_SUBTITLE_SIZES),
        }
        sig = style_signature(style)
        if sig not in avoid_sigs:
            return style
        # После нескольких попыток детерминированно меняем шрифт/позицию/размер,
        # чтобы не зациклиться при маленьком пуле шрифтов.
        if attempt >= max(8, attempts // 2):
            alt_font = font_pool[(font_pool.index(style["sub_font"]) + 1) % len(font_pool)]
            alt_pos = _SUBTITLE_POSITIONS[
                (_SUBTITLE_POSITIONS.index(float(style["subtitle_y_pct"])) + 1) % len(_SUBTITLE_POSITIONS)
            ]
            alt_size = _SUBTITLE_SIZES[
                (_SUBTITLE_SIZES.index(int(style["sub_size"])) + 1) % len(_SUBTITLE_SIZES)
            ]
            style = {**style, "sub_font": alt_font, "subtitle_y_pct": alt_pos, "sub_size": alt_size}
            if style_signature(style) not in avoid_sigs:
                return style
    return style


def pick_text_style_sequence(
    count: int,
    rng: random.Random | None = None,
    *,
    fonts: Iterable[str] | None = None,
    avoid: Iterable[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Подбирает `count` стилей без повторов подряд.

    Кроме запрета соседних повторов стараемся не повторять стиль внутри
    батча вовсе (для 1-50 клипов пул комбинаций это позволяет).
    """
    n = max(0, int(count))
    if n <= 0:
        return []
    rnd = rng or random
    pool = available_fonts(fonts)
    used: list[dict[str, Any]] = [dict(item) for item in (avoid or ()) if isinstance(item, Mapping)]
    out: list[dict[str, Any]] = []
    for _ in range(n):
        style = pick_text_style(rnd, avoid=used, fonts=pool)
        prev_sig = style_signature(used[-1]) if used else None
        guard = 0
        while prev_sig is not None and style_signature(style) == prev_sig and guard < 20:
            guard += 1
            style = pick_text_style(rnd, avoid=[used[-1]], fonts=pool, attempts=18)
            if style_signature(style) == prev_sig:
                # Детерминированно меняем шрифт и размер, чтобы гарантировать отличие.
                old_font = style["sub_font"]
                idx = pool.index(old_font) if old_font in pool else 0
                new_font = pool[(idx + guard) % len(pool)]
                old_size = int(style["sub_size"])
                new_size = _SUBTITLE_SIZES[
                    (_SUBTITLE_SIZES.index(old_size) + guard) % len(_SUBTITLE_SIZES)
                ] if old_size in _SUBTITLE_SIZES else _SUBTITLE_SIZES[guard % len(_SUBTITLE_SIZES)]
                old_pos = float(style["subtitle_y_pct"])
                new_pos = _SUBTITLE_POSITIONS[
                    (_SUBTITLE_POSITIONS.index(old_pos) + guard) % len(_SUBTITLE_POSITIONS)
                ] if old_pos in _SUBTITLE_POSITIONS else _SUBTITLE_POSITIONS[guard % len(_SUBTITLE_POSITIONS)]
                style = {**style, "sub_font": new_font, "sub_size": new_size, "subtitle_y_pct": new_pos}
        used.append(style)
        out.append(style)
    return out


def apply_text_style(overrides: Mapping[str, Any] | None, style: Mapping[str, Any]) -> dict[str, Any]:
    merged = dict(overrides or {})
    for key in TEXT_STYLE_KEYS:
        if key in style:
            merged[key] = style[key]
    return merged
