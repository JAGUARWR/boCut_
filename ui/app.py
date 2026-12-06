"""Интерфейс boCut на CustomTkinter (тёмная тема, левый сайдбар, вкладки).

Вся тяжёлая работа (скачивание, анализ, рендер) выполняется в отдельном потоке;
обмен с UI идёт через очередь сообщений, которую опрашивает after()-цикл.
"""
from __future__ import annotations

import json
import math
import os
import queue
import shutil
import subprocess
import sys
import threading
import tkinter as tk
import traceback
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from core import ai, hardware, paths, splitter, webcam_detect
from core.downloader import DownloadCancelled, detect_js_runtime, grab_frame
from core.pipeline import JobConfig, run_job
from core.processor import (
    BannerSettings,
    CancelledError,
    Renderer,
    SplitSettings,
    split_heights,
)
from core.transcriber import KARAOKE_ACCENTS, SUBTITLE_FONTS
from utils import env_file
from utils.system_check import CREATE_NO_WINDOW, PROJECT_ROOT, SystemCheckError, check_system

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

APP_NAME = "boCut"
TG_URL = "https://t.me/studio_bo"
GITHUB_URL = "https://github.com/JAGUARWR/boCut_"
ICON_PATH = PROJECT_ROOT / "assets" / "icon.ico"
DEMO_BANNER_PATH = PROJECT_ROOT / "assets" / "banners" / "demo_banner.png"
PRESETS_PATH = PROJECT_ROOT / "presets_webcams.json"

# Единая палитра дизайн-системы
BG_ROOT = "#0F1117"
BG_SIDEBAR = "#141722"
BG_CARD = "#1A1D27"
BG_INPUT = "#12151E"
BG_SUBTLE = "#232838"
BORDER_CARD = "#2A2F3F"
BORDER_INPUT = "#32384D"
ACCENT = "#7C3AED"
ACCENT_HOVER = "#8B5CF6"
ACCENT_SOFT = "#251C3D"
DANGER = "#991B1B"
DANGER_HOVER = "#B91C1C"
SUCCESS_TEXT = "#34D399"
WARN_TEXT = "#FBBF24"
ERROR_TEXT = "#F87171"
TEXT_PRIMARY = "#F3F4F6"
TEXT_SECONDARY = "#9CA3AF"
TEXT_MUTED = "#6B7280"

MODE_KEYS = {
    "Локально": "local",
    "Длительность": "duration",
    "Таймкоды": "timecodes",
    "По звуку": "loudness",
    "ИИ-хайлайты": "ai",
}
POSITION_KEYS = {"Сверху": "top", "По центру": "center", "Снизу": "bottom"}
KEY_MODES = {"Выкл": "off", "Зелёный фон": "green", "Чёрный фон": "black"}
BANNER_MODE_KEYS = {"Постоянный": "loop", "Вставка с озвучкой (10–20 с)": "timed"}
CROP_KEYS = {
    "Кроп": "center",
    "Блюр": "blur",
    "Умный кроп": "auto",
    "Сплит-вебка": "split",
}
LANG_KEYS = {"Авто": None, "Русский": "ru", "English": "en"}
SOURCE_KEYS = {"Видео / YouTube": "video", "Стрим (VOD)": "stream"}
SPLIT_ORDER_KEYS = {
    "Вебка сверху / Экран снизу": True,
    "Экран сверху / Вебка снизу": False,
}
SEP_COLORS = {"Белый": "white", "Чёрный": "black", "Жёлтый": "yellow", "Красный": "red"}
CORNER_PRESETS = {
    "Левый низ": (0.01, 0.66, 0.30, 0.33),
    "Правый низ": (0.69, 0.66, 0.30, 0.33),
    "Левый верх": (0.01, 0.01, 0.30, 0.33),
    "Правый верх": (0.69, 0.01, 0.30, 0.33),
}
STAGES = [
    ("download", "1. Загрузка"),
    ("speech", "2. Речь"),
    ("analyze", "3. Поиск моментов"),
    ("render", "4. Рендер"),
]
ACCENT_SWATCHES = {
    "Жёлтый": "#FFE24A",
    "Белый": "#FFFFFF",
    "Голубой": "#3DC8FF",
    "Зелёный": "#6BFF8C",
    "Розовый": "#FF5C8A",
    "Оранжевый": "#FF8A3D",
}


def _enable_clipboard(widget) -> None:
    """Ctrl+V/C/X/A по keycode и меню правой кнопки мыши на любой раскладке."""
    inner = getattr(widget, "_entry", None) or getattr(widget, "_textbox", None) or widget

    def on_ctrl(event):
        virtual = {86: "<<Paste>>", 67: "<<Copy>>", 88: "<<Cut>>", 65: "<<SelectAll>>"}.get(event.keycode)
        if virtual:
            inner.event_generate(virtual)
            return "break"
        return None

    inner.bind("<Control-KeyPress>", on_ctrl, add="+")

    menu = tk.Menu(inner, tearoff=0, bg=BG_CARD, fg=TEXT_PRIMARY,
                   activebackground=ACCENT, activeforeground="#FFFFFF")
    menu.add_command(label="Вставить", command=lambda: inner.event_generate("<<Paste>>"))
    menu.add_command(label="Копировать", command=lambda: inner.event_generate("<<Copy>>"))
    menu.add_command(label="Вырезать", command=lambda: inner.event_generate("<<Cut>>"))
    menu.add_command(label="Выделить всё", command=lambda: inner.event_generate("<<SelectAll>>"))

    def show_menu(event):
        menu.tk_popup(event.x_root, event.y_root)
        menu.grab_release()

    inner.bind("<Button-3>", show_menu, add="+")


def _stage_index_for(stage_text: str) -> int:
    text = (stage_text or "").lower()
    if "скачиван" in text or "фрагмент" in text or text.startswith("аудио:"):
        return 0
    if any(k in text for k in ("транскрибац", "реч", "whisper", "загрузка модели", "анализ аудио", "vad")):
        return 1
    if "рендер" in text:
        return 3
    if any(k in text for k in ("скоринг", "кандидат", "хайлайт", "субтитр", "веб")):
        return 2
    return -1


