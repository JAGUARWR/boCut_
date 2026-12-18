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
    "full_retention": "Фулл + залипалка",
}
CROP_CYCLE = ["center", "blur", "split"]
REMOTE_CROP_CYCLE = [
    "split",
    "webcam_retention",
    "webcam_blur",
    "center",
    "blur",
    "full_retention",
]
REMOTE_CROP_TITLES = {
    "split": "Игра + вебка",
    "webcam_retention": "Вебка + залипалка",
    "webcam_blur": "Вебка на размытом фоне",
    "center": "Центр 9:16",
    "blur": "16:9 на размытом фоне",
    "full_retention": "Только залипалка",
}
REMOTE_CROP_DESCRIPTIONS = {
    "split": "Игра + вебка: сверху вебка, снизу экран или игра",
    "webcam_retention": "Вебка + залипалка: сверху вебка, снизу ролик-залипалка",
    "webcam_blur": "Вебка на размытом фоне: вебка по центру, фон мягко размыт",
    "center": "Центр 9:16: быстрый кроп по центру кадра",
    "blur": "16:9 на размытом фоне: весь широкий кадр на мягком фоне",
    "full_retention": "Только залипалка: сверху полный кадр, снизу залипалка",
}
REMOTE_PRESET_PAGE_SIZE = 8
REMOTE_CLIP_CHOICES = [5, 10, 15, 20, 30]
SUBS_CHOICES = ["Караоке + ИИ", "Караоке", "Фразы", "Выкл"]
CLIP_CHOICES = [3, 5, 8, 10, 20, 35, 50, 75, 100]

# Встроенные стили залипалок (совпадают с core/retention_bg.RETENTION_PRESETS).
BUILTIN_RETENTION_PRESETS = (
    {"id": "ring_escape", "name": "Побег из колец"},
    {"id": "duplicator_traps", "name": "Ловушки-размножители"},
    {"id": "spike_shaft", "name": "Шахта с шипами"},
    {"id": "spiral_pipe", "name": "Множители (спираль)"},
    {"id": "breaker_cluster", "name": "Разбивалка"},
    {"id": "laser_battle", "name": "Лазерные битвы"},
    {"id": "core_rings", "name": "Кольца с мишенью"},
    {"id": "neon_rings", "name": "Неоновые кольца"},
)
BUILTIN_RETENTION_LABELS = {p["id"]: p["name"] for p in BUILTIN_RETENTION_PRESETS}
DEFAULT_RETENTION_SELECTED = "ring_escape"
DEFAULT_RETENTION_SELECTED_NAME = "Побег из колец"
REMOTE_RETENTION_MODES = ("full_retention", "webcam_retention")


def builtin_retention_presets() -> list[dict[str, str]]:
    return [dict(p) for p in BUILTIN_RETENTION_PRESETS]


def retention_label(key: str, fallback: str = "") -> str:
    raw = str(key or "").strip()
    if raw in BUILTIN_RETENTION_LABELS:
        return BUILTIN_RETENTION_LABELS[raw]
    return str(fallback or raw or DEFAULT_RETENTION_SELECTED_NAME)


def _short_text(text: str, limit: int) -> str:
    value = str(text or "").strip()
    return value if len(value) <= limit else value[: max(1, limit - 1)] + "…"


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


def yes_no_keyboard(yes_cb: str, no_cb: str, *, yes_text: str = "✅ Да, публиковать") -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text=yes_text, callback_data=yes_cb)
    b.button(text="↩️ Нет", callback_data=no_cb)
    b.adjust(2)
    return b.as_markup()


def main_menu_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📂 Мои проекты")],
            [
                KeyboardButton(text="➕ Новая нарезка"),
                KeyboardButton(text="📋 Проекты и очередь"),
            ],
            [
                KeyboardButton(text="⚙️ Настройки"),
                KeyboardButton(text="📊 Статус"),
                KeyboardButton(text="❓ Памятка"),
            ],
            [KeyboardButton(text="🛠 Починить с ИИ")],
        ],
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
    b.button(text="🗑 Удалить проект", callback_data=cb("pdelask", f"{tg_project_id}:{page}"))
    b.button(text="📂 Все проекты", callback_data=cb("pjp", page))
    b.adjust(2)
    return b.as_markup()


# ------------------------------------------------------- пульт Studio (remote)
def _onoff(value: object) -> str:
    return "вкл" if bool(value) else "выкл"


