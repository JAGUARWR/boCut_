"""Inline-клавиатуры бота.

В callback_data уходят только короткие ASCII-ключи и числовые индексы:
лимит Telegram 64 байта, кириллические имена файлов/пресетов туда не попадают.
"""
from __future__ import annotations

from aiogram.types import InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

MODE_LABELS = {"video": "🎬 Видео", "stream": "🟣 Стрим (VOD эконом)"}
CROP_LABELS = {
    "center": "Кроп",
    "blur": "Размытие",
    "split": "Сплит (Вебка)",
    "webcam_retention": "Вебка + залипалка",
    "webcam_blur": "Вебка + блюр",
}
CROP_CYCLE = ["center", "blur", "split"]
SUBS_CHOICES = ["Караоке + ИИ", "Караоке", "Фразы", "Выкл"]
CLIP_CHOICES = [3, 5, 8, 10, 20, 35, 50, 75, 100]


def cb(key: str, idx: int | str | None = None) -> str:
    data = key if idx is None else f"{key}:{idx}"
    if len(data.encode("utf-8")) > 64:
        raise ValueError(f"callback_data длиннее 64 байт: {data!r}")
    return data


def card_keyboard(s: dict) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="⚡ Быстрый старт", callback_data=cb("q"))
    b.button(text=f"Режим: {MODE_LABELS[s['source_mode']]}", callback_data=cb("m"))
    b.button(text=f"Формат: {CROP_LABELS.get(s['crop_mode'], s['crop_mode'])}", callback_data=cb("f"))
    rows = [1, 1, 1]
    if s["crop_mode"] == "split":
        b.button(text="⬆️ Вебка сверху" if s["cam_top"] else "⬇️ Вебка снизу",
                 callback_data=cb("o"))
        b.button(text="📂 Выбрать пресет", callback_data=cb("p"))
        b.button(text="🤖 Авто-вебка", callback_data=cb("a"))
        rows.append(3)
    b.button(text="🖼 Баннер" if s["banner"] else "🚫 Баннер: нет", callback_data=cb("b"))
    b.button(text=f"🎬 Клипов: {s['clips']}", callback_data=cb("c"))
    b.button(text=f"💬 Субтитры: {s['subs']}", callback_data=cb("s"))
    b.button(text="🚀 В очередь", callback_data=cb("g"))
    b.button(text="❌ Отмена", callback_data=cb("x"))
    rows += [1, 1, 1, 2]
    b.adjust(*rows)
    return b.as_markup()


KEY_MODE_LABELS = {"off": "Выкл", "green": "Зелёный фон", "black": "Чёрный фон"}
BANNER_POSITIONS = {"t": "top", "c": "center", "b": "bottom"}
BANNER_SCALES = [45, 60, 75]


def banner_keyboard(banners: list[str], settings: dict) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for i, name in enumerate(banners):
        b.button(text=f"🖼 {name[:48]}", callback_data=cb("bp", i))
    b.button(text="🚫 Без баннера", callback_data=cb("bn"))
    b.button(text="⬆️ Сверху", callback_data=cb("bpos", "t"))
    b.button(text="⏺ Центр", callback_data=cb("bpos", "c"))
    b.button(text="⬇️ Снизу", callback_data=cb("bpos", "b"))
    for pct in BANNER_SCALES:
        mark = "✓ " if int(settings.get("banner_scale", 60)) == pct else ""
        b.button(text=f"{mark}{pct}%", callback_data=cb("bsc", pct))
    mode = settings.get("key_mode", "off")
    b.button(text=f"Фон: {KEY_MODE_LABELS.get(mode, mode)}", callback_data=cb("bkey"))
    timed = settings.get("banner_mode", "loop") == "timed"
    b.button(text="🔊 Вставка 10–20 с" if timed else "🔁 Постоянный",
             callback_data=cb("bmode"))
    b.button(text="↩️ Назад", callback_data=cb("bb"))
    b.adjust(1, 1, 3, 3, 1, 1, 1)
    return b.as_markup()


def presets_keyboard(presets: list[str]) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for i, name in enumerate(presets):
        b.button(text=f"📂 {name[:48]}", callback_data=cb("pp", i))
    b.button(text="↩️ Назад", callback_data=cb("pb"))
    b.adjust(1)
    return b.as_markup()