class App(ctk.CTk):
    def __init__(self) -> None:
        super().__init__(fg_color=BG_ROOT)
        self.title(f"{APP_NAME} — нарезка видео 9:16")
        self.geometry("1080x820")
        self.minsize(960, 640)
        if ICON_PATH.is_file():
            try:
                self.iconbitmap(str(ICON_PATH))
            except Exception:
                pass

        self._queue: queue.Queue = queue.Queue()
        self._cancel = threading.Event()
        self._renderer = Renderer()
        self._sysinfo = None
        self._bot_proc: subprocess.Popen | None = None
        self._bot_log = None
        self._active_tab = "cut"
        self._log_visible = False

        self._init_fonts()
        self._init_vars()
        self._build_ui()

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(100, self._poll_queue)
        self.after(1200, self._poll_bot_status)
        self._check_system()

    # -------------------------------------------------------------- инициализация
    def _init_fonts(self) -> None:
        self._f_brand = ctk.CTkFont(family="Segoe UI", size=22, weight="bold")
        self._f_title = ctk.CTkFont(family="Segoe UI", size=18, weight="bold")
        self._f_card = ctk.CTkFont(family="Segoe UI", size=14, weight="bold")
        self._f_body = ctk.CTkFont(family="Segoe UI", size=13)
        self._f_small = ctk.CTkFont(family="Segoe UI", size=11)
        self._f_btn = ctk.CTkFont(family="Segoe UI", size=13, weight="bold")
        self._f_mono = ctk.CTkFont(family="Consolas", size=12)

    def _init_vars(self) -> None:
        env_map = env_file.load_env_map()
        ai_cfg = ai.load_config()

        # Источник и нарезка
        self.source_var = ctk.StringVar(value="Видео / YouTube")
        self.src_var = ctk.StringVar()
        self.mode_var = ctk.StringVar(value="Локально")
        self.dur_var = ctk.StringVar(value="45")
        self.ai_count_var = ctk.StringVar(value="5")
        self.hybrid_var = ctk.BooleanVar(value=True)

        # Формат и сплит
        self.crop_var = ctk.StringVar(value="Блюр")
        self.split_region = list(CORNER_PRESETS["Правый низ"])
        self._webcam_presets = self._load_presets()
        self.split_order_var = ctk.StringVar(value="Вебка сверху / Экран снизу")
        self.preset_var = ctk.StringVar(value="(не выбран)")
        self.preset_name_var = ctk.StringVar()
        self.split_sep_var = ctk.BooleanVar(value=False)
        self.split_sep_color_var = ctk.StringVar(value="Белый")

        # Баннер и стиль
        self.banner_var = ctk.StringVar()
        self.pos_var = ctk.StringVar(value="Сверху")
        self.offset_var = ctk.StringVar(value="320")
        self.key_var = ctk.StringVar(value="Выкл")
        self.banner_mode_var = ctk.StringVar(value="Постоянный")

        # Субтитры
        self.subs_var = ctk.BooleanVar(value=True)
        self.sub_model_var = ctk.StringVar(value="small")
        self.sub_lang_var = ctk.StringVar(value="Авто")
        self.sub_ai_var = ctk.StringVar(value="Выкл")
        self.sub_glossary_var = ctk.StringVar()
        self.sub_style_var = ctk.StringVar(value="Караоке")
        self.sub_font_var = ctk.StringVar(value=SUBTITLE_FONTS[0])
        self.sub_accent_var = ctk.StringVar(value="Жёлтый")
        self.sub_caps_var = ctk.BooleanVar(value=True)

        # Настройки (.env)
        self._has_local_cfg_key = bool(
            not env_map.get("DASHSCOPE_API_KEY") and ai.has_key(ai_cfg)
        )
        self.ai_key_var = ctk.StringVar(value=env_map.get("DASHSCOPE_API_KEY", ""))
        self.ai_base_var = ctk.StringVar(
            value=env_map.get("DASHSCOPE_BASE_URL", "")
        )
        model_val = env_map.get("DASHSCOPE_MODEL") or ai_cfg.get("model") or ai.DEFAULT_MODEL
        if model_val not in ai.MODEL_CHOICES:
            model_val = ai.MODEL_CHOICES[0]
        self.ai_model_var = ctk.StringVar(value=model_val)
        vl_val = env_map.get("DASHSCOPE_VL_MODEL") or ai_cfg.get("vl_model") or ai.DEFAULT_VL_MODEL
        if vl_val not in ai.VL_MODEL_CHOICES:
            vl_val = ai.DEFAULT_VL_MODEL
        self.ai_vl_model_var = ctk.StringVar(value=vl_val)

        self.tg_token_var = ctk.StringVar(value=env_map.get("TG_BOT_TOKEN", ""))
        self.tg_users_var = ctk.StringVar(value=env_map.get("TG_ALLOWED_USER_IDS", ""))
        self.storage_root_var = ctk.StringVar(value=env_map.get("STORAGE_ROOT", ""))
        self.out_var = ctk.StringVar(value=str(paths.OUTPUT_DIR))

        browser_choices = ["Выкл", "firefox", "edge", "chrome", "brave", "opera"]
        raw_browser = (env_map.get("YTDLP_COOKIES_BROWSER") or "").strip().lower()
        self.ytdlp_browser_var = ctk.StringVar(
            value=raw_browser if raw_browser in browser_choices else "Выкл"
        )
        self.ytdlp_cookies_var = ctk.StringVar(value=env_map.get("YTDLP_COOKIES_FILE", ""))
        raw_perf = hardware.normalize_performance_mode(env_map.get("PERFORMANCE_MODE"))
        self.perf_mode_var = ctk.StringVar(
            value=hardware.PERFORMANCE_MODE_LABELS.get(raw_perf, "Авто")
        )
        self.perf_summary_var = ctk.StringVar(value="")

        # Статусные переменные
        self.hw_badge_var = ctk.StringVar(value="Проверка системы…")
        self.status_var = ctk.StringVar(value="Готов к работе")
        self.ai_status_var = ctk.StringVar()
        self.bot_status_var = ctk.StringVar(value="Остановлен")
        self.ffmpeg_status_var = ctk.StringVar(value="Проверка…")
        self.nvenc_status_var = ctk.StringVar(value="Проверка…")
        self.zernio_status_var = ctk.StringVar(value="Проверка…")
        self.ytdlp_js_var = ctk.StringVar(value="Проверка…")
        self.ytdlp_ver_var = ctk.StringVar(value="")
        self.summary_format_var = ctk.StringVar()
        self.summary_subs_var = ctk.StringVar()
        self.summary_banner_var = ctk.StringVar()

    # ------------------------------------------------------------ хелперы UI
    def _card(self, parent, **kwargs) -> ctk.CTkFrame:
        return ctk.CTkFrame(
            parent,
            fg_color=BG_CARD,
            border_width=1,
            border_color=BORDER_CARD,
            corner_radius=12,
            **kwargs,
        )

    def _entry(self, parent, textvariable, placeholder: str = "", show: str = "", width: int | None = None) -> ctk.CTkEntry:
        kw = {
            "textvariable": textvariable,
            "placeholder_text": placeholder,
            "fg_color": BG_INPUT,
            "border_color": BORDER_INPUT,
            "border_width": 1,
            "corner_radius": 8,
            "height": 34,
            "font": self._f_body,
        }
        if show:
            kw["show"] = show
        if width is not None:
            kw["width"] = width
        widget = ctk.CTkEntry(parent, **kw)
        _enable_clipboard(widget)
        return widget

    def _option_menu(self, parent, values: list[str], variable: ctk.StringVar,
                     command=None, width: int = 180) -> ctk.CTkOptionMenu:
        return ctk.CTkOptionMenu(
            parent,
            values=values,
            variable=variable,
            command=command,
            width=width,
            height=32,
            corner_radius=8,
            fg_color=BG_SUBTLE,
            button_color="#2D3348",
            button_hover_color=ACCENT,
            dropdown_fg_color=BG_CARD,
            dropdown_hover_color=ACCENT,
            font=self._f_body,
        )

    def _segmented(self, parent, values: list[str], variable: ctk.StringVar,
                   command=None) -> ctk.CTkSegmentedButton:
        return ctk.CTkSegmentedButton(
            parent,
            values=values,
            variable=variable,
            command=command,
            fg_color=BG_INPUT,
            selected_color=ACCENT,
            selected_hover_color=ACCENT_HOVER,
            unselected_color=BG_INPUT,
            unselected_hover_color=BG_SUBTLE,
            corner_radius=8,
            height=34,
            font=self._f_body,
        )

    def _sec_btn(self, parent, text: str, command, width: int = 100) -> ctk.CTkButton:
        return ctk.CTkButton(
            parent,
            text=text,
            command=command,
            width=width,
            height=34,
            corner_radius=8,
            fg_color=BG_SUBTLE,
            hover_color="#31384E",
            border_width=1,
            border_color=BORDER_INPUT,
            font=self._f_body,
        )

    def _accent_btn(self, parent, text: str, command, width: int = 160, height: int = 38) -> ctk.CTkButton:
        return ctk.CTkButton(
            parent,
            text=text,
            command=command,
            width=width,
            height=height,
            corner_radius=10,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            font=self._f_btn,
        )

    # ------------------------------------------------------------- каркас окна
    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=0)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self._build_sidebar()

        right = ctk.CTkFrame(self, fg_color=BG_ROOT, corner_radius=0)
        right.grid(row=0, column=1, sticky="nsew")
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(1, weight=1)

        self._build_header(right)

        self._content_host = ctk.CTkFrame(right, fg_color=BG_ROOT, corner_radius=0)
        self._content_host.grid(row=1, column=0, sticky="nsew", padx=18, pady=(6, 10))
        self._content_host.grid_columnconfigure(0, weight=1)
        self._content_host.grid_rowconfigure(0, weight=1)

        self._pages: dict[str, ctk.CTkScrollableFrame] = {}
        for key in ("cut", "style", "settings"):
            page = ctk.CTkScrollableFrame(
                self._content_host,
                fg_color=BG_ROOT,
                scrollbar_button_color=BG_SUBTLE,
                scrollbar_button_hover_color=ACCENT,
            )
            page.grid(row=0, column=0, sticky="nsew")
            page.grid_columnconfigure(0, weight=1)
            page.grid_remove()
            self._pages[key] = page

        self._build_tab_cut(self._pages["cut"])
        self._build_tab_style(self._pages["style"])
        self._build_tab_settings(self._pages["settings"])
        self._build_footer(right)

        self._select_tab("cut")
        self._refresh_summaries()
        self._update_ai_status()
        self._refresh_env_statuses()

    def _build_sidebar(self) -> None:
        sb = ctk.CTkFrame(
            self,
            width=216,
            fg_color=BG_SIDEBAR,
            border_width=1,
            border_color=BORDER_CARD,
            corner_radius=0,
        )
        sb.grid(row=0, column=0, sticky="nsw")
        sb.grid_propagate(False)
        sb.grid_columnconfigure(0, weight=1)
        sb.grid_rowconfigure(5, weight=1)

        # Логотип / бренд
        brand = ctk.CTkFrame(sb, fg_color="transparent")
        brand.grid(row=0, column=0, sticky="ew", padx=16, pady=(20, 18))
        badge = ctk.CTkFrame(brand, fg_color=ACCENT, width=34, height=34, corner_radius=9)
        badge.grid(row=0, column=0, rowspan=2, padx=(0, 10))
        badge.grid_propagate(False)
        ctk.CTkLabel(badge, text="▶", font=ctk.CTkFont(size=15, weight="bold"),
                     text_color="#FFFFFF").place(relx=0.52, rely=0.5, anchor="center")
        ctk.CTkLabel(brand, text=APP_NAME, font=self._f_brand, text_color=TEXT_PRIMARY).grid(
            row=0, column=1, sticky="w"
        )
        ctk.CTkLabel(brand, text="Reels · Shorts · TikTok", font=self._f_small,
                     text_color=TEXT_SECONDARY).grid(row=1, column=1, sticky="w")

        # Кнопки навигации
        self._nav_buttons: dict[str, ctk.CTkButton] = {}
        nav_items = [
            ("cut", "🎬  Нарезка"),
            ("style", "🎨  Баннер и стиль"),
            ("settings", "⚙️  Настройки"),
        ]
        for row_idx, (key, label) in enumerate(nav_items, start=1):
            btn = ctk.CTkButton(
                sb,
                text=label,
                anchor="w",
                height=42,
                corner_radius=10,
                fg_color="transparent",
                hover_color=BG_SUBTLE,
                text_color=TEXT_PRIMARY,
                font=self._f_btn,
                command=lambda k=key: self._select_tab(k),
            )
            btn.grid(row=row_idx, column=0, sticky="ew", padx=12, pady=4)
            self._nav_buttons[key] = btn

        # Нижняя карточка статуса в сайдбаре
        info = self._card(sb)
        info.grid(row=6, column=0, sticky="ew", padx=12, pady=(0, 14))
        info.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(info, text="Режим работы", font=self._f_small,
                     text_color=TEXT_MUTED).grid(row=0, column=0, sticky="w", padx=12, pady=(10, 2))
        self._sb_ai_pill = ctk.CTkLabel(
            info, text="Локальный (без API)", font=self._f_small, text_color=SUCCESS_TEXT
        )
        self._sb_ai_pill.grid(row=1, column=0, sticky="w", padx=12)
        ctk.CTkLabel(info, text="Telegram-бот", font=self._f_small,
                     text_color=TEXT_MUTED).grid(row=2, column=0, sticky="w", padx=12, pady=(8, 2))
        self._sb_bot_lbl = ctk.CTkLabel(
            info, textvariable=self.bot_status_var, font=self._f_small, text_color=TEXT_SECONDARY
        )
        self._sb_bot_lbl.grid(row=3, column=0, sticky="w", padx=12, pady=(0, 10))

    def _build_header(self, parent) -> None:
        hdr = ctk.CTkFrame(parent, fg_color="transparent")
        hdr.grid(row=0, column=0, sticky="ew", padx=18, pady=(14, 4))
        hdr.grid_columnconfigure(0, weight=1)

        self._page_title_var = ctk.StringVar(value="Нарезка видео")
        ctk.CTkLabel(hdr, textvariable=self._page_title_var, font=self._f_title,
                     text_color=TEXT_PRIMARY).grid(row=0, column=0, sticky="w")

        self._hw_badge = ctk.CTkLabel(
            hdr,
            textvariable=self.hw_badge_var,
            fg_color=ACCENT_SOFT,
            text_color="#DDD6FE",
            corner_radius=8,
            padx=12,
            pady=5,
            font=self._f_small,
        )
        self._hw_badge.grid(row=0, column=1, sticky="e")

    def _build_footer(self, parent) -> None:
        foot = ctk.CTkFrame(parent, fg_color=BG_SIDEBAR, height=34, corner_radius=0,
                            border_width=1, border_color=BORDER_CARD)
        foot.grid(row=2, column=0, sticky="ew")
        foot.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            foot,
            text=f"{APP_NAME} · Автонарезка 9:16",
            font=self._f_small,
            text_color=TEXT_MUTED,
        ).grid(row=0, column=0, padx=16, pady=6, sticky="w")

        links = ctk.CTkFrame(foot, fg_color="transparent")
        links.grid(row=0, column=2, padx=14, pady=4, sticky="e")
        for idx, (label, url) in enumerate((("Telegram", TG_URL), ("GitHub", GITHUB_URL))):
            btn = ctk.CTkButton(
                links,
                text=label,
                width=70,
                height=24,
                corner_radius=6,
                fg_color="transparent",
                hover_color=BG_SUBTLE,
                text_color="#C4B5FD",
                font=self._f_small,
                command=lambda u=url: webbrowser.open(u),
            )
            btn.grid(row=0, column=idx, padx=3)

    def _select_tab(self, key: str) -> None:
        self._active_tab = key
        titles = {
            "cut": "Нарезка видео",
            "style": "Баннер и стиль субтитров",
            "settings": "Настройки и окружение",
        }
        self._page_title_var.set(titles.get(key, APP_NAME))
        for k, page in self._pages.items():
            if k == key:
                page.grid()
            else:
                page.grid_remove()
        for k, btn in self._nav_buttons.items():
            if k == key:
                btn.configure(fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="#FFFFFF")
            else:
                btn.configure(fg_color="transparent", hover_color=BG_SUBTLE, text_color=TEXT_PRIMARY)
        if key == "cut":
            self._refresh_summaries()

    # ---------------------------------------------------- вкладка 1: Нарезка
    def _build_tab_cut(self, parent) -> None:
        pad = {"padx": 4, "pady": (0, 10)}

        # 1. Источник
        src_card = self._card(parent)
        src_card.grid(row=0, column=0, sticky="ew", **pad)
        src_card.grid_columnconfigure(0, weight=1)

        src_top = ctk.CTkFrame(src_card, fg_color="transparent")
        src_top.grid(row=0, column=0, columnspan=2, sticky="ew", padx=14, pady=(12, 8))
        src_top.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(src_top, text="Источник", font=self._f_card).grid(row=0, column=0, sticky="w")
        self._segmented(
            src_top, list(SOURCE_KEYS), self.source_var,
            command=lambda _v: self._on_source_mode_change(),
        ).grid(row=0, column=1, sticky="e")

        self.src_entry = self._entry(
            src_card, self.src_var,
            placeholder="Вставьте ссылку YouTube / Twitch или выберите файл (.mp4, .mkv, .mov)",
        )
        self.src_entry.grid(row=1, column=0, sticky="ew", padx=(14, 8), pady=(0, 8))
        self._sec_btn(src_card, "Обзор…", self._pick_source, width=96).grid(
            row=1, column=1, padx=(0, 14), pady=(0, 8)
        )

        self.src_hint = ctk.CTkLabel(
            src_card,
            text="Экономный режим VOD: сначала скачивается только аудио для поиска моментов, "
                 "затем видео фрагментами ±2 с вокруг выбранных клипов.",
            text_color=TEXT_SECONDARY,
            font=self._f_small,
            wraplength=650,
            justify="left",
        )
        self.src_hint.grid(row=2, column=0, columnspan=2, sticky="w", padx=14, pady=(0, 10))
        self.src_hint.grid_remove()

        # 2. Режим нарезки и формат
        cfg_card = self._card(parent)
        cfg_card.grid(row=1, column=0, sticky="ew", **pad)
        cfg_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(cfg_card, text="Поиск моментов и формат 9:16", font=self._f_card).grid(
            row=0, column=0, columnspan=3, sticky="w", padx=14, pady=(12, 8)
        )
        self._segmented(
            cfg_card, list(MODE_KEYS), self.mode_var,
            command=lambda _v: self._on_mode_change(),
        ).grid(row=1, column=0, columnspan=3, sticky="w", padx=14, pady=(0, 10))

        self.dur_label = ctk.CTkLabel(cfg_card, text="Длина клипа, сек:", font=self._f_body)
        self.dur_label.grid(row=2, column=0, sticky="w", padx=14, pady=(0, 8))
        self.dur_entry = self._entry(cfg_card, self.dur_var, width=90)
        self.dur_entry.grid(row=2, column=1, sticky="w", pady=(0, 8))

        self.tc_text = ctk.CTkTextbox(
            cfg_card, height=74, fg_color=BG_INPUT, border_color=BORDER_INPUT,
            border_width=1, corner_radius=8, font=self._f_mono,
        )
        self.tc_text.grid(row=3, column=0, columnspan=3, sticky="ew", padx=14, pady=(0, 4))
        self.tc_text.insert("1.0", "00:01:10-00:01:55\n00:03:00-00:03:45")
        _enable_clipboard(self.tc_text)
        self.tc_hint = ctk.CTkLabel(
            cfg_card, text="По одному отрезку на строку: ЧЧ:ММ:СС-ЧЧ:ММ:СС",
            text_color=TEXT_MUTED, font=self._f_small,
        )
        self.tc_hint.grid(row=4, column=0, columnspan=3, sticky="w", padx=14, pady=(0, 8))

        self.ai_count_label = ctk.CTkLabel(cfg_card, text="Количество клипов:", font=self._f_body)
        self.ai_count_label.grid(row=5, column=0, sticky="w", padx=14, pady=(0, 8))
        self.ai_count_entry = self._entry(cfg_card, self.ai_count_var, width=80)
        self.ai_count_entry.grid(row=5, column=1, sticky="w", pady=(0, 8))

        self.hybrid_check = ctk.CTkCheckBox(
            cfg_card, text="Гибрид: локальный отбор кандидатов + ИИ-ранжирование",
            variable=self.hybrid_var, fg_color=ACCENT, hover_color=ACCENT_HOVER, font=self._f_body,
        )
        self.hybrid_check.grid(row=6, column=0, columnspan=3, sticky="w", padx=14, pady=(0, 8))
        self._on_mode_change()

        # Формат 9:16
        ctk.CTkLabel(cfg_card, text="Кадрирование 1080×1920:", font=self._f_body,
                     text_color=TEXT_SECONDARY).grid(row=7, column=0, columnspan=3, sticky="w", padx=14, pady=(4, 6))
        self._segmented(
            cfg_card, list(CROP_KEYS), self.crop_var,
            command=lambda _v: self._on_crop_change(),
        ).grid(row=8, column=0, columnspan=3, sticky="w", padx=14, pady=(0, 12))

        # Расширенная панель сплита (появляется только в режиме "Сплит")
        self.split_panel = ctk.CTkFrame(
            cfg_card, fg_color=BG_INPUT, border_width=1, border_color=BORDER_INPUT, corner_radius=10
        )
        self.split_panel.grid(row=9, column=0, columnspan=3, sticky="ew", padx=14, pady=(0, 12))
        self.split_panel.grid_columnconfigure(1, weight=1)
        self._build_split_controls(self.split_panel)
        self.split_panel.grid_remove()

        # 3. Компактные карточки быстрых опций (Субтитры + Баннер)
        quick_row = ctk.CTkFrame(parent, fg_color="transparent")
        quick_row.grid(row=2, column=0, sticky="ew", **pad)
        quick_row.grid_columnconfigure((0, 1), weight=1)

        # Карточка Субтитров
        sub_q = self._card(quick_row)
        sub_q.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        sub_q.grid_columnconfigure(1, weight=1)
        ctk.CTkCheckBox(
            sub_q, text="Субтитры (Whisper)", variable=self.subs_var,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, font=self._f_card,
            command=self._refresh_summaries,
        ).grid(row=0, column=0, columnspan=2, sticky="w", padx=14, pady=(12, 6))
        ctk.CTkLabel(sub_q, text="Модель / Язык:", font=self._f_small,
                     text_color=TEXT_SECONDARY).grid(row=1, column=0, sticky="w", padx=14)
        sub_opts = ctk.CTkFrame(sub_q, fg_color="transparent")
        sub_opts.grid(row=1, column=1, sticky="e", padx=14, pady=2)
        self._option_menu(
            sub_opts, ["tiny", "base", "small", "medium"], self.sub_model_var,
            command=lambda _v: self._refresh_summaries(), width=84,
        ).grid(row=0, column=0, padx=(0, 6))
        self._option_menu(
            sub_opts, list(LANG_KEYS), self.sub_lang_var, width=92
        ).grid(row=0, column=1)
        ctk.CTkLabel(
            sub_q, textvariable=self.summary_subs_var, font=self._f_small, text_color=TEXT_SECONDARY
        ).grid(row=2, column=0, sticky="w", padx=14, pady=(8, 12))
        self._sec_btn(sub_q, "Стиль →", lambda: self._select_tab("style"), width=80).grid(
            row=2, column=1, sticky="e", padx=14, pady=(8, 12)
        )

        # Карточка Баннера
        ban_q = self._card(quick_row)
        ban_q.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        ban_q.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(ban_q, text="Баннер (наложение)", font=self._f_card).grid(
            row=0, column=0, sticky="w", padx=14, pady=(12, 4)
        )
        ctk.CTkLabel(
            ban_q, textvariable=self.summary_banner_var, font=self._f_small,
            text_color=TEXT_SECONDARY, wraplength=260, justify="left",
        ).grid(row=1, column=0, columnspan=2, sticky="w", padx=14, pady=(0, 8))
        ban_btns = ctk.CTkFrame(ban_q, fg_color="transparent")
        ban_btns.grid(row=2, column=0, columnspan=2, sticky="ew", padx=14, pady=(0, 12))
        self._sec_btn(ban_btns, "Демо", self._use_demo_banner, width=76).pack(side="left", padx=(0, 6))
        self._sec_btn(ban_btns, "Настроить →", lambda: self._select_tab("style"), width=102).pack(side="left", padx=(0, 6))
        self._sec_btn(ban_btns, "Убрать", self._clear_banner, width=68).pack(side="right")

        # 4. Запуск и этапы прогресса
        run_card = self._card(parent)
        run_card.grid(row=3, column=0, sticky="ew", **pad)
        run_card.grid_columnconfigure(2, weight=1)

        self.start_btn = self._accent_btn(run_card, "▶  Начать нарезку", self._start, width=190, height=42)
        self.start_btn.grid(row=0, column=0, padx=(14, 8), pady=(14, 10))
        self.cancel_btn = ctk.CTkButton(
            run_card, text="Отмена", width=96, height=42, corner_radius=10,
            fg_color=DANGER, hover_color=DANGER_HOVER, state="disabled",
            font=self._f_btn, command=self._cancel_work,
        )
        self.cancel_btn.grid(row=0, column=1, pady=(14, 10))
        ctk.CTkLabel(
            run_card, textvariable=self.status_var, font=self._f_body,
            text_color=TEXT_PRIMARY, anchor="w",
        ).grid(row=0, column=2, sticky="ew", padx=14, pady=(14, 10))

        # Этапы: Загрузка -> Речь -> Поиск моментов -> Рендер
        stepper = ctk.CTkFrame(run_card, fg_color="transparent")
        stepper.grid(row=1, column=0, columnspan=3, sticky="ew", padx=14, pady=(0, 8))
        stepper.grid_columnconfigure((0, 1, 2, 3), weight=1)
        self._stage_pills: list[ctk.CTkLabel] = []
        for idx, (_key, title) in enumerate(STAGES):
            lbl = ctk.CTkLabel(
                stepper,
                text=title,
                fg_color=BG_INPUT,
                text_color=TEXT_MUTED,
                corner_radius=8,
                height=28,
                font=self._f_small,
            )
            lbl.grid(row=0, column=idx, sticky="ew", padx=(0 if idx == 0 else 4, 0))
            self._stage_pills.append(lbl)

        self.progress = ctk.CTkProgressBar(
            run_card, height=10, corner_radius=5, fg_color=BG_INPUT, progress_color=ACCENT
        )
        self.progress.set(0)
        self.progress.grid(row=2, column=0, columnspan=3, sticky="ew", padx=14, pady=(0, 14))

        # 5. Готовые клипы
        self.clips_card = self._card(parent)
        self.clips_card.grid(row=4, column=0, sticky="ew", **pad)
        self.clips_card.grid_columnconfigure(0, weight=1)
        clips_hdr = ctk.CTkFrame(self.clips_card, fg_color="transparent")
        clips_hdr.grid(row=0, column=0, sticky="ew", padx=14, pady=(10, 6))
        clips_hdr.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(clips_hdr, text="Готовые клипы", font=self._f_card).grid(row=0, column=0, sticky="w")
        self._log_toggle_btn = self._sec_btn(clips_hdr, "Показать лог", self._toggle_log, width=116)
        self._log_toggle_btn.grid(row=0, column=1, sticky="e")

        self.clips_list = ctk.CTkFrame(self.clips_card, fg_color="transparent")
        self.clips_list.grid(row=1, column=0, sticky="ew", padx=10, pady=(0, 10))
        self.clips_list.grid_columnconfigure(0, weight=1)
        self._clips_placeholder = ctk.CTkLabel(
            self.clips_list,
            text="Здесь появятся готовые вертикальные клипы 1080×1920.",
            text_color=TEXT_MUTED,
            font=self._f_small,
        )
        self._clips_placeholder.grid(row=0, column=0, sticky="w", padx=4, pady=4)

        # 6. Лог (скрыт по умолчанию для чистого вида; открывается кнопкой)
        self.log_box = ctk.CTkTextbox(
            parent, state="disabled", height=140,
            fg_color=BG_INPUT, border_color=BORDER_CARD, border_width=1,
            corner_radius=10, font=self._f_mono,
        )
        _enable_clipboard(self.log_box)
        self.log_box.grid(row=5, column=0, sticky="ew", **pad)
        self.log_box.grid_remove()

    def _build_split_controls(self, box: ctk.CTkFrame) -> None:
        ctk.CTkLabel(box, text="Расположение:", font=self._f_body).grid(
            row=0, column=0, sticky="w", padx=12, pady=(10, 6)
        )
        self._option_menu(box, list(SPLIT_ORDER_KEYS), self.split_order_var, width=250).grid(
            row=0, column=1, columnspan=2, sticky="w", pady=(10, 6)
        )

        ctk.CTkLabel(box, text="Доля вебки по высоте:", font=self._f_body).grid(
            row=1, column=0, sticky="w", padx=12, pady=4
        )
        self.split_pct_slider = ctk.CTkSlider(
            box, from_=25, to=50, number_of_steps=25, button_color=ACCENT,
            button_hover_color=ACCENT_HOVER, progress_color=ACCENT, command=self._on_split_pct,
        )
        self.split_pct_slider.set(35)
        self.split_pct_slider.grid(row=1, column=1, sticky="ew", pady=4)
        self.split_pct_label = ctk.CTkLabel(box, text="35%", font=self._f_small, text_color=TEXT_SECONDARY)
        self.split_pct_label.grid(row=1, column=2, sticky="w", padx=(8, 12), pady=4)

        btns = ctk.CTkFrame(box, fg_color="transparent")
        btns.grid(row=2, column=0, columnspan=3, sticky="ew", padx=12, pady=6)
        self._accent_btn(btns, "Выделить вебку на кадре", self._open_webcam_picker, width=190, height=32).pack(
            side="left", padx=(0, 8)
        )
        self._sec_btn(btns, "Авто-вебка", self._auto_webcam, width=130).pack(side="left", padx=(0, 10))
        self.split_region_label = ctk.CTkLabel(
            btns, text=self._region_text(), font=self._f_small, text_color=TEXT_SECONDARY
        )
        self.split_region_label.pack(side="left")

        corners = ctk.CTkFrame(box, fg_color="transparent")
        corners.grid(row=3, column=0, columnspan=3, sticky="w", padx=12, pady=4)
        for name in CORNER_PRESETS:
            self._sec_btn(corners, name, lambda n=name: self._corner_preset(n), width=102).pack(
                side="left", padx=(0, 6)
            )

        presets_row = ctk.CTkFrame(box, fg_color="transparent")
        presets_row.grid(row=4, column=0, columnspan=3, sticky="w", padx=12, pady=6)
        ctk.CTkLabel(presets_row, text="Пресет:", font=self._f_body).pack(side="left", padx=(0, 8))
        self.preset_menu = self._option_menu(
            presets_row, ["(не выбран)"] + sorted(self._webcam_presets),
            self.preset_var, command=self._load_preset, width=165,
        )
        self.preset_menu.pack(side="left", padx=(0, 8))
        self._entry(presets_row, self.preset_name_var, placeholder="Имя стримера", width=150).pack(
            side="left", padx=(0, 6)
        )
        self._sec_btn(presets_row, "Сохранить", self._save_preset, width=96).pack(side="left")

        sep_row = ctk.CTkFrame(box, fg_color="transparent")
        sep_row.grid(row=5, column=0, columnspan=3, sticky="w", padx=12, pady=(4, 10))
        ctk.CTkCheckBox(
            sep_row, text="Линия-разделитель на стыке", variable=self.split_sep_var,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, font=self._f_body,
        ).pack(side="left", padx=(0, 12))
        self._option_menu(sep_row, list(SEP_COLORS), self.split_sep_color_var, width=116).pack(side="left")
        self._on_split_pct(35)

    # --------------------------------------------- вкладка 2: Баннер и стиль
    def _build_tab_style(self, parent) -> None:
        pad = {"padx": 4, "pady": (0, 12)}

        # 1. Баннер
        ban_card = self._card(parent)
        ban_card.grid(row=0, column=0, sticky="ew", **pad)
        ban_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(ban_card, text="Рекламный / брендовый баннер", font=self._f_card).grid(
            row=0, column=0, columnspan=4, sticky="w", padx=14, pady=(12, 8)
        )

        self.banner_entry = self._entry(
            ban_card, self.banner_var,
            placeholder="PNG, GIF, WEBM или MP4 (оставьте пустым, чтобы не накладывать)",
        )
        self.banner_entry.grid(row=1, column=0, columnspan=2, sticky="ew", padx=(14, 8), pady=(0, 10))
        self._sec_btn(ban_card, "Обзор…", self._pick_banner, width=90).grid(
            row=1, column=2, padx=(0, 6), pady=(0, 10)
        )
        btn_pair = ctk.CTkFrame(ban_card, fg_color="transparent")
        btn_pair.grid(row=1, column=3, padx=(0, 14), pady=(0, 10))
        self._sec_btn(btn_pair, "Демо-баннер", self._use_demo_banner, width=106).pack(side="left", padx=(0, 6))
        self._sec_btn(btn_pair, "Убрать", self._clear_banner, width=74).pack(side="left")

        ctk.CTkLabel(ban_card, text="Режим показа:", font=self._f_body).grid(
            row=2, column=0, sticky="w", padx=14, pady=6
        )
        self._segmented(
            ban_card, list(BANNER_MODE_KEYS), self.banner_mode_var,
            command=lambda _v: self._refresh_summaries(),
        ).grid(row=2, column=1, columnspan=3, sticky="w", pady=6)

        ctk.CTkLabel(ban_card, text="Позиция:", font=self._f_body).grid(
            row=3, column=0, sticky="w", padx=14, pady=6
        )
        pos_row = ctk.CTkFrame(ban_card, fg_color="transparent")
        pos_row.grid(row=3, column=1, columnspan=3, sticky="w", pady=6)
        self._option_menu(
            pos_row, list(POSITION_KEYS), self.pos_var,
            command=lambda _v: self._refresh_summaries(), width=150,
        ).pack(side="left", padx=(0, 18))
        ctk.CTkLabel(pos_row, text="Отступ Y, px:", font=self._f_body).pack(side="left", padx=(0, 8))
        self.offset_entry = self._entry(pos_row, self.offset_var, width=84)
        self.offset_entry.pack(side="left")

        ctk.CTkLabel(ban_card, text="Удаление фона:", font=self._f_body).grid(
            row=4, column=0, sticky="w", padx=14, pady=6
        )
        self._option_menu(ban_card, list(KEY_MODES), self.key_var, width=150).grid(
            row=4, column=1, sticky="w", pady=6
        )

        ctk.CTkLabel(ban_card, text="Масштаб (% ширины):", font=self._f_body).grid(
            row=5, column=0, sticky="w", padx=14, pady=6
        )
        self.scale_slider = ctk.CTkSlider(
            ban_card, from_=10, to=100, number_of_steps=90,
            button_color=ACCENT, button_hover_color=ACCENT_HOVER, progress_color=ACCENT,
            command=self._on_scale,
        )
        self.scale_slider.set(60)
        self.scale_slider.grid(row=5, column=1, sticky="ew", pady=6)
        self.scale_label = ctk.CTkLabel(ban_card, text="60%", font=self._f_body, text_color=TEXT_SECONDARY)
        self.scale_label.grid(row=5, column=2, sticky="w", padx=10, pady=6)

        ctk.CTkLabel(ban_card, text="Приглушение фона (вставка):", font=self._f_body).grid(
            row=6, column=0, sticky="w", padx=14, pady=(6, 14)
        )
        self.duck_slider = ctk.CTkSlider(
            ban_card, from_=0, to=100, number_of_steps=100,
            button_color=ACCENT, button_hover_color=ACCENT_HOVER, progress_color=ACCENT,
            command=self._on_duck,
        )
        self.duck_slider.set(20)
        self.duck_slider.grid(row=6, column=1, sticky="ew", pady=(6, 14))
        self.duck_label = ctk.CTkLabel(ban_card, text="20%", font=self._f_body, text_color=TEXT_SECONDARY)
        self.duck_label.grid(row=6, column=2, sticky="w", padx=10, pady=(6, 14))

        # 2. Стиль субтитров
        sub_card = self._card(parent)
        sub_card.grid(row=1, column=0, sticky="ew", **pad)
        sub_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(sub_card, text="Стиль субтитров и караоке", font=self._f_card).grid(
            row=0, column=0, columnspan=4, sticky="w", padx=14, pady=(12, 8)
        )

        ctk.CTkLabel(sub_card, text="Оформление:", font=self._f_body).grid(
            row=1, column=0, sticky="w", padx=14, pady=6
        )
        self._segmented(
            sub_card, ["Караоке", "Фразы"], self.sub_style_var,
            command=lambda _v: self._refresh_summaries(),
        ).grid(row=1, column=1, sticky="w", pady=6)

        ctk.CTkLabel(sub_card, text="Шрифт:", font=self._f_body).grid(
            row=2, column=0, sticky="w", padx=14, pady=6
        )
        font_row = ctk.CTkFrame(sub_card, fg_color="transparent")
        font_row.grid(row=2, column=1, columnspan=3, sticky="w", pady=6)
        self._option_menu(
            font_row, SUBTITLE_FONTS, self.sub_font_var,
            command=lambda _v: self._refresh_summaries(), width=210,
        ).pack(side="left", padx=(0, 18))

        ctk.CTkLabel(font_row, text="Цвет подсветки:", font=self._f_body).pack(side="left", padx=(0, 8))
        self._accent_swatch = ctk.CTkFrame(
            font_row, width=18, height=18, corner_radius=5,
            fg_color=ACCENT_SWATCHES.get(self.sub_accent_var.get(), "#FFE24A"),
            border_width=1, border_color=BORDER_INPUT,
        )
        self._accent_swatch.pack(side="left", padx=(0, 6))
        self._option_menu(
            font_row, list(KARAOKE_ACCENTS), self.sub_accent_var,
            command=self._on_accent_change, width=130,
        ).pack(side="left")

        ctk.CTkCheckBox(
            sub_card, text="КАПС (переводить текст караоке в верхний регистр)",
            variable=self.sub_caps_var, fg_color=ACCENT, hover_color=ACCENT_HOVER, font=self._f_body,
        ).grid(row=3, column=0, columnspan=4, sticky="w", padx=14, pady=8)

        ctk.CTkLabel(sub_card, text="ИИ-правка текста:", font=self._f_body).grid(
            row=4, column=0, sticky="w", padx=14, pady=6
        )
        self._option_menu(
            sub_card, ["Выкл", "Улучшение стиля", "Коррекция ошибок"],
            self.sub_ai_var, width=210,
        ).grid(row=4, column=1, sticky="w", pady=6)

        ctk.CTkLabel(sub_card, text="Глоссарий терминов:", font=self._f_body).grid(
            row=5, column=0, sticky="w", padx=14, pady=(6, 14)
        )
        self.sub_glossary_entry = self._entry(
            sub_card, self.sub_glossary_var,
            placeholder="Имена, бренды, игровые термины через запятую (необязательно)",
        )
        self.sub_glossary_entry.grid(row=5, column=1, columnspan=3, sticky="ew", padx=(0, 14), pady=(6, 14))

    # ---------------------------------------------- вкладка 3: Настройки
    def _build_tab_settings(self, parent) -> None:
        pad = {"padx": 4, "pady": (0, 12)}

        # 1. Статус компонентов
        env_card = self._card(parent)
        env_card.grid(row=0, column=0, sticky="ew", **pad)
        env_card.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(env_card, text="Компоненты системы", font=self._f_card).grid(
            row=0, column=0, sticky="w", padx=14, pady=(12, 8)
        )
        self._sec_btn(env_card, "Проверить снова", self._recheck_all, width=140).grid(
            row=0, column=2, sticky="e", padx=14, pady=(12, 8)
        )
        for r_idx, (label, var) in enumerate((
            ("FFmpeg / ffprobe:", self.ffmpeg_status_var),
            ("Ускорение / энкодер:", self.nvenc_status_var),
            ("Zernio CLI (автопостинг):", self.zernio_status_var),
        ), start=1):
            ctk.CTkLabel(env_card, text=label, font=self._f_body, text_color=TEXT_SECONDARY).grid(
                row=r_idx, column=0, sticky="w", padx=14, pady=2
            )
            ctk.CTkLabel(env_card, textvariable=var, font=self._f_body, text_color=TEXT_PRIMARY).grid(
                row=r_idx, column=1, columnspan=2, sticky="w", padx=8, pady=2
            )

        ctk.CTkLabel(env_card, text="Режим нагрузки (ПК):", font=self._f_body, text_color=TEXT_SECONDARY).grid(
            row=4, column=0, sticky="w", padx=14, pady=(4, 10)
        )
        self._option_menu(
            env_card,
            list(hardware.PERFORMANCE_MODE_LABELS.values()),
            self.perf_mode_var,
            command=lambda _v: self._check_system(force_refresh=False),
            width=240,
        ).grid(row=4, column=1, sticky="w", padx=8, pady=(4, 10))
        ctk.CTkLabel(env_card, textvariable=self.perf_summary_var, font=self._f_small, text_color=TEXT_SECONDARY).grid(
            row=4, column=2, sticky="w", padx=(4, 14), pady=(4, 10)
        )

        # 2. Qwen API (опционально)
        ai_card = self._card(parent)
        ai_card.grid(row=1, column=0, sticky="ew", **pad)
        ai_card.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(ai_card, text="Qwen API (необязательно)", font=self._f_card).grid(
            row=0, column=0, columnspan=3, sticky="w", padx=14, pady=(12, 4)
        )
        ctk.CTkLabel(
            ai_card,
            text="Без ключа boCut работает локально (Whisper + локальный скоринг). "
                 "Ключ нужен только для ИИ-хайлайтов, автопоиска вебки и ИИ-коррекции субтитров.",
            text_color=TEXT_SECONDARY, font=self._f_small, wraplength=640, justify="left",
        ).grid(row=1, column=0, columnspan=3, sticky="w", padx=14, pady=(0, 8))

        ctk.CTkLabel(ai_card, text="API-ключ (.env):", font=self._f_body).grid(
            row=2, column=0, sticky="w", padx=14, pady=6
        )
        key_ph = ("Задан в config.local.json (или введите новый для .env)"
                  if self._has_local_cfg_key else "sk-… (DASHSCOPE_API_KEY)")
        self.ai_key_entry = self._entry(ai_card, self.ai_key_var, placeholder=key_ph, show="*")
        self.ai_key_entry.grid(row=2, column=1, sticky="ew", pady=6)
        self._ai_eye_btn = self._sec_btn(
            ai_card, "Показать", lambda: self._toggle_secret(self.ai_key_entry, self._ai_eye_btn), width=92
        )
        self._ai_eye_btn.grid(row=2, column=2, padx=(8, 14), pady=6)

        ctk.CTkLabel(ai_card, text="Base URL:", font=self._f_body).grid(
            row=3, column=0, sticky="w", padx=14, pady=6
        )
        self.ai_base_entry = self._entry(
            ai_card, self.ai_base_var, placeholder="Пусто = стандартный эндпоинт для выбранного ключа"
        )
        self.ai_base_entry.grid(row=3, column=1, columnspan=2, sticky="ew", padx=(0, 14), pady=6)

        models_row = ctk.CTkFrame(ai_card, fg_color="transparent")
        models_row.grid(row=4, column=0, columnspan=3, sticky="w", padx=14, pady=6)
        ctk.CTkLabel(models_row, text="Модель:", font=self._f_body).pack(side="left", padx=(0, 8))
        self._option_menu(models_row, ai.MODEL_CHOICES, self.ai_model_var, width=190).pack(
            side="left", padx=(0, 20)
        )
        ctk.CTkLabel(models_row, text="VL-модель (вебка):", font=self._f_body).pack(side="left", padx=(0, 8))
        self._option_menu(models_row, ai.VL_MODEL_CHOICES, self.ai_vl_model_var, width=180).pack(side="left")

        ctk.CTkLabel(ai_card, textvariable=self.ai_status_var, font=self._f_small,
                     text_color=TEXT_SECONDARY).grid(row=5, column=0, columnspan=3, sticky="w", padx=14, pady=(4, 12))

        # 3. Telegram-бот (опционально)
        tg_card = self._card(parent)
        tg_card.grid(row=2, column=0, sticky="ew", **pad)
        tg_card.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(tg_card, text="Telegram-бот (необязательно)", font=self._f_card).grid(
            row=0, column=0, columnspan=3, sticky="w", padx=14, pady=(12, 4)
        )
        ctk.CTkLabel(
            tg_card,
            text="Удалённый запуск нарезки с телефона и автопостинг. "
                 "Укажите токен @BotFather и свой Telegram user_id (можно узнать у @userinfobot).",
            text_color=TEXT_SECONDARY, font=self._f_small, wraplength=640, justify="left",
        ).grid(row=1, column=0, columnspan=3, sticky="w", padx=14, pady=(0, 8))

        ctk.CTkLabel(tg_card, text="TG_BOT_TOKEN:", font=self._f_body).grid(
            row=2, column=0, sticky="w", padx=14, pady=6
        )
        self.tg_token_entry = self._entry(tg_card, self.tg_token_var, placeholder="Токен от @BotFather", show="*")
        self.tg_token_entry.grid(row=2, column=1, sticky="ew", pady=6)
        self._tg_eye_btn = self._sec_btn(
            tg_card, "Показать", lambda: self._toggle_secret(self.tg_token_entry, self._tg_eye_btn), width=92
        )
        self._tg_eye_btn.grid(row=2, column=2, padx=(8, 14), pady=6)

        ctk.CTkLabel(tg_card, text="TG_ALLOWED_USER_IDS:", font=self._f_body).grid(
            row=3, column=0, sticky="w", padx=14, pady=6
        )
        self.tg_users_entry = self._entry(
            tg_card, self.tg_users_var, placeholder="Например: 123456789 (можно несколько через запятую)"
        )
        self.tg_users_entry.grid(row=3, column=1, columnspan=2, sticky="ew", padx=(0, 14), pady=6)

        bot_ctrl = ctk.CTkFrame(tg_card, fg_color="transparent")
        bot_ctrl.grid(row=4, column=0, columnspan=3, sticky="ew", padx=14, pady=(6, 12))
        self._bot_toggle_btn = self._sec_btn(bot_ctrl, "▶  Запустить бота", self._toggle_bot, width=165)
        self._bot_toggle_btn.pack(side="left", padx=(0, 14))
        ctk.CTkLabel(bot_ctrl, text="Статус:", font=self._f_body, text_color=TEXT_SECONDARY).pack(
            side="left", padx=(0, 6)
        )
        self._bot_status_lbl = ctk.CTkLabel(
            bot_ctrl, textvariable=self.bot_status_var, font=self._f_body, text_color=TEXT_SECONDARY
        )
        self._bot_status_lbl.pack(side="left")

        # 4. Хранение данных
        st_card = self._card(parent)
        st_card.grid(row=3, column=0, sticky="ew", **pad)
        st_card.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(st_card, text="Папки хранения", font=self._f_card).grid(
            row=0, column=0, columnspan=3, sticky="w", padx=14, pady=(12, 8)
        )

        ctk.CTkLabel(st_card, text="Папка данных (HDD):", font=self._f_body).grid(
            row=1, column=0, sticky="w", padx=14, pady=6
        )
        self.storage_entry = self._entry(
            st_card, self.storage_root_var, placeholder="Пусто = temp/output/models_cache внутри проекта"
        )
        self.storage_entry.grid(row=1, column=1, sticky="ew", pady=6)
        self._sec_btn(st_card, "Обзор…", self._pick_storage_root, width=92).grid(
            row=1, column=2, padx=(8, 14), pady=6
        )

        ctk.CTkLabel(st_card, text="Папка клипов (output):", font=self._f_body).grid(
            row=2, column=0, sticky="w", padx=14, pady=(6, 12)
        )
        self.out_entry = self._entry(st_card, self.out_var)
        self.out_entry.grid(row=2, column=1, sticky="ew", pady=(6, 12))
        self._sec_btn(st_card, "Обзор…", self._pick_out_dir, width=92).grid(
            row=2, column=2, padx=(8, 14), pady=(6, 12)
        )

        # 5. YouTube / yt-dlp
        yt_card = self._card(parent)
        yt_card.grid(row=4, column=0, sticky="ew", **pad)
        yt_card.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(yt_card, text="YouTube / yt-dlp", font=self._f_card).grid(
            row=0, column=0, columnspan=2, sticky="w", padx=14, pady=(12, 4)
        )
        self._yt_js_badge = ctk.CTkLabel(
            yt_card, textvariable=self.ytdlp_js_var, fg_color=BG_SUBTLE,
            text_color=TEXT_PRIMARY, corner_radius=7, padx=10, pady=3, font=self._f_small,
        )
        self._yt_js_badge.grid(row=0, column=2, sticky="e", padx=14, pady=(12, 4))

        ctk.CTkLabel(yt_card, text="Куки из браузера:", font=self._f_body).grid(
            row=1, column=0, sticky="w", padx=14, pady=6
        )
        self._option_menu(
            yt_card, ["Выкл", "firefox", "edge", "chrome", "brave", "opera"],
            self.ytdlp_browser_var, width=160,
        ).grid(row=1, column=1, sticky="w", pady=6)

        ctk.CTkLabel(
            yt_card,
            text="Если YouTube просит вход. Для Chrome сначала закройте браузер, или используйте cookies.txt.",
            text_color=TEXT_SECONDARY, font=self._f_small, wraplength=640, justify="left",
        ).grid(row=2, column=0, columnspan=3, sticky="w", padx=14, pady=(0, 6))

        ctk.CTkLabel(yt_card, text="Файл cookies.txt:", font=self._f_body).grid(
            row=3, column=0, sticky="w", padx=14, pady=6
        )
        self.ytdlp_cookies_entry = self._entry(
            yt_card, self.ytdlp_cookies_var, placeholder="Путь к cookies.txt (имеет приоритет над браузером)"
        )
        self.ytdlp_cookies_entry.grid(row=3, column=1, sticky="ew", pady=6)
        self._sec_btn(yt_card, "Обзор…", self._pick_cookies_file, width=92).grid(
            row=3, column=2, padx=(8, 14), pady=6
        )

        yt_ctrl = ctk.CTkFrame(yt_card, fg_color="transparent")
        yt_ctrl.grid(row=4, column=0, columnspan=3, sticky="ew", padx=14, pady=(6, 12))
        self._yt_update_btn = self._sec_btn(yt_ctrl, "Обновить yt-dlp", self._update_ytdlp, width=150)
        self._yt_update_btn.pack(side="left", padx=(0, 12))
        ctk.CTkLabel(yt_ctrl, textvariable=self.ytdlp_ver_var, font=self._f_small,
                     text_color=TEXT_SECONDARY).pack(side="left")

        # Кнопка сохранения в .env
        save_bar = ctk.CTkFrame(parent, fg_color="transparent")
        save_bar.grid(row=5, column=0, sticky="ew", padx=4, pady=(2, 16))
        self._accent_btn(save_bar, "💾  Сохранить настройки в .env", self._save_settings, width=250, height=42).pack(
            side="left"
        )
        self._save_feedback_var = ctk.StringVar()
        ctk.CTkLabel(save_bar, textvariable=self._save_feedback_var, font=self._f_body,
                     text_color=SUCCESS_TEXT).pack(side="left", padx=14)

    # ------------------------------------------------------- логика интерфейса
    def _toggle_secret(self, entry: ctk.CTkEntry, btn: ctk.CTkButton) -> None:
        if entry.cget("show") == "*":
            entry.configure(show="")
            btn.configure(text="Скрыть")
        else:
            entry.configure(show="*")
            btn.configure(text="Показать")

    def _toggle_log(self) -> None:
        self._log_visible = not self._log_visible
        if self._log_visible:
            self.log_box.grid()
            self._log_toggle_btn.configure(text="Скрыть лог")
        else:
            self.log_box.grid_remove()
            self._log_toggle_btn.configure(text="Показать лог")

    def _on_accent_change(self, choice: str) -> None:
        self._accent_swatch.configure(fg_color=ACCENT_SWATCHES.get(choice, "#FFE24A"))
        self._refresh_summaries()

    def _refresh_summaries(self) -> None:
        if self.subs_var.get():
            style = self.sub_style_var.get()
            extra = f" · {self.sub_accent_var.get()}" if style == "Караоке" else ""
            self.summary_subs_var.set(f"{style} · {self.sub_font_var.get()}{extra}")
        else:
            self.summary_subs_var.set("Субтитры выключены")

        ban = self.banner_var.get().strip()
        if ban:
            mode_txt = "Вставка 10–20 с" if BANNER_MODE_KEYS[self.banner_mode_var.get()] == "timed" else "Постоянный"
            self.summary_banner_var.set(f"{Path(ban).name} ({mode_txt}, {self.pos_var.get()})")
        else:
            self.summary_banner_var.set("Не выбран — клипы будут без баннера.")

    def _use_demo_banner(self) -> None:
        if not DEMO_BANNER_PATH.is_file():
            messagebox.showwarning("Демо-баннер не найден", f"Файл отсутствует:\n{DEMO_BANNER_PATH}")
            return
        self.banner_var.set(str(DEMO_BANNER_PATH))
        self.banner_mode_var.set("Постоянный")
        self.key_var.set("Выкл")
        self._refresh_summaries()

    def _clear_banner(self) -> None:
        self.banner_var.set("")
        self._refresh_summaries()

    def _on_mode_change(self) -> None:
        mode = MODE_KEYS[self.mode_var.get()]
        if mode == "timecodes":
            self.dur_label.grid_remove()
            self.dur_entry.grid_remove()
            self.ai_count_label.grid_remove()
            self.ai_count_entry.grid_remove()
            self.hybrid_check.grid_remove()
            self.tc_text.grid()
            self.tc_hint.grid()
        elif mode in ("ai", "local"):
            self.tc_text.grid_remove()
            self.tc_hint.grid_remove()
            self.dur_label.grid_remove()
            self.dur_entry.grid_remove()
            self.ai_count_label.grid()
            self.ai_count_entry.grid()
            if mode == "ai":
                self.hybrid_check.grid()
            else:
                self.hybrid_check.grid_remove()
        else:
            self.tc_text.grid_remove()
            self.tc_hint.grid_remove()
            self.ai_count_label.grid_remove()
            self.ai_count_entry.grid_remove()
            self.hybrid_check.grid_remove()
            self.dur_label.grid()
            self.dur_entry.grid()

    def _on_scale(self, value: float) -> None:
        self.scale_label.configure(text=f"{int(value)}%")

    def _on_duck(self, value: float) -> None:
        self.duck_label.configure(text=f"{int(value)}%")

    def _on_source_mode_change(self) -> None:
        if SOURCE_KEYS[self.source_var.get()] == "stream":
            self.src_hint.grid()
        else:
            self.src_hint.grid_remove()

    def _on_crop_change(self) -> None:
        if CROP_KEYS[self.crop_var.get()] == "split":
            self.split_panel.grid()
        else:
            self.split_panel.grid_remove()

    def _on_split_pct(self, value: float) -> None:
        h_cam, _ = split_heights(int(value))
        self.split_pct_label.configure(text=f"{int(value)}% ({h_cam} px)")

    def _region_text(self) -> str:
        cx, cy, cw, ch = self.split_region
        return f"x={cx:.2f} y={cy:.2f} w={cw:.2f} h={ch:.2f}"

    def _corner_preset(self, name: str) -> None:
        self.split_region = list(CORNER_PRESETS[name])
        self.split_region_label.configure(text=self._region_text())

    def _load_presets(self) -> dict:
        try:
            data = json.loads(PRESETS_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        out = {}
        for name, item in data.items():
            region = item.get("region") if isinstance(item, dict) else None
            if isinstance(region, list) and len(region) == 4:
                out[name] = [float(v) for v in region]
        return out

    def _load_preset(self, name: str) -> None:
        region = self._webcam_presets.get(name)
        if region:
            self.split_region = list(region)
            self.split_region_label.configure(text=self._region_text())

    def _save_preset(self) -> None:
        name = self.preset_name_var.get().strip()
        if not name:
            messagebox.showwarning("Нет имени", "Введите имя стримера для пресета.")
            return
        self._webcam_presets[name] = list(self.split_region)
        PRESETS_PATH.write_text(
            json.dumps({n: {"region": r} for n, r in self._webcam_presets.items()},
                       ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        self.preset_menu.configure(values=["(не выбран)"] + sorted(self._webcam_presets))
        self.preset_var.set(name)
        self._log(f"Пресет вебки «{name}» сохранён в presets_webcams.json")

    def _open_webcam_picker(self) -> None:
        """Стоп-кадр источника + выделение вебки мышью; координаты в долях."""
        src = self.src_var.get().strip()
        if not src:
            messagebox.showwarning("Нет источника", "Сначала укажите видеофайл или ссылку.")
            return
        if not self._sysinfo:
            messagebox.showerror("FFmpeg не найден", "Кадр получить нечем: FFmpeg не найден.")
            return
        win = ctk.CTkToplevel(self, fg_color=BG_ROOT)
        win.title("Выделите вебку на кадре")
        win.geometry("900x720")
        win.transient(self)
        win.grab_set()
        top = ctk.CTkFrame(win, fg_color="transparent")
        top.pack(padx=12, pady=(12, 0))
        auto_btn = self._accent_btn(top, "Авто-вебка", lambda: None, width=140, height=34)
        auto_btn.pack(side="left", padx=(0, 8))
        ai_btn = self._sec_btn(top, "Уточнить через ИИ", lambda: None, width=160)
        ai_btn.pack(side="left", padx=(0, 8))
        next_btn = self._sec_btn(top, "Другой кадр (+5 мин)", lambda: None, width=170)
        next_btn.pack(side="left")
        status = ctk.CTkLabel(
            win, text="Получаю кадр (с 5-й минуты, иначе с 10-й секунды)…",
            font=self._f_body, wraplength=840, justify="center",
        )
        status.pack(padx=12, pady=(8, 4))
        err_bar = ctk.CTkFrame(win, fg_color="transparent")
        err_open_settings = self._sec_btn(
            err_bar, "Открыть настройки",
            lambda: (win.destroy(), self._select_tab("settings")), width=155,
        )
        err_open_settings.pack(side="left", padx=4)
        err_pick_local = self._sec_btn(err_bar, "Выбрать локальный файл", lambda: None, width=185)
        err_pick_local.pack(side="left", padx=4)

        canvas = tk.Canvas(win, width=860, height=520, bg="#141722", highlightthickness=1, highlightbackground=BORDER_CARD)
        canvas.pack(padx=12, pady=6)
        ctk.CTkLabel(win, text_color=TEXT_SECONDARY, font=self._f_small,
                     text="Зажмите левую кнопку мыши и растяните прямоугольник вокруг вебки.").pack(
            padx=12, pady=(0, 6)
        )
        buttons = ctk.CTkFrame(win, fg_color="transparent")
        buttons.pack(pady=(0, 12))
        apply_btn = self._accent_btn(buttons, "Применить", lambda: None, width=130, height=34)
        apply_btn.configure(state="disabled")
        apply_btn.pack(side="left", padx=6)
        self._sec_btn(buttons, "Отмена", win.destroy, width=100).pack(side="left", padx=6)

        state = {"img": None, "w": 0, "h": 0, "rect": None, "origin": None,
                 "region": None, "t": 300.0, "png": None, "shifted": False, "src": src}

        def show_image(path: Path) -> None:
            err_bar.pack_forget()
            image = tk.PhotoImage(file=str(path))
            factor = max(1, math.ceil(image.width() / 860))
            if factor > 1:
                image = image.subsample(factor)
            state["img"] = image
            state["png"] = path
            state["w"], state["h"] = image.width(), image.height()
            state["rect"], state["region"] = None, None
            apply_btn.configure(state="disabled")
            canvas.delete("all")
            canvas.configure(width=state["w"], height=state["h"])
            canvas.create_image(0, 0, anchor="nw", image=image)
            status.configure(
                text="Кадр готов. Выделите вебку прямоугольником или нажмите «Авто-вебка».",
                text_color=TEXT_PRIMARY,
            )

        def show_error(msg: str) -> None:
            short = (msg or "Не удалось получить кадр").strip().splitlines()[-1][:220]
            status.configure(text=f"Ошибка захвата: {short}", text_color=ERROR_TEXT)
            err_bar.pack(after=status, pady=(0, 4))

        def pick_local_fallback() -> None:
            path = filedialog.askopenfilename(
                parent=win,
                title="Выберите видеофайл",
                filetypes=[("Видео", "*.mp4 *.mkv *.mov *.webm *.avi"), ("Все файлы", "*.*")],
            )
            if not path:
                return
            self.src_var.set(path)
            state["src"] = path
            state["t"] = 300.0
            state["shifted"] = False
            err_bar.pack_forget()
            status.configure(text="Получаю кадр из локального файла…", text_color=TEXT_PRIMARY)
            threading.Thread(target=fetch, args=(state["t"], False), daemon=True).start()

        err_pick_local.configure(command=pick_local_fallback)

        def show_detected(res: dict | None) -> None:
            if not res:
                status.configure(
                    text="Вебка не найдена автоматически. Нажмите «Другой кадр (+5 мин)» или обведите вручную.",
                    text_color=TEXT_PRIMARY,
                )
                return
            cx, cy, cw, ch = res["cx"], res["cy"], res["cw"], res["ch"]
            state["region"] = (cx, cy, cw, ch)
            canvas.delete("ai_rect")
            canvas.create_rectangle(
                cx * state["w"], cy * state["h"],
                (cx + cw) * state["w"], (cy + ch) * state["h"],
                outline="#6BFF8C", width=3, tags="ai_rect",
            )
            apply_btn.configure(state="normal")
            src_label = "локально (OpenCV)" if res.get("source") == "local" else "через Qwen-VL"
            status.configure(
                text=f"✅ Вебка найдена {src_label}: "
                     f"x={cx:.2f} y={cy:.2f} w={cw:.2f} h={ch:.2f}. Подправьте мышью или примените.",
                text_color=SUCCESS_TEXT,
            )

        def fetch(t: float, auto_detect: bool = False) -> None:
            try:
                cur_src = state["src"]
                ff_dir = Path(self._sysinfo.ffmpeg).parent
                if auto_detect:
                    import cv2
                    frames = webcam_detect.grab_probe_frames(
                        cur_src, count=4, ffmpeg_location=ff_dir, base_time=t, log=self._log
                    )
                    if not frames:
                        raise RuntimeError("не удалось получить кадры")
                    png = paths.TEMP_DIR / "webcam_frame.png"
                    png.parent.mkdir(parents=True, exist_ok=True)
                    ok, buf = cv2.imencode(".png", frames[0])
                    if not ok:
                        raise RuntimeError("ошибка кодирования кадра")
                    png.write_bytes(buf.tobytes())
                    res = webcam_detect.detect_webcam_with_fallback(
                        frames, image_path=png, log=self._log, cancel_event=self._cancel
                    )
                    self.after(0, lambda: (show_image(png), show_detected(res)))
                else:
                    png = grab_frame(cur_src, t, paths.TEMP_DIR / "webcam_frame.png", ff_dir, log=self._log)
                    self.after(0, lambda: show_image(png))
            except Exception as exc:
                self.after(0, lambda m=str(exc): show_error(m))

        def next_frame() -> None:
            state["t"] += 300.0
            state["shifted"] = True
            err_bar.pack_forget()
            status.configure(
                text=f"Получаю кадры на {state['t'] / 60:.0f}-й минуте и ищу вебку…",
                text_color=TEXT_PRIMARY,
            )
            threading.Thread(target=fetch, args=(state["t"], True), daemon=True).start()

        def find_auto() -> None:
            if not state["png"]:
                status.configure(text="Дождитесь загрузки кадра.", text_color=TEXT_PRIMARY)
                return
            status.configure(text="Ищу вебку локально (OpenCV)…", text_color=TEXT_PRIMARY)
            png = state["png"]
            cur_src = state["src"]
            ff_dir = Path(self._sysinfo.ffmpeg).parent
            base_t = state["t"] if state["shifted"] else None

            def work() -> None:
                try:
                    frames = webcam_detect.grab_probe_frames(
                        cur_src, count=4, ffmpeg_location=ff_dir, base_time=base_t, log=self._log
                    )
                    res = webcam_detect.detect_webcam_with_fallback(
                        frames, image_path=png, log=self._log, cancel_event=self._cancel
                    )
                except Exception as exc:
                    self.after(0, lambda m=str(exc): show_error(m))
                    return
                self.after(0, lambda: show_detected(res))

            threading.Thread(target=work, daemon=True).start()

        def find_ai() -> None:
            if not state["png"]:
                status.configure(text="Дождитесь загрузки кадра.")
                return
            cfg = ai.load_config()
            if not ai.has_key(cfg):
                status.configure(text="Ключ Qwen API не задан — используйте «Авто-вебка» (локально) или укажите ключ в Настройках.")
                return
            status.configure(text="Уточняю вебку через Qwen-VL…")
            png = state["png"]

            def work() -> None:
                try:
                    vl = ai.detect_webcam_bbox(png, cfg, log=self._log, cancel_event=self._cancel)
                    res = (
                        {"cx": vl["region"][0], "cy": vl["region"][1],
                         "cw": vl["region"][2], "ch": vl["region"][3], "source": "qwen_vl"}
                        if vl.get("found") else None
                    )
                    err_msg = None if res else vl.get("message")
                except Exception as exc:
                    res = None
                    err_msg = f"ИИ не ответил: {exc}"
                if err_msg:
                    self.after(0, lambda m=err_msg: status.configure(text=m))
                else:
                    self.after(0, lambda: show_detected(res))

            threading.Thread(target=work, daemon=True).start()

        auto_btn.configure(command=find_auto)
        ai_btn.configure(command=find_ai)
        next_btn.configure(command=next_frame)

        def press(event):
            state["origin"] = (event.x, event.y)
            canvas.delete("ai_rect")

        def drag(event):
            if not state["origin"]:
                return
            x0, y0 = state["origin"]
            if state["rect"]:
                canvas.delete(state["rect"])
            state["rect"] = canvas.create_rectangle(
                x0, y0, event.x, event.y, outline="#FFE24A", width=2
            )

        def release(event):
            if not state["origin"] or not state["w"]:
                return
            x0, y0 = state["origin"]
            left, right = sorted((x0, event.x))
            top_y, bottom_y = sorted((y0, event.y))
            cw = (right - left) / state["w"]
            ch = (bottom_y - top_y) / state["h"]
            if cw < 0.05 or ch < 0.05:
                status.configure(text="Слишком маленький прямоугольник — растяните ещё раз.")
                return
            cx = max(0.0, min(1.0 - cw, left / state["w"]))
            cy = max(0.0, min(1.0 - ch, top_y / state["h"]))
            state["region"] = (round(cx, 4), round(cy, 4), round(cw, 4), round(ch, 4))
            apply_btn.configure(state="normal")
            status.configure(text=f"Вебка: x={cx:.2f} y={cy:.2f} w={cw:.2f} h={ch:.2f}. Применить?")

        def apply_region():
            if state["region"]:
                self.split_region = list(state["region"])
                self.split_region_label.configure(text=self._region_text())
            win.destroy()

        apply_btn.configure(command=apply_region)
        canvas.bind("<ButtonPress-1>", press)
        canvas.bind("<B1-Motion>", drag)
        canvas.bind("<ButtonRelease-1>", release)
        threading.Thread(target=fetch, args=(state["t"],), daemon=True).start()

    def _auto_webcam(self) -> None:
        src = self.src_var.get().strip()
        if not src:
            messagebox.showwarning("Нет источника", "Сначала укажите видеофайл или ссылку.")
            return
        if not self._sysinfo:
            messagebox.showerror("FFmpeg не найден", "Кадр получить нечем: FFmpeg не найден.")
            return
        self._q(("status", "Авто-вебка: ищу локально (OpenCV + YuNet)…"))

        def work() -> None:
            try:
                ff_dir = Path(self._sysinfo.ffmpeg).parent
                frames = webcam_detect.grab_probe_frames(src, count=4, ffmpeg_location=ff_dir, log=self._log)
                res = webcam_detect.detect_webcam_with_fallback(
                    frames, log=self._log, cancel_event=self._cancel
                )
            except Exception as exc:
                self._q(("status", f"Авто-вебка не удалась: {exc}"))
                return
            if res:
                region = [res["cx"], res["cy"], res["cw"], res["ch"]]
                self.split_region = region
                self.after(0, lambda: self.split_region_label.configure(text=self._region_text()))
                src_label = "локально (OpenCV)" if res.get("source") == "local" else "через Qwen-VL"
                self._q((
                    "status",
                    f"✅ Вебка найдена {src_label}: "
                    f"x={region[0]:.2f} y={region[1]:.2f} w={region[2]:.2f} h={region[3]:.2f}",
                ))
            else:
                self._q(("status", "Вебка не найдена автоматически — попробуйте «Выделить вебку на кадре»."))

        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------- настройки, .env и бот
    def _update_ai_status(self) -> None:
        cfg = ai.load_config()
        if ai.has_key(cfg):
            host = cfg["base_url"].split("//")[-1].split("/")[0]
            self.ai_status_var.set(f"Готов к работе · модель: {cfg['model']} · хост: {host}")
            self._sb_ai_pill.configure(text="Локальный + Qwen ИИ", text_color="#C4B5FD")
        else:
            self.ai_status_var.set("Ключ не задан — активен локальный режим (Whisper + локальный скоринг)")
            self._sb_ai_pill.configure(text="Локальный (без API)", text_color=SUCCESS_TEXT)

    def _refresh_env_statuses(self) -> None:
        zernio = shutil.which("zernio")
        self.zernio_status_var.set(f"Установлен ({zernio})" if zernio else "Не найден (опционально, npm i -g @zernio/cli)")
        js = detect_js_runtime()
        if js == "deno":
            self.ytdlp_js_var.set("JS-рантайм: Deno OK")
            self._yt_js_badge.configure(fg_color="#123026", text_color=SUCCESS_TEXT)
        elif js == "node":
            self.ytdlp_js_var.set("JS-рантайм: Node OK")
            self._yt_js_badge.configure(fg_color="#123026", text_color=SUCCESS_TEXT)
        else:
            self.ytdlp_js_var.set("JS-рантайм: Не найден")
            self._yt_js_badge.configure(fg_color="#3B2B14", text_color=WARN_TEXT)
        try:
            import yt_dlp
            self.ytdlp_ver_var.set(f"Версия yt-dlp: {yt_dlp.version.__version__}")
        except Exception:
            self.ytdlp_ver_var.set("yt-dlp не найден")

    def _pick_cookies_file(self) -> None:
        path = filedialog.askopenfilename(
            title="Выберите файл cookies.txt",
            filetypes=[("Cookies", "*.txt"), ("Все файлы", "*.*")],
        )
        if path:
            self.ytdlp_cookies_var.set(path)

    def _update_ytdlp(self) -> None:
        self._yt_update_btn.configure(state="disabled", text="Обновляю…")
        self.ytdlp_ver_var.set("Запуск pip install -U yt-dlp[default]…")

        def work() -> None:
            try:
                proc = subprocess.run(
                    [sys.executable, "-m", "pip", "install", "-U", "yt-dlp[default]"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    creationflags=CREATE_NO_WINDOW, timeout=180,
                )
                if proc.returncode != 0:
                    msg = (proc.stderr or proc.stdout or "").strip().splitlines()[-1][:100]
                    self.after(0, lambda m=msg: self.ytdlp_ver_var.set(f"Ошибка обновления: {m}"))
                else:
                    ver_proc = subprocess.run(
                        [sys.executable, "-c", "import yt_dlp; print(yt_dlp.version.__version__)"],
                        capture_output=True, text=True, encoding="utf-8",
                        creationflags=CREATE_NO_WINDOW, timeout=15,
                    )
                    ver = (ver_proc.stdout or "").strip() or "OK"
                    self.after(0, lambda v=ver: (
                        self.ytdlp_ver_var.set(f"Обновлено: yt-dlp {v}"),
                        self._log(f"yt-dlp обновлён до версии {v}"),
                    ))
            except Exception as exc:
                self.after(0, lambda m=str(exc): self.ytdlp_ver_var.set(f"Ошибка: {m[:80]}"))
            finally:
                self.after(0, lambda: self._yt_update_btn.configure(state="normal", text="Обновить yt-dlp"))

        threading.Thread(target=work, daemon=True).start()

    def _save_settings(self) -> None:
        old_default_out = str(paths.OUTPUT_DIR)
        browser = self.ytdlp_browser_var.get().strip()
        updates = {
            "DASHSCOPE_BASE_URL": self.ai_base_var.get().strip(),
            "DASHSCOPE_MODEL": self.ai_model_var.get().strip(),
            "DASHSCOPE_VL_MODEL": self.ai_vl_model_var.get().strip(),
            "TG_BOT_TOKEN": self.tg_token_var.get().strip(),
            "TG_ALLOWED_USER_IDS": self.tg_users_var.get().strip(),
            "STORAGE_ROOT": self.storage_root_var.get().strip(),
            "YTDLP_COOKIES_BROWSER": "" if browser == "Выкл" else browser,
            "YTDLP_COOKIES_FILE": self.ytdlp_cookies_var.get().strip(),
            "PERFORMANCE_MODE": self._selected_perf_mode(),
        }
        key_val = self.ai_key_var.get().strip()
        if key_val or not self._has_local_cfg_key:
            updates["DASHSCOPE_API_KEY"] = key_val

        env_file.update_env_file(updates)
        try:
            paths.configure()
            if not self.out_var.get().strip() or self.out_var.get().strip() == old_default_out:
                self.out_var.set(str(paths.OUTPUT_DIR))
        except paths.StorageError as exc:
            messagebox.showwarning("Хранилище недоступно", str(exc))

        self._update_ai_status()
        self._check_system(force_refresh=False)
        self._refresh_env_statuses()
        self._save_feedback_var.set("Настройки сохранены в .env")
        self.after(4000, lambda: self._save_feedback_var.set(""))
        self._log("Настройки сохранены в .env")

    def _toggle_bot(self) -> None:
        if self._bot_proc is not None and self._bot_proc.poll() is None:
            self._stop_bot()
            return
        self._save_settings()
        token = self.tg_token_var.get().strip() or (os.environ.get("TG_BOT_TOKEN") or "").strip()
        users = self.tg_users_var.get().strip() or (os.environ.get("TG_ALLOWED_USER_IDS") or "").strip()
        if not token or not users:
            messagebox.showwarning(
                "Не заполнены данные бота",
                "Для запуска Telegram-бота укажите TG_BOT_TOKEN и TG_ALLOWED_USER_IDS.",
            )
            return
        try:
            # stderr бота пишется в файл: нечитаемый PIPE переполняется на 4 КБ
            # логов, и процесс бота блокируется навсегда (зависание бота).
            logs_dir = PROJECT_ROOT / "logs"
            logs_dir.mkdir(parents=True, exist_ok=True)
            self._bot_log = open(logs_dir / "bot.log", "a", encoding="utf-8", errors="replace")
            try:
                self._bot_proc = subprocess.Popen(
                    [sys.executable, "-m", "bot.main"],
                    cwd=str(PROJECT_ROOT),
                    stdout=subprocess.DEVNULL,
                    stderr=self._bot_log,
                    creationflags=CREATE_NO_WINDOW,
                )
            except BaseException:
                self._bot_log.close()
                self._bot_log = None
                raise
        except Exception as exc:
            messagebox.showerror("Не удалось запустить бота", str(exc))
            return
        self._set_bot_ui(running=True)
        self._log(f"Telegram-бот запущен (PID {self._bot_proc.pid})")

    def _stop_bot(self) -> None:
        if self._bot_proc is not None and self._bot_proc.poll() is None:
            self._bot_proc.terminate()
            try:
                self._bot_proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._bot_proc.kill()
            self._log("Telegram-бот остановлен")
        self._bot_proc = None
        if self._bot_log is not None:
            try:
                self._bot_log.close()
            except OSError:
                pass
            self._bot_log = None
        self._set_bot_ui(running=False)

    def _set_bot_ui(self, running: bool, note: str = "") -> None:
        if running:
            pid = self._bot_proc.pid if self._bot_proc else ""
            self.bot_status_var.set(f"Работает (PID {pid})")
            self._bot_status_lbl.configure(text_color=SUCCESS_TEXT)
            self._sb_bot_lbl.configure(text_color=SUCCESS_TEXT)
            self._bot_toggle_btn.configure(text="⏹  Остановить бота")
        else:
            self.bot_status_var.set(note or "Остановлен")
            color = ERROR_TEXT if note else TEXT_SECONDARY
            self._bot_status_lbl.configure(text_color=color)
            self._sb_bot_lbl.configure(text_color=color)
            self._bot_toggle_btn.configure(text="▶  Запустить бота")

    def _poll_bot_status(self) -> None:
        if self._bot_proc is not None:
            code = self._bot_proc.poll()
            if code is not None:
                err = ""
                log_path = PROJECT_ROOT / "logs" / "bot.log"
                try:
                    if log_path.is_file():
                        err = log_path.read_text(encoding="utf-8", errors="replace").strip()[-2000:]
                except OSError:
                    err = ""
                self._bot_proc = None
                if self._bot_log is not None:
                    try:
                        self._bot_log.close()
                    except OSError:
                        pass
                    self._bot_log = None
                short = err.splitlines()[-1][:80] if err else f"код {code}"
                self._set_bot_ui(running=False, note=f"Остановлен ({short})")
                if err:
                    self._log(f"Бот завершился: {err}")
        self.after(1500, self._poll_bot_status)

    # ------------------------------------------------------- диалоги и файлы
    def _pick_source(self) -> None:
        path = filedialog.askopenfilename(
            title="Выберите видео",
            filetypes=[("Видео", "*.mp4 *.mkv *.mov *.webm *.avi"), ("Все файлы", "*.*")],
        )
        if path:
            self.src_var.set(path)

    def _pick_banner(self) -> None:
        path = filedialog.askopenfilename(
            title="Выберите баннер",
            filetypes=[("Баннер", "*.png *.gif *.webm *.mp4 *.mov"), ("Все файлы", "*.*")],
        )
        if path:
            self.banner_var.set(path)
            self._refresh_summaries()

    def _pick_storage_root(self) -> None:
        path = filedialog.askdirectory(title="Папка хранения данных (HDD)")
        if path:
            self.storage_root_var.set(path)

    def _pick_out_dir(self) -> None:
        path = filedialog.askdirectory(title="Папка сохранения клипов")
        if path:
            self.out_var.set(path)

    def _open_clip(self, path: str) -> None:
        if sys.platform.startswith("win"):
            os.startfile(path)
        else:
            subprocess.Popen(["xdg-open", path])

    def _reveal(self, path: str) -> None:
        if sys.platform.startswith("win"):
            subprocess.Popen(["explorer", f"/select,{path}"])
        else:
            subprocess.Popen(["xdg-open", str(Path(path).parent)])

    # ------------------------------------------------------------- система
    def _selected_perf_mode(self) -> str:
        chosen = self.perf_mode_var.get().strip()
        for key, label in hardware.PERFORMANCE_MODE_LABELS.items():
            if label == chosen:
                return key
        return "auto"

    def _recheck_all(self) -> None:
        self._check_system(force_refresh=True)
        self._refresh_env_statuses()

    def _check_system(self, force_refresh: bool = False) -> None:
        try:
            self._sysinfo = check_system(force_refresh=force_refresh)
        except SystemCheckError as exc:
            self._sysinfo = None
            self.hw_badge_var.set("CPU · FFmpeg не найден")
            self._hw_badge.configure(fg_color="#3B1D24", text_color=ERROR_TEXT)
            self.ffmpeg_status_var.set("Не найден — установите FFmpeg (winget install Gyan.FFmpeg)")
            self.nvenc_status_var.set("Недоступно без FFmpeg")
            self.perf_summary_var.set("")
            self.status_var.set("FFmpeg не найден (см. Настройки)")
            self.start_btn.configure(state="disabled")
            self._log(str(exc))
            return

        hw = getattr(self._sysinfo, "hardware", None)
        mode_key = self._selected_perf_mode()
        if hw is not None:
            plan = hardware.resolve_execution_plan(hw, mode_key)
            enc_badge = hardware.ENCODER_BADGES.get(plan.encoder, plan.encoder)
            enc_label = hardware.ENCODER_LABELS.get(plan.encoder, plan.encoder)
            gpu_txt = f"{hw.gpu_name} ({hw.gpu_vram_total_gb:.1f} ГБ)" if hw.gpu_name else "встроенная / CPU"
            self.nvenc_status_var.set(f"{enc_label} · {gpu_txt} · RAM {hw.ram_available_gb}/{hw.ram_total_gb} ГБ")
            self.perf_summary_var.set(plan.summary)
            active_enc = plan.encoder
        else:
            enc_badge = "NVENC" if self._sysinfo.nvenc else "CPU"
            self.nvenc_status_var.set(
                "Доступен (NVIDIA h264_nvenc)" if self._sysinfo.nvenc else "Не найден — используется CPU (libx264)"
            )
            self.perf_summary_var.set("")
            active_enc = self._sysinfo.encoder

        self.hw_badge_var.set(f"{enc_badge} · FFmpeg OK")
        self._hw_badge.configure(fg_color=ACCENT_SOFT, text_color="#DDD6FE")
        self.ffmpeg_status_var.set(f"OK ({self._sysinfo.ffmpeg})")
        self.status_var.set("Готов к работе")
        self.start_btn.configure(state="normal")
        self._log(f"FFmpeg: {self._sysinfo.ffmpeg} | Кодировщик: {active_enc} | Режим: {mode_key}")

    # ----------------------------------------------------- этапы прогресс-бара
    def _reset_stages(self) -> None:
        for pill in self._stage_pills:
            pill.configure(fg_color=BG_INPUT, text_color=TEXT_MUTED)

    def _set_stage(self, active_idx: int, all_done: bool = False) -> None:
        for i, pill in enumerate(self._stage_pills):
            if all_done or (active_idx >= 0 and i < active_idx):
                pill.configure(fg_color="#123026", text_color=SUCCESS_TEXT)
            elif i == active_idx:
                pill.configure(fg_color=ACCENT, text_color="#FFFFFF")
            else:
                pill.configure(fg_color=BG_INPUT, text_color=TEXT_MUTED)

    # --------------------------------------------------------------- запуск
    def _start(self) -> None:
        src = self.src_var.get().strip()
        if not src:
            messagebox.showwarning("Нет источника", "Укажите видеофайл или ссылку.")
            return
        is_url = src.lower().startswith(("http://", "https://"))
        if not is_url and not Path(src).exists():
            messagebox.showerror("Файл не найден", f"Файл не существует:\n{src}")
            return

        mode = MODE_KEYS[self.mode_var.get()]
        clip_len = 0.0
        if mode in ("duration", "loudness"):
            try:
                clip_len = float(self.dur_var.get().replace(",", "."))
                if clip_len <= 0:
                    raise ValueError
            except ValueError:
                messagebox.showerror("Неверная длина", "Длина клипа должна быть числом больше нуля.")
                return
        timecodes = self.tc_text.get("1.0", "end").strip()
        if mode == "timecodes":
            try:
                splitter.parse_timecodes(timecodes)
            except ValueError as exc:
                messagebox.showerror("Неверные таймкоды", str(exc))
                return

        cfg = ai.load_config()
        ai_count = 0
        hybrid = False
        if mode in ("ai", "local"):
            if mode == "ai" and not ai.has_key(cfg):
                messagebox.showinfo(
                    "Нужен ключ Qwen API",
                    "Для режима «ИИ-хайлайты» укажите ключ Qwen API во вкладке «Настройки».\n"
                    "Или выберите «Локально» — он работает без API.",
                )
                return
            try:
                ai_count = int(self.ai_count_var.get())
                if not 1 <= ai_count <= 200:
                    raise ValueError
            except ValueError:
                messagebox.showerror("Неверное число", "Число клипов должно быть целым от 1 до 200.")
                return
            hybrid = mode == "ai" and self.hybrid_var.get()

        ai_subs_mode = self.sub_ai_var.get()
        if ai_subs_mode != "Выкл" and not ai.has_key(cfg):
            messagebox.showinfo(
                "Нужен ключ Qwen API",
                "Для ИИ-обработки субтитров задайте ключ Qwen API во вкладке «Настройки».",
            )
            return

        glossary = self.sub_glossary_var.get().strip()
        sub_style = self.sub_style_var.get()
        sub_accent = self.sub_accent_var.get()
        sub_caps = self.sub_caps_var.get()
        sub_font = self.sub_font_var.get()

        banner = None
        banner_path = self.banner_var.get().strip()
        if banner_path:
            if not Path(banner_path).exists():
                messagebox.showerror("Баннер не найден", f"Файл не существует:\n{banner_path}")
                return
            try:
                offset = int(self.offset_var.get())
            except ValueError:
                messagebox.showerror("Неверный отступ", "Отступ Y должен быть целым числом пикселей.")
                return
            banner = BannerSettings(
                path=banner_path,
                position=POSITION_KEYS[self.pos_var.get()],
                offset_y=offset,
                scale_pct=int(self.scale_slider.get()),
                key_mode=KEY_MODES[self.key_var.get()],
            )

        out_dir = Path(self.out_var.get().strip() or str(paths.OUTPUT_DIR))
        problems = paths.check_free_space()
        if problems:
            messagebox.showwarning(
                "Мало места на диске хранения",
                "Задача не запущена:\n" + "\n".join(problems)
                + "\nОсвободите диск или смените папку хранения в Настройках.",
            )
            return

        crop_mode = CROP_KEYS[self.crop_var.get()]
        source_mode = SOURCE_KEYS[self.source_var.get()]
        split_cfg = None
        if crop_mode == "split":
            split_cfg = SplitSettings(
                region=tuple(self.split_region),
                cam_top=SPLIT_ORDER_KEYS[self.split_order_var.get()],
                cam_pct=int(self.split_pct_slider.get()),
                separator=self.split_sep_var.get(),
                sep_color=SEP_COLORS[self.split_sep_color_var.get()],
            )
        banner_mode = BANNER_MODE_KEYS[self.banner_mode_var.get()]
        duck_volume = int(self.duck_slider.get()) / 100
        subs_enabled = self.subs_var.get()
        sub_model = self.sub_model_var.get()
        sub_lang = LANG_KEYS[self.sub_lang_var.get()]

        self._cancel.clear()
        for child in self.clips_list.winfo_children():
            child.destroy()
        self.start_btn.configure(state="disabled")
        self.cancel_btn.configure(state="normal")
        self.progress.configure(mode="determinate")
        self.progress.set(0)
        self._reset_stages()
        init_stage = 0 if is_url else (1 if (subs_enabled or mode in ("local", "ai")) else 2)
        self._set_stage(init_stage)
        self.status_var.set("Запуск задачи…")

        threading.Thread(
            target=self._work,
            args=(
                src, is_url, mode, clip_len, timecodes, crop_mode, banner, out_dir,
                subs_enabled, sub_model, sub_lang, ai_count, hybrid,
                ai_subs_mode, glossary, sub_style, sub_accent, sub_caps, sub_font,
                source_mode, split_cfg, banner_mode, duck_volume,
            ),
            daemon=True,
        ).start()

    def _cancel_work(self) -> None:
        self._cancel.set()
        self._renderer.cancel()
        self.status_var.set("Отмена…")

    def _on_close(self) -> None:
        self._cancel.set()
        self._renderer.cancel()
        self._stop_bot()
        self.destroy()

    # -------------------------------------------------------- рабочий поток
    def _work(
        self, src, is_url, mode, clip_len, timecodes, crop_mode, banner, out_dir,
        subs_enabled, sub_model, sub_lang, ai_count, hybrid,
        ai_subs_mode, glossary, sub_style, sub_accent, sub_caps, sub_font,
        source_mode="video", split_cfg=None,
        banner_mode="loop", duck_volume=0.2,
    ) -> None:
        try:
            hw = getattr(self._sysinfo, "hardware", None)
            plan = hardware.resolve_execution_plan(hw, self._selected_perf_mode()) if hw is not None else None
            config = JobConfig(
                src=src, mode=mode, clip_len=clip_len, timecodes=timecodes,
                crop_mode=crop_mode, banner=banner, out_dir=out_dir,
                subs_enabled=subs_enabled, sub_model=sub_model, sub_lang=sub_lang,
                ai_count=ai_count, hybrid=hybrid, ai_subs_mode=ai_subs_mode,
                glossary=glossary, sub_style=sub_style, sub_accent=sub_accent,
                sub_caps=sub_caps, sub_font=sub_font,
                source_mode=source_mode, split=split_cfg,
                banner_mode=banner_mode, banner_duck_volume=duck_volume,
                ffmpeg=self._sysinfo.ffmpeg, ffprobe=self._sysinfo.ffprobe,
                encoder=plan.encoder if plan else self._sysinfo.encoder,
                performance_mode=plan.mode if plan else "auto",
                ffmpeg_threads=plan.ffmpeg_threads if plan else 0,
                ffmpeg_preset=plan.ffmpeg_preset if plan else None,
                below_normal=plan.below_normal if plan else False,
                render_workers=plan.workers if plan else 2,
                whisper_device=plan.whisper_device if plan else "cpu",
                whisper_compute=plan.whisper_compute if plan else "int8",
                whisper_threads=plan.whisper_threads if plan else 0,
                ram_warning=plan.ram_warning if plan else "",
            )

            def progress(stage: str, fraction) -> None:
                self._q(("status", stage))
                stage_idx = _stage_index_for(stage)
                if stage_idx >= 0:
                    self._q(("stage", stage_idx))
                if fraction is None:
                    self._q(("bar_mode", "indeterminate"))
                else:
                    self._q(("bar_mode", "determinate"))
                    self._q(("progress", fraction))

            result = run_job(
                config,
                on_progress=progress,
                on_clip_done=lambda meta, p: self._q(("clip_done", meta["index"], str(p))),
                cancel_event=self._cancel,
                log=self._log,
                renderer=self._renderer,
            )
            self._q(("done", True, f"Готово: {len(result.paths)} клип(ов) в {out_dir}"))
        except (CancelledError, DownloadCancelled):
            self._q(("done", False, "Отменено пользователем"))
        except Exception as exc:
            self._log(traceback.format_exc())
            self._q(("done", False, f"Ошибка: {exc}"))

    # ------------------------------------------------- обмен с UI через очередь
    def _q(self, message) -> None:
        self._queue.put(message)

    def _log(self, text: str) -> None:
        self._q(("log", text))

    def _poll_queue(self) -> None:
        try:
            while True:
                kind, *payload = self._queue.get_nowait()
                if kind == "log":
                    self.log_box.configure(state="normal")
                    self.log_box.insert("end", payload[0] + "\n")
                    self.log_box.see("end")
                    self.log_box.configure(state="disabled")
                elif kind == "progress":
                    self.progress.set(payload[0])
                elif kind == "stage":
                    self._set_stage(payload[0])
                elif kind == "clip_done":
                    idx, path = payload
                    row = ctk.CTkFrame(
                        self.clips_list, fg_color=BG_INPUT,
                        border_width=1, border_color=BORDER_INPUT, corner_radius=8,
                    )
                    row.grid(row=idx, column=0, sticky="ew", pady=3)
                    row.grid_columnconfigure(0, weight=1)
                    ctk.CTkLabel(
                        row, text=f"{idx + 1:02d}  {Path(path).name}",
                        anchor="w", font=self._f_body, text_color=TEXT_PRIMARY,
                    ).grid(row=0, column=0, sticky="ew", padx=12, pady=8)
                    self._accent_btn(
                        row, "Открыть", lambda p=path: self._open_clip(p), width=92, height=30
                    ).grid(row=0, column=1, padx=(0, 6), pady=6)
                    self._sec_btn(
                        row, "Папка", lambda p=path: self._reveal(p), width=82
                    ).grid(row=0, column=2, padx=(0, 10), pady=6)
                elif kind == "status":
                    self.status_var.set(payload[0])
                elif kind == "bar_mode":
                    if payload[0] == "indeterminate":
                        self.progress.configure(mode="indeterminate")
                        self.progress.start()
                    else:
                        self.progress.stop()
                        self.progress.configure(mode="determinate")
                        self.progress.set(0)
                elif kind == "done":
                    ok, text = payload
                    self.progress.stop()
                    self.progress.configure(mode="determinate")
                    self.progress.set(1 if ok else 0)
                    if ok:
                        self._set_stage(-1, all_done=True)
                    else:
                        self._reset_stages()
                    self.status_var.set(text)
                    self._log(text)
                    self.start_btn.configure(state="normal" if self._sysinfo else "disabled")
                    self.cancel_btn.configure(state="disabled")
        except queue.Empty:
            pass
        self.after(100, self._poll_queue)