def _range_label(d) -> str:
    start = str(getattr(d, "range_start", "") or "")
    end = str(getattr(d, "range_end", "") or "")
    return f"{start}-{end}" if start or end else "весь ролик"


def remote_draft_keyboard(d) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    rows: list[int] = []
    preset_name = str(getattr(d, "preset_name", "") or getattr(d, "preset_id", "") or "не выбран")
    crop_mode = str(getattr(d, "crop_mode", "blur") or "blur")
    cur_count = int(getattr(d, "ai_count", 5) or 5)
    b.button(text=f"📂 Пресет: {preset_name[:32]}", callback_data=cb("rcard", "presets"))
    rows.append(1)
    b.button(
        text=f"🖼 Режим кадра: {REMOTE_CROP_TITLES.get(crop_mode, crop_mode)}",
        callback_data=cb("rcard", "crops"),
    )
    rows.append(1)
    if crop_mode in REMOTE_RETENTION_MODES:
        ret_name = retention_label(
            str(getattr(d, "retention_selected", "") or ""),
            str(getattr(d, "retention_selected_name", "") or ""),
        )
        b.button(
            text=f"🎮 Залипалка: {_short_text(ret_name, 32)}",
            callback_data=cb("rcard", "retention"),
        )
        rows.append(1)
    b.button(text=f"🎞 Клипов: {cur_count}", callback_data=cb("rcard", "counts"))
    rows.append(1)
    b.button(
        text=f"⏱ Диапазон: {_range_label(d)}",
        callback_data=cb("rcard", "range"),
    )
    b.button(text="🧹 Сбросить диапазон", callback_data=cb("rcard", "range_reset"))
    rows.append(2)
    b.button(
        text=f"💬 Субтитры: {_onoff(getattr(d, 'subs_enabled', True))}",
        callback_data=cb("rcard", "t:subs_enabled"),
    )
    b.button(
        text=f"🔥 Хук: {_onoff(getattr(d, 'hook_enabled', False))}",
        callback_data=cb("rcard", "t:hook_enabled"),
    )
    rows.append(2)
    b.button(
        text=f"🤖 ИИ-отбор: {_onoff(getattr(d, 'ai_search', False))}",
        callback_data=cb("rcard", "t:ai_search"),
    )
    b.button(
        text=f"🎲 Разный стиль на клип: {_onoff(getattr(d, 'randomize_style_per_clip', False))}",
        callback_data=cb("rcard", "t:randomize_style_per_clip"),
    )
    rows.append(2)
    b.button(text="🚀 Запустить нарезку", callback_data=cb("rcard", "go"))
    rows.append(1)
    b.button(text="❌ Отмена", callback_data=cb("rcard", "cancel"))
    rows.append(1)
    b.adjust(*rows)
    return b.as_markup()


def remote_preset_picker_keyboard(
    presets: list[dict],
    current_id: str,
    page: int,
    total_pages: int,
    *,
    settings_mode: bool = False,
) -> InlineKeyboardMarkup:
    """Drill-down список пресетов: по одной кнопке в ряд, текущий с ✅."""
    prefix = "rset" if settings_mode else "rcard"
    b = InlineKeyboardBuilder()
    rows: list[int] = []
    page_size = REMOTE_PRESET_PAGE_SIZE
    start = page * page_size
    for global_idx, preset in enumerate(presets[start:start + page_size], start=start):
        pid = str(preset.get("id") or "")
        name = str(preset.get("name") or pid or f"Пресет {global_idx + 1}").strip()
        mark = "✅ " if current_id and pid == current_id else ""
        b.button(text=f"{mark}{name}", callback_data=cb(prefix, f"psel:{global_idx}"))
        rows.append(1)
    if not presets:
        b.button(text="Пресеты не найдены", callback_data=cb(prefix, "presets"))
        rows.append(1)
    if total_pages > 1:
        nav = InlineKeyboardBuilder()
        if page > 0:
            nav.button(text="⬅️ Назад", callback_data=cb(prefix, f"presets:{page - 1}"))
        nav.button(
            text=f"{page + 1}/{total_pages}",
            callback_data=cb(prefix, f"presets:{page}"),
        )
        if page + 1 < total_pages:
            nav.button(text="Вперёд ➡️", callback_data=cb(prefix, f"presets:{page + 1}"))
        nav.adjust(3)
        for row in nav.export():
            b.row(*row)
        rows.append(3)
    back_text = "↩️ Назад в настройки" if settings_mode else "↩️ Назад к настройке нарезки"
    b.button(text=back_text, callback_data=cb(prefix, "back"))
    rows.append(1)
    b.adjust(*rows)
    return b.as_markup()