def webcam_keyboard(found: bool) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    if found:
        b.button(text="✅ Подтвердить рамку", callback_data=cb("wa"))
    b.button(text="⏭ Другой кадр (+5 мин)", callback_data=cb("wn"))
    b.button(text="📂 Выбрать из пресетов", callback_data=cb("wp"))
    b.button(text="↩️ Назад", callback_data=cb("wb"))
    b.adjust(1 if found else 3)
    return b.as_markup()


def cancel_keyboard() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="🧹 Очистить всю очередь", callback_data=cb("qc"))
    b.adjust(1)
    return b.as_markup()


def clip_keyboard(
    clip_id: str,
    platforms: set[str],
    ig_accounts: list[dict] | None = None,
) -> InlineKeyboardMarkup:
    """Клавиатура публикации готового клипа строго в Instagram Reels (+ отложка/подпись)."""
    b = InlineKeyboardBuilder()
    rows: list[int] = []
    if ig_accounts and len(ig_accounts) > 1:
        for idx, acc in enumerate(ig_accounts[:4]):
            uname = str(acc.get("username") or acc.get("displayName") or f"IG #{idx + 1}")
            b.button(text=f"📸 @{uname[:18]}", callback_data=cb(f"puba:{idx}", clip_id))
        rows.append(min(2, len(ig_accounts[:4])))
    elif "instagram" in platforms or ig_accounts:
        b.button(text="📸 В Reels", callback_data=cb("pub:ig", clip_id))
        rows.append(1)
    b.button(text="🕒 Отложка", callback_data=cb("sch", clip_id))
    b.button(text="✏️ Подпись", callback_data=cb("cap", clip_id))
    rows.append(2)
    b.adjust(*rows)
    return b.as_markup()


def schedule_keyboard(clip_id: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="+1 ч", callback_data=cb("sch1", clip_id))
    b.button(text="+3 ч", callback_data=cb("sch3", clip_id))
    b.button(text="+6 ч", callback_data=cb("sch6", clip_id))
    b.button(text="Завтра 12:00", callback_data=cb("sch12", clip_id))
    b.button(text="↩️ Назад", callback_data=cb("back", clip_id))
    b.adjust(4, 1)
    return b.as_markup()


def caption_keyboard(clip_id: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="🔄 Пересоздать описание", callback_data=cb("regen", clip_id))
    b.button(text="✍️ Свой текст", callback_data=cb("own", clip_id))
    b.button(text="↩️ Назад", callback_data=cb("back", clip_id))
    b.adjust(1)
    return b.as_markup()


def accounts_keyboard() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="🔄 Обновить список", callback_data=cb("accrefresh"))
    b.adjust(1)
    return b.as_markup()


def yes_no_keyboard(yes_cb: str, no_cb: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="✅ Да, публиковать", callback_data=yes_cb)
    b.button(text="↩️ Нет", callback_data=no_cb)
    b.adjust(2)
    return b.as_markup()


def main_menu_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="📂 Мои проекты")]],
        resize_keyboard=True,
    )


def projects_list_keyboard(
    projects: list[dict],
    page: int,
    total_pages: int,
) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for proj in projects:
        raw_name = str(proj.get("name") or f"Проект {proj['id']}").strip()
        short_name = raw_name if len(raw_name) <= 28 else raw_name[:27] + "…"
        cnt = int(proj.get("clip_count") or 0)
        created = str(proj.get("created_at") or "")[:10]
        date_part = f"{created[8:10]}.{created[5:7]}" if len(created) >= 10 else created
        label = f"📁 {short_name} · {cnt} кл. · {date_part}".strip(" ·")
        b.button(text=label, callback_data=cb("pj", f"{proj['id']}:{page}"))
    b.adjust(1)

    if total_pages > 1:
        nav = InlineKeyboardBuilder()
        if page > 0:
            nav.button(text="⬅️ Назад", callback_data=cb("pjp", page - 1))
        nav.button(text=f"{page + 1}/{total_pages}", callback_data=cb("noop"))
        if page + 1 < total_pages:
            nav.button(text="Вперёд ➡️", callback_data=cb("pjp", page + 1))
        nav.adjust(3)
        for row in nav.export():
            b.row(*row)

    b.row(
        InlineKeyboardBuilder().button(text="🔄 Обновить", callback_data=cb("pjp", page)).export()[0][0]
    )
    return b.as_markup()


def project_actions_keyboard(tg_project_id: int, page: int = 0) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="🗑 Удалить проект", callback_data=cb("pdel", f"{tg_project_id}:{page}"))
    b.button(text="📂 Все проекты", callback_data=cb("pjp", page))
    b.adjust(2)
    return b.as_markup()
