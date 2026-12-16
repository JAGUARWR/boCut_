"""Команды и интерактивный мастер настройки задачи в Telegram."""
from __future__ import annotations

import asyncio
import logging
import re
import shutil
import threading
from dataclasses import dataclass
from pathlib import Path

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, FSInputFile, Message

from bot import clips_store
from bot import keyboards as kb
from bot.config import (
    BotConfig,
    fix_missing_banner,
    list_banners,
    list_presets,
    load_last_settings,
    preset_region,
    save_last_settings,
)
from bot.worker import Job, Worker
from core import ai, paths, publisher, runtime, webcam_detect
from core.downloader import grab_frame
from core.pipeline import JobConfig
from core.processor import BannerSettings, SplitSettings
from studio.server.db import StudioDB
from utils.system_check import PROJECT_ROOT

log = logging.getLogger("bot.handlers")
router = Router()

URL_RE = re.compile(r"https?://\S+")
# user_id -> clip_id: ждём следующим сообщением свой текст подписи
CAPTION_EDIT: dict[int, str] = {}
PLATFORM_NAMES = {"instagram": "Instagram Reels"}
REELS_ONLY_NOTE = (
    "ℹ️ Автопостинг работает только для Instagram Reels. "
    "В YouTube Shorts и TikTok загружайте готовые файлы вручную для максимальных охватов."
)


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
        path = banners_dir / s["banner"]
        if path.is_file():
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
            await _safe_edit_note(f"❌ Не удалось получить кадры: {exc}")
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
        await _safe_edit_note(f"❌ Не удалось определить вебку: {exc}")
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
            if fid:
                await callback.message.answer_video(video=fid, caption=caption)
                sent += 1
            elif fpath and Path(fpath).is_file():
                await callback.message.answer_video(video=FSInputFile(fpath), caption=caption)
                sent += 1
        await callback.message.answer(
            f"✅ Отправлено клипов: {sent}/{len(clips)}",
            reply_markup=kb.project_actions_keyboard(tg_pid, page=page),
        )
        return True
    return False


@router.message(Command("start", "help"))
async def cmd_start(message: Message, worker: Worker, sysinfo) -> None:
    await message.answer(
        "🎬 Бот нарезки Shorts/Reels/TikTok.\n"
        "Пришлите ссылку (YouTube, Twitch VOD, Kick) - появится карточка настроек: "
        "режим, формат, вебка, баннер, клипы, субтитры. ⚡ - быстрый старт с прошлыми "
        "настройками.\n"
        "/projects или кнопка «📂 Мои проекты» — каталог проектов из Studio,\n"
        "/status - очередь и диск, /cancel - отмена текущей задачи, /clean - очистка temp, "
        "/accounts - аккаунты Zernio для автопостинга.\n"
        f"Кодировщик: {'NVENC' if sysinfo.nvenc else 'CPU x264'}.",
        reply_markup=kb.main_menu_keyboard(),
    )


@router.message(Command("projects"))
@router.message(F.text == "📂 Мои проекты")
async def cmd_projects(message: Message) -> None:
    await _show_projects_list(message, page=0, edit=False)


@router.message(Command("accounts"))
async def cmd_accounts(message: Message, worker: Worker) -> None:
    try:
        accounts = await asyncio.to_thread(publisher.list_accounts)
    except publisher.SessionExpiredError as exc:
        await message.answer(f"🔑 {exc}")
        return
    except Exception as exc:
        await message.answer(f"❌ Zernio недоступен: {exc}")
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
async def cmd_status(message: Message, worker: Worker, bot_cfg: BotConfig, sysinfo) -> None:
    storage_drive = paths.TEMP_DIR.drive or "?"
    system_drive = Path(PROJECT_ROOT.drive + "/") if PROJECT_ROOT.drive else PROJECT_ROOT
    free_storage = shutil.disk_usage(paths.TEMP_DIR).free / (1024 ** 3)
    free_system = shutil.disk_usage(system_drive).free / (1024 ** 3)
    current = worker.current
    lines = [
        f"Текущая задача: {current.config.src if current else 'нет'}",
        f"В очереди: {worker.queue.qsize()}",
        f"Диск хранения ({storage_drive}): {free_storage:.1f} ГБ свободно",
        f"Системный диск ({system_drive.drive or '?'}): {free_system:.1f} ГБ свободно",
        f"FFmpeg: {'есть' if sysinfo.ffmpeg else 'нет'} | "
        f"NVENC: {'да' if sysinfo.nvenc else 'нет'}",
        f"Лимит отправки: {bot_cfg.max_upload_mb} МБ | автоочистка: "
        f"{'вкл' if bot_cfg.auto_clean else 'выкл'}",
    ]
    await message.answer("\n".join(lines))


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, worker: Worker) -> None:
    if worker.cancel_current():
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
        await message.answer(f"🚫 {exc}")
        return
    await message.answer(f"🧹 temp очищен: освобождено {freed:.1f} МБ.")


# ------------------------------------------------------------------ ссылка
@router.message(F.text.regexp(URL_RE))
async def on_url(message: Message, worker: Worker, bot_cfg: BotConfig, sysinfo) -> None:
    url = URL_RE.search(message.text).group(0)
    settings = load_last_settings()
    if "twitch.tv" in url:
        settings["source_mode"] = "stream"
    settings["_banners_dir"] = str(bot_cfg.banners_dir)
    banners = list_banners(bot_cfg)
    fix_missing_banner(settings, bot_cfg.banners_dir, banners)
    d = Draft(src=url, settings=settings, banners=banners, presets=list_presets())
    DRAFTS[message.from_user.id] = d
    msg = await message.answer(card_text(d), reply_markup=kb.card_keyboard(settings))
    d.card_id = msg.message_id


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
        await status.edit_text(f"🔑 {exc}")
        return
    except Exception as exc:
        await status.edit_text(f"❌ Публикация не удалась: {exc}")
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
            await callback.message.answer(f"❌ Zernio недоступен: {exc}")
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


@router.message(F.text, ~F.text.regexp(URL_RE))
async def on_plain_text(message: Message, worker: Worker) -> None:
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
async def on_callback(callback: CallbackQuery, worker: Worker, bot_cfg: BotConfig,
                      sysinfo) -> None:
    data = callback.data or ""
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