def remote_crop_picker_keyboard(current_mode: str, *, settings_mode: bool = False) -> InlineKeyboardMarkup:
    prefix = "rset" if settings_mode else "rcard"
    b = InlineKeyboardBuilder()
    rows: list[int] = []
    for mode in REMOTE_CROP_CYCLE:
        title = REMOTE_CROP_TITLES.get(mode, mode)
        mark = "✅ " if mode == current_mode else ""
        b.button(text=f"{mark}{title}", callback_data=cb(prefix, f"csel:{mode}"))
        rows.append(1)
    back_text = "↩️ Назад в настройки" if settings_mode else "↩️ Назад к настройке нарезки"
    b.button(text=back_text, callback_data=cb(prefix, "back"))
    rows.append(1)
    b.adjust(*rows)
    return b.as_markup()


def remote_count_picker_keyboard(current_count: int) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    rows: list[int] = []
    for n in REMOTE_CLIP_CHOICES:
        mark = "✅ " if int(current_count) == n else ""
        b.button(text=f"{mark}{n} клипов", callback_data=cb("rcard", f"cset:{n}"))
        rows.append(1)
    b.button(text="↩️ Назад к настройке нарезки", callback_data=cb("rcard", "back"))
    rows.append(1)
    b.adjust(*rows)
    return b.as_markup()


def remote_retention_picker_keyboard(
    choices: list[dict],
    current_key: str,
    *,
    settings_mode: bool = False,
) -> InlineKeyboardMarkup:
    """Drill-down выбор залипалки: свои/сгенерированные и встроенные стили."""
    prefix = "rset" if settings_mode else "rcard"
    b = InlineKeyboardBuilder()
    rows: list[int] = []
    for idx, item in enumerate(choices):
        key = str(item.get("key") or "")
        label = _short_text(str(item.get("label") or key or f"Залипалка {idx + 1}"), 42)
        mark = "✅ " if current_key and key == current_key else ""
        b.button(text=f"{mark}{label}", callback_data=cb(prefix, f"rsel:{idx}"))
        rows.append(1)
    if not choices:
        b.button(text="Нет доступных залипалок", callback_data=cb(prefix, "retention"))
        rows.append(1)
    back_text = "↩️ Назад в настройки" if settings_mode else "↩️ Назад к настройке нарезки"
    b.button(text=back_text, callback_data=cb(prefix, "back"))
    rows.append(1)
    b.adjust(*rows)
    return b.as_markup()


def remote_job_keyboard(project_id: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="⏹ Остановить", callback_data=cb("rjob", f"cancel:{project_id}"))
    b.adjust(1)
    return b.as_markup()


def remote_result_keyboard(project_id: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="📤 Отправить все клипы", callback_data=cb("rsendall", project_id))
    b.button(text="🎬 Выбрать клипы", callback_data=cb("rclips", f"{project_id}:0"))
    b.button(text="🎲 Рандом стилей + перерендер", callback_data=cb("rrand", project_id))
    b.adjust(1)
    return b.as_markup()


def remote_projects_keyboard(
    projects: list[dict],
    page: int,
    total_pages: int,
    *,
    active_project_id: str | None = None,
) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    rows: list[int] = []
    if active_project_id:
        b.button(text="⏹ Отменить активную задачу", callback_data=cb("rproj", f"cancel:{active_project_id}"))
        rows.append(1)
    for proj in projects:
        pid = str(proj.get("id") or "")
        title = str(proj.get("title") or f"Проект {pid}").strip()
        short = title if len(title) <= 28 else title[:27] + "…"
        status = str(proj.get("status") or "—")
        cnt = proj.get("clip_count")
        if cnt is None:
            cnt = proj.get("ready_count", 0)
        b.button(
            text=f"📁 {short} · {status} · {int(cnt or 0)} кл.",
            callback_data=cb("rproj", f"open:{pid}:{page}"),
        )
        rows.append(1)
    if total_pages > 1:
        nav = InlineKeyboardBuilder()
        if page > 0:
            nav.button(text="⬅️ Назад", callback_data=cb("rplist", page - 1))
        nav.button(text=f"{page + 1}/{total_pages}", callback_data=cb("rplist", page))
        if page + 1 < total_pages:
            nav.button(text="Вперёд ➡️", callback_data=cb("rplist", page + 1))
        nav.adjust(3)
        for row in nav.export():
            b.row(*row)
        rows.append(3)
    b.button(text="🔄 Обновить", callback_data=cb("rplist", page))
    b.adjust(*(rows + [1]))
    return b.as_markup()


def remote_project_keyboard(project_id: str, page: int = 0, *, failed: bool = False) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    rows: list[int] = []
    if failed:
        ctx = _rep_ctx(project_id, page)
        b.button(text="🛠 Починить с ИИ", callback_data=_rep_cb("open", ctx))
        rows.append(1)
        b.button(text="🔁 Перезапустить проект", callback_data=_rep_cb("restart", ctx))
        rows.append(1)
    b.button(text="📤 Отправить все клипы", callback_data=cb("rsendall", project_id))
    rows.append(1)
    b.button(text="🎬 Клипы", callback_data=cb("rclips", f"{project_id}:0"))
    rows.append(1)
    b.button(text="🎲 Случайный стиль всем + перерендер", callback_data=cb("rrand", project_id))
    rows.append(1)
    b.button(text="🔄 Обновить", callback_data=cb("rproj", f"open:{project_id}:{page}"))
    b.button(text="📋 К списку проектов", callback_data=cb("rplist", page))
    rows.append(2)
    b.button(text="🗑 Удалить проект", callback_data=cb("rdel", f"{project_id}:{page}"))
    rows.append(1)
    b.adjust(*rows)
    return b.as_markup()


def remote_clips_keyboard(
    project_id: str,
    clips: list[dict],
    page: int,
    total_pages: int,
) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    rows: list[int] = []
    for clip in clips:
        idx = clip.get("index_num", 0)
        num = int(idx) + 1 if str(idx).isdigit() or isinstance(idx, int) else 1
        dur = float(clip.get("duration_sec") or 0.0)
        status = "готов" if str(clip.get("status") or "") == "ready" else str(clip.get("status") or "—")
        b.button(
            text=f"📤 Клип #{num} · {dur:.0f} с · {status}",
            callback_data=cb("rclip", f"{project_id}:{idx}"),
        )
        rows.append(1)
    if total_pages > 1:
        nav = InlineKeyboardBuilder()
        if page > 0:
            nav.button(text="⬅️ Назад", callback_data=cb("rclips", f"{project_id}:{page - 1}"))
        nav.button(text=f"{page + 1}/{total_pages}", callback_data=cb("rclips", f"{project_id}:{page}"))
        if page + 1 < total_pages:
            nav.button(text="Вперёд ➡️", callback_data=cb("rclips", f"{project_id}:{page + 1}"))
        nav.adjust(3)
        for row in nav.export():
            b.row(*row)
        rows.append(3)
    b.button(text="↩️ К проекту", callback_data=cb("rproj", f"open:{project_id}:0"))
    rows.append(1)
    b.adjust(*rows)
    return b.as_markup()


def remote_delete_confirm_keyboard(project_id: str, page: int = 0) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="✅ Да, удалить", callback_data=cb("rdelyes", f"{project_id}:{page}"))
    b.button(text="↩️ Отмена", callback_data=cb("rdelno", f"{project_id}:{page}"))
    b.adjust(2)
    return b.as_markup()


def remote_settings_keyboard(settings: dict, presets: list[dict]) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    rows: list[int] = []
    current_preset = str(settings.get("preset_id") or "")
    preset_name = ""
    for preset in presets:
        if str(preset.get("id") or "") == current_preset:
            preset_name = str(preset.get("name") or current_preset)
            break
    if not preset_name:
        preset_name = str(settings.get("preset_name") or current_preset or "не выбран")
    short = preset_name if len(preset_name) <= 34 else preset_name[:33] + "…"
    b.button(
        text=f"📂 Пресет по умолчанию: {short}",
        callback_data=cb("rset", "presets"),
    )
    rows.append(1)
    crop_mode = str(settings.get("remote_crop_mode") or "blur")
    crop_title = REMOTE_CROP_TITLES.get(crop_mode, crop_mode)
    b.button(
        text=f"🖼 Режим кадра по умолчанию: {crop_title}",
        callback_data=cb("rset", "crops"),
    )
    rows.append(1)
    ret_name = retention_label(
        str(settings.get("retention_selected") or ""),
        str(settings.get("retention_selected_name") or ""),
    )
    b.button(
        text=f"🎮 Залипалка: {_short_text(ret_name, 34)}",
        callback_data=cb("rset", "retention"),
    )
    rows.append(1)
    toggle_labels = [
        ("subs_enabled", "Субтитры"),
        ("sub_outline_enabled", "Обводка субтитров"),
        ("sub_highlight_enabled", "Подсветка слова"),
        ("hook_enabled", "Хуки"),
        ("ai_search", "ИИ-отбор"),
        ("randomize_style_per_clip", "Разный стиль на клип"),
        ("retention_random_start", "Случайный старт залипалки"),
        ("auto_send_clips", "Автоотправка клипов в чат"),
    ]
    for key, label in toggle_labels:
        b.button(
            text=f"{'✅' if bool(settings.get(key)) else '⬜'} {label}",
            callback_data=cb("rset", f"t:{key}"),
        )
        rows.append(1)
    b.adjust(*rows)
    return b.as_markup()


def remote_batch_keyboard(project_id: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="📋 Проекты и очередь", callback_data=cb("rproj", f"open:{project_id}:0"))
    b.button(text="⏹ Остановить перерендер", callback_data=cb("rbatch", f"cancel:{project_id}"))
    b.adjust(2)
    return b.as_markup()


# --------------------------------------------------- починка и обслуживание
def _rep_cb(action: str, ctx: str, extra: str | None = None) -> str:
    tail = f"{action}:{ctx}" if extra is None else f"{action}:{ctx}:{extra}"
    return cb("rep", tail)


def _rep_ctx(project_id: str, page: int = 0) -> str:
    return f"p.{project_id}.{int(page)}"


def status_inline_keyboard() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="🛠 Починить с ИИ", callback_data=_rep_cb("open", "status"))
    b.adjust(1)
    return b.as_markup()


def failed_project_keyboard(project_id: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    ctx = _rep_ctx(project_id, 0)
    b.button(text="🛠 Починить с ИИ", callback_data=_rep_cb("open", ctx))
    b.button(text="🔁 Перезапустить проект", callback_data=_rep_cb("restart", ctx))
    b.adjust(1)
    return b.as_markup()


def repair_menu_keyboard(ctx: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="🤖 Запустить диагностику с ИИ", callback_data=_rep_cb("ai", ctx))
    b.button(text="🔄 Обновить yt-dlp", callback_data=_rep_cb("ytdlp", ctx))
    b.button(text="🧹 Очистить временные файлы", callback_data=_rep_cb("clean", ctx))
    b.button(text="📋 Подробная диагностика ПК", callback_data=_rep_cb("info", ctx))
    b.button(text="↩️ Назад", callback_data=_rep_cb("back", ctx))
    b.adjust(1, 1, 1, 1, 1)
    return b.as_markup()


def repair_back_keyboard(ctx: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="↩️ Назад", callback_data=_rep_cb("back", ctx))
    b.adjust(1)
    return b.as_markup()


def service_result_keyboard(ctx: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="🛠 К починке", callback_data=_rep_cb("open", ctx))
    b.button(text="↩️ Назад", callback_data=_rep_cb("back", ctx))
    b.adjust(2)
    return b.as_markup()


def repair_summary_keyboard(
    ctx: str,
    action_items: list[dict],
    *,
    project_id: str = "",
) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    rows: list[int] = []
    for item in action_items or []:
        if not isinstance(item, dict) or not item.get("safe"):
            continue
        action_id = str(item.get("id") or "").strip()
        if not action_id:
            continue
        label = _short_text(str(item.get("label") or action_id), 26)
        b.button(
            text=f"⚡ Применить фикс ИИ: {label}",
            callback_data=_rep_cb("apply", ctx, action_id),
        )
        rows.append(1)
    if project_id:
        b.button(
            text="🔁 Перезапустить проект после починки",
            callback_data=_rep_cb("restart", ctx),
        )
        rows.append(1)
    b.button(text="↩️ Назад", callback_data=_rep_cb("back", ctx))
    rows.append(1)
    b.button(text="🛠 К починке", callback_data=_rep_cb("open", ctx))
    rows.append(1)
    b.adjust(*rows)
    return b.as_markup()


def ai_fix_confirm_keyboard(ctx: str, action_id: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="✅ Да, применить", callback_data=_rep_cb("applyyes", ctx, action_id))
    b.button(text="↩️ Отмена", callback_data=_rep_cb("open", ctx))
    b.adjust(2)
    return b.as_markup()


def clean_confirm_keyboard(ctx: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="✅ Да, очистить", callback_data=_rep_cb("cleanyes", ctx))
    b.button(text="↩️ Отмена", callback_data=_rep_cb("open", ctx))
    b.adjust(2)
    return b.as_markup()
