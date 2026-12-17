"""Retention Generator 2.0: пять неоновых сцен, шесть палитр и процедурный звук.

Модуль отвечает за генерацию красивых «залипалок» для нижней половины кадра или
полного вертикального кадра 9:16. Кадры рисуются на NumPy/OpenCV и передаются
в FFmpeg через rawvideo-пайп (без тысяч PNG на диске), а звук отскоков
синтезируется на NumPy/wave и микшируется в AAC-дорожку.

Старые id встроенных пресетов (`ring_escape`, `duplicator_traps`, ...) сохранены:
они отображаются на новые сцены и палитры через LEGACY_PRESET_MAP, поэтому
старые проекты продолжают работать и получают обновлённый дизайн.
"""
from __future__ import annotations

import math
import shutil
import subprocess
import threading
import time
import wave
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from core import runtime
from core.fs_utils import safe_replace_file, safe_unlink

GENERATOR_VERSION = "2.0"
PREVIEW_SIZES: dict[str, tuple[int, int]] = {
    "half": (720, 640),
    "full": (540, 960),
}
ASPECT_SIZES: dict[str, tuple[int, int]] = {
    "half": (1080, 960),
    "full": (1080, 1920),
}
DEFAULT_DURATION_SEC = 30.0
MIN_DURATION_SEC = 10.0
MAX_DURATION_SEC = 90.0
DEFAULT_FPS = 30
DEFAULT_SPEED = "normal"
DEFAULT_ASPECT = "half"
DEFAULT_SOUND_ENABLED = True
DEFAULT_SOUND_VOLUME = 0.35
DEFAULT_SPEED_MULT = 1.0
DEFAULT_GRAVITY = 1.0
DEFAULT_OBJECT_SCALE = 1.0
DEFAULT_DENSITY = 1.0
DEFAULT_TRAIL_LENGTH = 0.65
DEFAULT_GLOW_INTENSITY = 1.0
MIN_SPEED_MULT, MAX_SPEED_MULT = 0.5, 2.0
MIN_GRAVITY, MAX_GRAVITY = 0.3, 2.0
MIN_OBJECT_SCALE, MAX_OBJECT_SCALE = 0.6, 1.6
MIN_DENSITY, MAX_DENSITY = 0.5, 1.8
MIN_TRAIL_LENGTH, MAX_TRAIL_LENGTH = 0.0, 1.0
MIN_GLOW_INTENSITY, MAX_GLOW_INTENSITY = 0.0, 1.5
SUBSTEPS = 4
SOUND_SAMPLE_RATE = 44100
_PENTATONIC_FREQS = (
    261.63, 293.66, 329.63, 392.00, 440.00,
    523.25, 587.33, 659.25, 783.99, 880.00,
)
_SPEED_MULT = {"slow": 0.7, "normal": 1.0, "fast": 1.4}

SCENES: tuple[dict[str, str], ...] = (
    {
        "id": "ring_escape",
        "name": "Побег из колец",
        "description": "Шар с гравитацией пробивает вращающиеся неоновые кольца с прорезями; искры и новые кольца.",
    },
    {
        "id": "growing_bounce",
        "name": "Растущий отскок",
        "description": "Шар прыгает по неоновой арене, растёт, меняет цвет и играет восходящую ноту на каждом касании.",
    },
    {
        "id": "territory_clash",
        "name": "Схватка за территорию",
        "description": "2–4 светящихся шара захватывают клетки на тёмной сетке; столкновения забирают чужую территорию.",
    },
    {
        "id": "pendulum_wave",
        "name": "Волна маятников",
        "description": "15 неоновых маятников с фазовым сдвигом рисуют плавные дуги и вспыхивают на крайних точках.",
    },
    {
        "id": "marble_cascade",
        "name": "Каскад шаров",
        "description": "Шары падают через сетку неоновых пинов: пины вспыхивают при касании, шары оставляют шлейфы.",
    },
)
SCENES_BY_ID: dict[str, dict[str, str]] = {s["id"]: s for s in SCENES}
SCENE_IDS: frozenset[str] = frozenset(SCENES_BY_ID)

PALETTES: tuple[dict[str, Any], ...] = (
    {
        "id": "cyberpunk",
        "name": "Киберпанк",
        "description": "Неоновый циан и маджента на глубоком тёмно-синем фоне",
        "preview_colors": ["#00F0FF", "#FF2BD6", "#7B61FF"],
        "colors": ("#00F0FF", "#FF2BD6", "#7B61FF"),
        "bg": "#040813",
        "bg_accent": "#0A1A33",
    },
    {
        "id": "synthwave",
        "name": "Синтвейв",
        "description": "Закатный оранж, фиолет и розовый неон",
        "preview_colors": ["#FF8A3D", "#B34DFF", "#FF4FA3"],
        "colors": ("#FF8A3D", "#B34DFF", "#FF4FA3"),
        "bg": "#10061A",
        "bg_accent": "#2A0F3A",
    },
    {
        "id": "acid",
        "name": "Кислота",
        "description": "Кислотный лайм, изумруд и электрический жёлто-зелёный",
        "preview_colors": ["#A8FF3E", "#2BFF9A", "#E2FF5A"],
        "colors": ("#A8FF3E", "#2BFF9A", "#E2FF5A"),
        "bg": "#04120C",
        "bg_accent": "#0B2A18",
    },
    {
        "id": "ice",
        "name": "Лёд",
        "description": "Ледяной синий, белый и прозрачный циан",
        "preview_colors": ["#65D8FF", "#FFFFFF", "#4F8CFF"],
        "colors": ("#65D8FF", "#FFFFFF", "#4F8CFF"),
        "bg": "#050A16",
        "bg_accent": "#10213D",
    },
    {
        "id": "gold",
        "name": "Золото",
        "description": "Золото, янтарь и тёплый кремовый блик",
        "preview_colors": ["#FFD166", "#FF9F1C", "#FFF1C1"],
        "colors": ("#FFD166", "#FF9F1C", "#FFF1C1"),
        "bg": "#120B04",
        "bg_accent": "#2B1A08",
    },
    {
        "id": "pastel",
        "name": "Пастель",
        "description": "Мягкий пастельный неон: розовый, лаванда и мята",
        "preview_colors": ["#FF9FD8", "#B9A7FF", "#8CF5D2"],
        "colors": ("#FF9FD8", "#B9A7FF", "#8CF5D2"),
        "bg": "#0B0914",
        "bg_accent": "#1C1730",
    },
)
PALETTES_BY_ID: dict[str, dict[str, Any]] = {p["id"]: p for p in PALETTES}
PALETTE_IDS: frozenset[str] = frozenset(PALETTES_BY_ID)

# Старые id встроенных пресетов -> (сцена, палитра). Порядок и сами id не меняем.
LEGACY_PRESET_MAP: dict[str, tuple[str, str]] = {
    "ring_escape": ("ring_escape", "cyberpunk"),
    "duplicator_traps": ("territory_clash", "synthwave"),
    "spike_shaft": ("marble_cascade", "acid"),
    "spiral_pipe": ("pendulum_wave", "gold"),
    "breaker_cluster": ("marble_cascade", "ice"),
    "laser_battle": ("territory_clash", "pastel"),
    "core_rings": ("ring_escape", "gold"),
    "neon_rings": ("pendulum_wave", "ice"),
}


class RetentionGenerationCancelled(RuntimeError):
    """Генерация залипалки отменена пользователем."""


# --------------------------------------------------------------------------- palette helpers
def _hex_to_bgr(value: str) -> tuple[int, int, int]:
    raw = str(value or "").strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(ch * 2 for ch in raw)
    if len(raw) != 6:
        return (255, 255, 255)
    try:
        r = int(raw[0:2], 16)
        g = int(raw[2:4], 16)
        b = int(raw[4:6], 16)
    except ValueError:
        return (255, 255, 255)
    return (b, g, r)


def _scale_bgr(color: tuple[int, int, int], scale: float) -> tuple[int, int, int]:
    k = max(0.0, float(scale))
    return (
        max(0, min(255, int(color[0] * k))),
        max(0, min(255, int(color[1] * k))),
        max(0, min(255, int(color[2] * k))),
    )


def _mix_bgr(color: tuple[int, int, int], target: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    k = max(0.0, min(1.0, float(t)))
    return (
        int(color[0] * (1.0 - k) + target[0] * k),
        int(color[1] * (1.0 - k) + target[1] * k),
        int(color[2] * (1.0 - k) + target[2] * k),
    )


@dataclass(frozen=True)
class _Palette:
    id: str
    name: str
    colors: tuple[tuple[int, int, int], ...]
    bg: tuple[int, int, int]
    bg_accent: tuple[int, int, int]


@lru_cache(maxsize=16)
def _resolve_palette(palette_id: str) -> _Palette:
    raw = PALETTES_BY_ID.get(str(palette_id or "").strip())
    if raw is None:
        raise ValueError(f"Неизвестная палитра залипалки: '{palette_id}'")
    return _Palette(
        id=str(raw["id"]),
        name=str(raw["name"]),
        colors=tuple(_hex_to_bgr(c) for c in raw["colors"]),
        bg=_hex_to_bgr(str(raw["bg"])),
        bg_accent=_hex_to_bgr(str(raw["bg_accent"])),
    )


def _resolve_scene(scene_id: str) -> str:
    key = str(scene_id or "").strip()
    if key not in SCENES_BY_ID:
        raise ValueError(f"Неизвестная сцена залипалки: '{scene_id}'")
    return key


def list_scenes() -> list[dict[str, str]]:
    return [dict(s) for s in SCENES]


def list_palettes() -> list[dict[str, Any]]:
    return [
        {
            "id": p["id"],
            "name": p["name"],
            "description": p["description"],
            "preview_colors": list(p["preview_colors"]),
        }
        for p in PALETTES
    ]


def generator_meta() -> dict[str, Any]:
    return {
        "version": GENERATOR_VERSION,
        "scenes": list_scenes(),
        "palettes": list_palettes(),
        "params": {
            "duration_sec": {"min": MIN_DURATION_SEC, "max": MAX_DURATION_SEC, "default": DEFAULT_DURATION_SEC},
            "fps": {"options": [30, 60], "default": DEFAULT_FPS},
            "speed": {
                "options": [
                    {"id": "slow", "label": "Медленно"},
                    {"id": "normal", "label": "Обычно"},
                    {"id": "fast", "label": "Быстро"},
                ],
                "default": DEFAULT_SPEED,
            },
            "aspect": {
                "options": [
                    {"id": "half", "label": "Под нижнюю половину", "width": 1080, "height": 960},
                    {"id": "full", "label": "На весь экран 9:16", "width": 1080, "height": 1920},
                ],
                "default": DEFAULT_ASPECT,
            },
            "sound_enabled": {"default": DEFAULT_SOUND_ENABLED},
            "sound_volume": {"min": 0.0, "max": 1.0, "default": DEFAULT_SOUND_VOLUME},
            "speed_mult": {"min": MIN_SPEED_MULT, "max": MAX_SPEED_MULT, "default": DEFAULT_SPEED_MULT},
            "gravity": {"min": MIN_GRAVITY, "max": MAX_GRAVITY, "default": DEFAULT_GRAVITY},
            "object_scale": {"min": MIN_OBJECT_SCALE, "max": MAX_OBJECT_SCALE, "default": DEFAULT_OBJECT_SCALE},
            "density": {"min": MIN_DENSITY, "max": MAX_DENSITY, "default": DEFAULT_DENSITY},
            "trail_length": {"min": MIN_TRAIL_LENGTH, "max": MAX_TRAIL_LENGTH, "default": DEFAULT_TRAIL_LENGTH},
            "glow_intensity": {"min": MIN_GLOW_INTENSITY, "max": MAX_GLOW_INTENSITY, "default": DEFAULT_GLOW_INTENSITY},
            "seed": {"optional": True},
            "name": {"optional": True, "max_len": 80},
        },
    }


def _parse_ranged_float(value: Any, name: str, lo: float, hi: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Параметр {name} должен быть числом от {lo} до {hi}") from exc
    if not math.isfinite(parsed) or parsed < lo or parsed > hi:
        raise ValueError(f"Параметр {name} должен быть в диапазоне от {lo} до {hi}")
    return parsed


def clamp_range(value: Any, default: float, lo: float, hi: float) -> float:
    """Безопасно приводит значение к диапазону (для внутренних вызовов сцен)."""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(parsed):
        return float(default)
    return max(lo, min(hi, parsed))


def wrap_angle(angle: float) -> float:
    """Нормализует угол в диапазон [-pi, pi)."""
    return (float(angle) + math.pi) % (2.0 * math.pi) - math.pi


def validate_generation_params(
    *,
    scene: str = "ring_escape",
    palette: str = "cyberpunk",
    duration_sec: float = DEFAULT_DURATION_SEC,
    fps: int = DEFAULT_FPS,
    speed: str = DEFAULT_SPEED,
    aspect: str = DEFAULT_ASPECT,
    sound_enabled: bool = DEFAULT_SOUND_ENABLED,
    sound_volume: float = DEFAULT_SOUND_VOLUME,
    speed_mult: float | None = None,
    gravity: float = DEFAULT_GRAVITY,
    object_scale: float = DEFAULT_OBJECT_SCALE,
    density: float = DEFAULT_DENSITY,
    trail_length: float = DEFAULT_TRAIL_LENGTH,
    glow_intensity: float = DEFAULT_GLOW_INTENSITY,
    seed: int | None = None,
    name: str | None = None,
) -> dict[str, Any]:
    """Валидирует и нормализует параметры генерации; при ошибке бросает ValueError."""
    scene_id = _resolve_scene(scene)
    palette_id = str(palette or "").strip()
    if palette_id not in PALETTE_IDS:
        raise ValueError(f"Неизвестная палитра залипалки: '{palette}'")
    try:
        dur = float(duration_sec)
    except (TypeError, ValueError) as exc:
        raise ValueError("Длительность должна быть числом от 10 до 90 секунд") from exc
    if not math.isfinite(dur) or dur < MIN_DURATION_SEC or dur > MAX_DURATION_SEC:
        raise ValueError(f"Длительность должна быть от {int(MIN_DURATION_SEC)} до {int(MAX_DURATION_SEC)} секунд")
    try:
        fps_val = int(fps)
    except (TypeError, ValueError) as exc:
        raise ValueError("FPS должен быть 30 или 60") from exc
    if fps_val not in (30, 60):
        raise ValueError("FPS должен быть 30 или 60")
    speed_id = str(speed or "").strip()
    if speed_id not in _SPEED_MULT:
        raise ValueError("Скорость должна быть slow, normal или fast")
    aspect_id = str(aspect or "").strip()
    if aspect_id not in ASPECT_SIZES:
        raise ValueError("Формат должен быть half или full")
    if not isinstance(sound_enabled, bool):
        if isinstance(sound_enabled, str):
            sound_enabled = sound_enabled.strip().lower() not in ("0", "false", "off", "no", "")
        else:
            sound_enabled = bool(sound_enabled)
    try:
        volume = float(sound_volume)
    except (TypeError, ValueError) as exc:
        raise ValueError("Громкость звука должна быть от 0.0 до 1.0") from exc
    if not math.isfinite(volume) or volume < 0.0 or volume > 1.0:
        raise ValueError("Громкость звука должна быть от 0.0 до 1.0")
    if speed_mult is None:
        speed_mult_val = float(_SPEED_MULT[speed_id])
    else:
        speed_mult_val = _parse_ranged_float(speed_mult, "speed_mult", MIN_SPEED_MULT, MAX_SPEED_MULT)
    gravity_val = _parse_ranged_float(gravity, "gravity", MIN_GRAVITY, MAX_GRAVITY)
    object_scale_val = _parse_ranged_float(object_scale, "object_scale", MIN_OBJECT_SCALE, MAX_OBJECT_SCALE)
    density_val = _parse_ranged_float(density, "density", MIN_DENSITY, MAX_DENSITY)
    trail_length_val = _parse_ranged_float(trail_length, "trail_length", MIN_TRAIL_LENGTH, MAX_TRAIL_LENGTH)
    glow_intensity_val = _parse_ranged_float(
        glow_intensity, "glow_intensity", MIN_GLOW_INTENSITY, MAX_GLOW_INTENSITY
    )
    seed_val: int | None
    if seed is None or (isinstance(seed, str) and not seed.strip()):
        seed_val = None
    else:
        try:
            seed_val = int(seed)
        except (TypeError, ValueError) as exc:
            raise ValueError("Seed должен быть целым числом") from exc
    clean_name = str(name or "").strip()
    if len(clean_name) > 80:
        raise ValueError("Имя файла не должно превышать 80 символов")
    if any(ch in clean_name for ch in ('\x00', '\n', '\r')):
        raise ValueError("Имя файла содержит недопустимые символы")
    return {
        "scene": scene_id,
        "palette": palette_id,
        "duration_sec": dur,
        "fps": fps_val,
        "speed": speed_id,
        "speed_mult": speed_mult_val,
        "gravity": gravity_val,
        "object_scale": object_scale_val,
        "density": density_val,
        "trail_length": trail_length_val,
        "glow_intensity": glow_intensity_val,
        "aspect": aspect_id,
        "sound_enabled": sound_enabled,
        "sound_volume": volume,
        "seed": seed_val,
        "name": clean_name,
    }


# --------------------------------------------------------------------------- drawing helpers
def _neon_line(
    layer: np.ndarray,
    p0: tuple[int, int],
    p1: tuple[int, int],
    color: tuple[int, int, int],
    thickness: int,
) -> None:
    t = max(1, int(round(thickness)))
    cv2.line(layer, p0, p1, _scale_bgr(color, 0.30), max(1, int(round(t * 2.2))), cv2.LINE_AA)
    cv2.line(layer, p0, p1, color, t, cv2.LINE_AA)


def _neon_circle(
    layer: np.ndarray,
    cx: int,
    cy: int,
    radius: int,
    color: tuple[int, int, int],
    thickness: int,
) -> None:
    if radius <= 0:
        return
    t = max(1, int(round(thickness)))
    cv2.circle(layer, (int(cx), int(cy)), int(radius), _scale_bgr(color, 0.30), max(1, int(round(t * 2.2))), cv2.LINE_AA)
    cv2.circle(layer, (int(cx), int(cy)), int(radius), color, t, cv2.LINE_AA)


def _neon_arc(
    layer: np.ndarray,
    cx: int,
    cy: int,
    radius: int,
    start_deg: float,
    end_deg: float,
    color: tuple[int, int, int],
    thickness: int,
) -> None:
    if radius <= 1:
        return
    t = max(1, int(round(thickness)))
    cv2.ellipse(layer, (int(cx), int(cy)), (int(radius), int(radius)), 0.0, start_deg, end_deg,
                _scale_bgr(color, 0.30), max(1, int(round(t * 2.2))), cv2.LINE_AA)
    cv2.ellipse(layer, (int(cx), int(cy)), (int(radius), int(radius)), 0.0, start_deg, end_deg,
                color, t, cv2.LINE_AA)


def _draw_ball(
    layer: np.ndarray,
    x: float,
    y: float,
    radius: float,
    color: tuple[int, int, int],
) -> None:
    cx, cy, r = int(round(x)), int(round(y)), max(2, int(round(radius)))
    cv2.circle(layer, (cx, cy), max(2, int(round(r * 2.15))), _scale_bgr(color, 0.22), -1, cv2.LINE_AA)
    cv2.circle(layer, (cx, cy), r, color, -1, cv2.LINE_AA)
    core = _mix_bgr(color, (255, 255, 255), 0.66)
    cv2.circle(layer, (cx, cy), max(1, int(round(r * 0.46))), core, -1, cv2.LINE_AA)


@dataclass
class _Spark:
    x: float
    y: float
    px: float
    py: float
    vx: float
    vy: float
    life: float
    max_life: float
    color: tuple[int, int, int]
    size: float


class _BaseScene:
    scene_id = ""

    def __init__(
        self,
        width: int = 1080,
        height: int = 960,
        palette: str = "cyberpunk",
        seed: int = 42,
        speed: str = "normal",
        sound_enabled: bool = True,
        *,
        speed_mult: float | None = None,
        gravity: float = DEFAULT_GRAVITY,
        object_scale: float = DEFAULT_OBJECT_SCALE,
        density: float = DEFAULT_DENSITY,
        trail_length: float = DEFAULT_TRAIL_LENGTH,
        glow_intensity: float = DEFAULT_GLOW_INTENSITY,
    ) -> None:
        self.w = max(64, int(width) // 2 * 2)
        self.h = max(64, int(height) // 2 * 2)
        self.unit = min(self.w, self.h)
        self.s = self.unit / 1000.0
        self.palette = _resolve_palette(palette)
        self.colors = self.palette.colors
        self.speed = str(speed or "normal")
        if speed_mult is None:
            self.speed_mult = float(_SPEED_MULT.get(self.speed, 1.0))
        else:
            self.speed_mult = clamp_range(speed_mult, DEFAULT_SPEED_MULT, MIN_SPEED_MULT, MAX_SPEED_MULT)
        self.gravity_scale = clamp_range(gravity, DEFAULT_GRAVITY, MIN_GRAVITY, MAX_GRAVITY)
        self.object_scale = clamp_range(object_scale, DEFAULT_OBJECT_SCALE, MIN_OBJECT_SCALE, MAX_OBJECT_SCALE)
        self.density = clamp_range(density, DEFAULT_DENSITY, MIN_DENSITY, MAX_DENSITY)
        self.trail_length = clamp_range(trail_length, DEFAULT_TRAIL_LENGTH, MIN_TRAIL_LENGTH, MAX_TRAIL_LENGTH)
        self.glow_intensity = clamp_range(
            glow_intensity, DEFAULT_GLOW_INTENSITY, MIN_GLOW_INTENSITY, MAX_GLOW_INTENSITY
        )
        self.sound_enabled = bool(sound_enabled)
        self.seed = int(seed) & 0xFFFFFFFF
        self.rng = np.random.default_rng(self.seed)
        self.t = 0.0
        self.sim_t = 0.0
        self.sound_events: list[dict[str, float | int]] = []
        self.sparks: list[_Spark] = []
        self.trail_layer = np.zeros((self.h, self.w, 3), dtype=np.uint8)
        self.bg = _build_background(self.w, self.h, self.palette)
        self._spark_cap = 460

    def _color(self, idx: int) -> tuple[int, int, int]:
        return self.colors[int(idx) % len(self.colors)]

    def trail_cap(self, base_points: int = 28) -> int:
        """Максимум точек шлейфа с учётом trail_length (0 = шлейф выключен)."""
        if self.trail_length <= 0.001:
            return 0
        return max(2, int(round(float(base_points) * self.trail_length)))

    def _push_trail(self, trail: list[tuple[float, float]], x: float, y: float, base_points: int = 28) -> None:
        cap = self.trail_cap(base_points)
        if cap <= 0:
            trail.clear()
            return
        trail.append((float(x), float(y)))
        while len(trail) > cap:
            trail.pop(0)

    def _spawn_sparks(
        self,
        x: float,
        y: float,
        color: tuple[int, int, int],
        *,
        count: int = 10,
        speed: float = 220.0,
        strength: float = 1.0,
    ) -> None:
        density_factor = 0.55 + 0.45 * self.density
        n = max(1, int(round(float(count) * density_factor)))
        if len(self.sparks) + n > self._spark_cap:
            n = max(0, self._spark_cap - len(self.sparks))
        for _ in range(n):
            ang = float(self.rng.uniform(0.0, 2.0 * math.pi))
            spd = float(self.rng.uniform(0.35, 1.0)) * speed * self.s
            life = float(self.rng.uniform(0.28, 0.62))
            self.sparks.append(_Spark(
                x=float(x), y=float(y), px=float(x), py=float(y),
                vx=math.cos(ang) * spd, vy=math.sin(ang) * spd,
                life=life, max_life=life, color=color,
                size=max(1.0, (1.4 + 1.6 * strength) * self.s),
            ))

    def _advance_sparks(self, sdt: float) -> None:
        if not self.sparks:
            return
        alive: list[_Spark] = []
        gravity = 110.0 * self.s * self.gravity_scale
        drag = max(0.0, 1.0 - 1.15 * sdt)
        for sp in self.sparks:
            sp.px, sp.py = sp.x, sp.y
            sp.vx *= drag
            sp.vy = sp.vy * drag + gravity * sdt
            sp.x = max(0.0, min(float(self.w), sp.x + sp.vx * sdt))
            sp.y = max(0.0, min(float(self.h), sp.y + sp.vy * sdt))
            sp.life -= sdt
            if sp.life > 0.0:
                alive.append(sp)
        self.sparks = alive

    def _draw_sparks(self, active: np.ndarray) -> None:
        for sp in self.sparks:
            k = max(0.0, min(1.0, sp.life / max(1e-4, sp.max_life)))
            col = _scale_bgr(sp.color, 0.35 + 0.65 * k)
            p0 = (int(round(sp.px)), int(round(sp.py)))
            p1 = (int(round(sp.x)), int(round(sp.y)))
            if p0 != p1:
                cv2.line(active, p0, p1, col, max(1, int(round(sp.size * (0.5 + k)))), cv2.LINE_AA)
            cv2.circle(active, p1, max(1, int(round(sp.size * k))), col, -1, cv2.LINE_AA)

    def _record_sound(self, step: int, x: float, y: float, *, strength: float = 1.0) -> None:
        if not self.sound_enabled or len(self.sound_events) >= 4000:
            return
        pan = max(-1.0, min(1.0, (float(x) / max(1, self.w)) * 2.0 - 1.0))
        self.sound_events.append({
            "t": float(self.t),
            "pan": float(pan),
            "step": int(step),
            "strength": max(0.05, min(1.5, float(strength))),
        })

    def _draw_trail(
        self,
        trail: list[tuple[float, float]],
        color: tuple[int, int, int],
        thickness: float,
    ) -> None:
        if len(trail) < 2:
            return
        n = len(trail)
        for i in range(1, n):
            k = i / (n - 1)
            p0 = (int(round(trail[i - 1][0])), int(round(trail[i - 1][1])))
            p1 = (int(round(trail[i][0])), int(round(trail[i][1])))
            # Богатый градиент: тусклый хвост -> яркая голова с тёплым ядром.
            base_col = _scale_bgr(color, 0.12 + 0.72 * k)
            seg_col = _mix_bgr(base_col, (255, 255, 255), 0.18 * k * k)
            thick = max(1, int(round(thickness * (0.25 + 0.9 * k))))
            cv2.line(self.trail_layer, p0, p1, seg_col, thick, cv2.LINE_AA)
            if k > 0.55:
                core_p0 = (int(round((trail[i - 1][0] + trail[i][0]) * 0.5)),
                           int(round((trail[i - 1][1] + trail[i][1]) * 0.5)))
                cv2.line(self.trail_layer, core_p0, p1, _mix_bgr(color, (255, 255, 255), 0.35),
                         max(1, int(round(thick * 0.45))), cv2.LINE_AA)

    def _rotate_velocity(self, angle: float) -> None:
        """Поворачивает вектор скорости, сохраняя энергию (длину вектора)."""
        c = math.cos(angle)
        s = math.sin(angle)
        vx, vy = self.vx, self.vy  # type: ignore[attr-defined]
        self.vx = vx * c - vy * s  # type: ignore[attr-defined]
        self.vy = vx * s + vy * c  # type: ignore[attr-defined]

    def _base_frame(self) -> np.ndarray:
        return self.bg

    def _advance(self, sdt: float, rdt: float) -> None:
        raise NotImplementedError

    def _after_frame(self) -> None:
        """Визуальный хук раз в кадр (шлейфы и т.п.), вне физических подшагов."""

    def _draw(self, active: np.ndarray, trail: np.ndarray) -> None:
        raise NotImplementedError

    def warmup(self, frames: int = 36, fps: int = 30) -> None:
        dt = 1.0 / max(1, int(fps))
        sub_sdt = dt * self.speed_mult / SUBSTEPS
        sub_rdt = dt / SUBSTEPS
        for _ in range(max(0, int(frames))):
            self.t += dt
            self.sim_t += dt * self.speed_mult
            for _ in range(SUBSTEPS):
                self._advance(sub_sdt, sub_rdt)
            self._after_frame()

    def draw(self) -> np.ndarray:
        cv2.convertScaleAbs(self.trail_layer, alpha=0.82, dst=self.trail_layer)
        active = np.zeros_like(self.bg)
        self._draw(active, self.trail_layer)
        combined = cv2.add(active, self.trail_layer)
        base = self._base_frame()
        frame = cv2.add(base, combined)
        if self.glow_intensity > 0.01:
            half_w = max(1, self.w // 2)
            half_h = max(1, self.h // 2)
            small = cv2.resize(combined, (half_w, half_h), interpolation=cv2.INTER_AREA)
            sigma = max(1.4, 5.6 * self.s)
            glow_small = cv2.GaussianBlur(small, (0, 0), sigma)
            glow = cv2.resize(glow_small, (self.w, self.h), interpolation=cv2.INTER_LINEAR)
            glow = cv2.convertScaleAbs(glow, alpha=min(1.8, 0.92 * self.glow_intensity))
            frame = cv2.add(frame, glow)
        b = 2
        frame[:b, :, :] = self.bg[:b, :, :]
        frame[-b:, :, :] = self.bg[-b:, :, :]
        frame[:, :b, :] = self.bg[:, :b, :]
        frame[:, -b:, :] = self.bg[:, -b:, :]
        return frame

    def step(self, dt: float) -> np.ndarray:
        dt_val = max(1e-4, float(dt))
        self.t += dt_val
        sdt = dt_val * self.speed_mult
        self.sim_t += sdt
        sub_sdt = sdt / SUBSTEPS
        sub_rdt = dt_val / SUBSTEPS
        for _ in range(SUBSTEPS):
            self._advance(sub_sdt, sub_rdt)
        self._after_frame()
        return self.draw()


def _build_background(width: int, height: int, palette: _Palette) -> np.ndarray:
    w, h = width, height
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    cx, cy = w / 2.0, h / 2.0
    nx = (xx - cx) / max(1.0, w * 0.5)
    ny = (yy - cy) / max(1.0, h * 0.5)
    radius = np.sqrt(nx * nx + ny * ny) / 1.41421356
    base = np.array(palette.bg, dtype=np.float32)
    accent = np.array(palette.bg_accent, dtype=np.float32)
    primary = np.array(palette.colors[0], dtype=np.float32)
    secondary = np.array(palette.colors[1], dtype=np.float32)
    img = np.empty((h, w, 3), dtype=np.float32)
    center_glow = np.clip(1.0 - radius, 0.0, 1.0) ** 2.2
    for ch in range(3):
        img[..., ch] = base[ch] + accent[ch] * (0.45 * center_glow) + primary[ch] * (0.055 * center_glow)
    # тонкая геометрическая сетка
    step = max(28, int(round(min(w, h) / 12.0)))
    grid_mask = ((xx.astype(np.int32) % step) < 1) | ((yy.astype(np.int32) % step) < 1)
    grid_col = (secondary * 0.11 + primary * 0.04)
    for ch in range(3):
        channel = img[..., ch]
        channel[grid_mask] += float(grid_col[ch])
    # редкие звёзды/пылинки
    stars = np.zeros((h, w), dtype=np.float32)
    count = max(18, (w * h) // 9000)
    rng = np.random.default_rng(1337 + w + h * 3)
    ys = rng.integers(2, max(3, h - 2), size=count)
    xs = rng.integers(2, max(3, w - 2), size=count)
    stars[ys, xs] = rng.uniform(30.0, 90.0, size=count).astype(np.float32)
    for ch in range(3):
        img[..., ch] += stars * (0.35 + 0.22 * ch)
    vignette = np.clip(1.06 - 0.78 * (radius ** 2), 0.22, 1.0)
    img *= vignette[..., None]
    out = np.clip(img, 0, 255).astype(np.uint8)
    dark = _scale_bgr(palette.bg, 0.8)
    out[:2, :, :] = dark
    out[-2:, :, :] = dark
    out[:, :2, :] = dark
    out[:, -2:, :] = dark
    return out


def _neon_polyline(
    layer: np.ndarray,
    points: list[tuple[float, float]],
    color: tuple[int, int, int],
    thickness: int,
) -> None:
    if len(points) < 2:
        return
    arr = np.array([[int(round(x)), int(round(y))] for x, y in points], dtype=np.int32).reshape(-1, 1, 2)
    t = max(1, int(round(thickness)))
    cv2.polylines(layer, [arr], False, _scale_bgr(color, 0.30), max(1, int(round(t * 2.2))), cv2.LINE_AA)
    cv2.polylines(layer, [arr], False, color, t, cv2.LINE_AA)


class _RingEscapeScene(_BaseScene):
    scene_id = "ring_escape"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.cx = self.w / 2.0
        self.cy = self.h / 2.0
        self.outer_r = self.unit * 0.455
        self.ball_r = max(2.0, 15.0 * self.s * self.object_scale)
        self.ring_thick = max(2.5, 6.5 * self.s * (0.75 + 0.25 * self.object_scale))
        self.ring_expand_speed = 210.0 * self.s
        self.max_ring_r = max(
            self.ball_r * 5.0,
            self.outer_r - self.ball_r - self.ring_thick - 12.0 * self.s,
        )
        self.bx = self.cx
        self.by = self.cy - self.unit * 0.035
        ang = float(self.rng.uniform(0.0, 2.0 * math.pi))
        spd = 300.0 * self.s
        self.vx = math.cos(ang) * spd
        self.vy = math.sin(ang) * spd
        self.rings: list[dict[str, Any]] = []
        self.shockwaves: list[dict[str, Any]] = []
        self.trail: list[tuple[float, float]] = []
        self.bounce_count = 0
        self.break_count = 0
        self.last_broken_radius = 0.0
        self.target_rings = max(2, min(6, int(round(3.0 * self.density))))
        initial_count = min(5, self.target_rings + 1)
        fracs = [0.12 + (0.26 * i / max(1, initial_count - 1)) for i in range(initial_count)]
        motion_angle = math.atan2(self.vy, self.vx)
        for i, frac in enumerate(fracs):
            target = self.unit * frac
            start = max(self.ball_r * 2.5, target * 0.72)
            if i == 0:
                self._spawn_ring(
                    target=target,
                    start=min(start, target),
                    gap_center=motion_angle,
                    gap=1.05,
                    omega=float(self.rng.uniform(0.05, 0.12)) * (1.0 if self.rng.random() < 0.5 else -1.0),
                )
            else:
                self._spawn_ring(target=target, start=min(start, target))
        self._trail_base = 28

    def _spawn_ring(
        self,
        target: float | None = None,
        start: float | None = None,
        *,
        gap_center: float | None = None,
        gap: float | None = None,
        omega: float | None = None,
    ) -> None:
        if target is None:
            target = self.unit * float(self.rng.uniform(0.24, 0.38))
        target = max(self.ball_r * 2.0, min(float(target), self.max_ring_r))
        if start is None:
            start = target * 0.72
        start = max(self.ball_r * 1.6, min(float(start), target))
        if omega is None:
            omega = float(self.rng.uniform(0.35, 0.95)) * (1.0 if self.rng.random() < 0.5 else -1.0)
        if gap is None:
            gap = float(self.rng.uniform(0.55, 0.92))
        if gap_center is None:
            gap_center = float(self.rng.uniform(-math.pi, math.pi))
        self.rings.append({
            "r": float(start),
            "start": float(start),
            "target": float(target),
            "angle": wrap_angle(float(gap_center)),
            "omega": float(omega),
            "gap": float(gap),
            "color_idx": int(self.rng.integers(0, 3)),
            "flash": 0.0,
            "side": 0,
        })

    def _advance(self, sdt: float, rdt: float) -> None:
        self.vy += 85.0 * self.s * self.gravity_scale * sdt
        self.bx += self.vx * sdt
        self.by += self.vy * sdt

        for rg in self.rings:
            rg["angle"] = wrap_angle(float(rg["angle"]) + float(rg["omega"]) * sdt)
            if float(rg["r"]) < float(rg["target"]):
                rg["r"] = min(float(rg["target"]), float(rg["r"]) + self.ring_expand_speed * sdt)
            rg["flash"] = max(0.0, float(rg["flash"]) - 2.8 * rdt)

        alive_shocks: list[dict[str, Any]] = []
        for sw in self.shockwaves:
            sw["r"] = float(sw["r"]) + float(sw["speed"]) * sdt
            sw["life"] = float(sw["life"]) - rdt
            if float(sw["life"]) > 0.0:
                alive_shocks.append(sw)
        self.shockwaves = alive_shocks

        broken: list[tuple[int, float, int]] = []
        for idx, rg in enumerate(self.rings):
            R = float(rg["r"])
            if R <= 1.0:
                continue
            dx = self.bx - self.cx
            dy = self.by - self.cy
            dist = math.hypot(dx, dy)
            if dist < 1e-6:
                dx, dy, dist = 0.0, 1.0, 1e-6
            nx, ny = dx / dist, dy / dist
            side_now = 1 if dist > R else -1
            band = self.ball_r + self.ring_thick * 0.5
            near = abs(dist - R) <= band + 0.5
            theta = math.atan2(dy, dx)
            rel = wrap_angle(theta - float(rg["angle"]))
            in_gap = abs(rel) <= float(rg["gap"]) * 0.5
            if not near:
                rg["side"] = side_now
                continue
            if in_gap:
                prev_side = int(rg.get("side", 0))
                if prev_side == -1 and side_now == 1:
                    broken.append((idx, R, int(rg["color_idx"])))
                rg["side"] = side_now
                continue
            inner_contact = max(1.0, R - self.ball_r)
            outer_contact = R + self.ball_r
            if side_now < 0:
                if dist > inner_contact - 0.5:
                    self.bx = self.cx + nx * inner_contact
                    self.by = self.cy + ny * inner_contact
                    vn = self.vx * nx + self.vy * ny
                    if vn > 0.0:
                        self.vx -= 2.0 * vn * nx
                        self.vy -= 2.0 * vn * ny
                        spin = max(-0.12, min(0.12, 0.10 * float(rg["omega"])))
                        self._rotate_velocity(spin)
                        self._spawn_sparks(
                            self.bx, self.by, self._color(int(rg["color_idx"])),
                            count=5, speed=150.0, strength=0.7,
                        )
                        self._record_sound(self.bounce_count % 5, self.bx, self.by, strength=0.45)
                        self.bounce_count += 1
                    rg["flash"] = min(1.0, float(rg["flash"]) + 0.65)
                rg["side"] = -1
            else:
                if dist < outer_contact + 0.5:
                    self.bx = self.cx + nx * outer_contact
                    self.by = self.cy + ny * outer_contact
                    vn = self.vx * nx + self.vy * ny
                    if vn < 0.0:
                        self.vx -= 2.0 * vn * nx
                        self.vy -= 2.0 * vn * ny
                        spin = max(-0.12, min(0.12, 0.10 * float(rg["omega"])))
                        self._rotate_velocity(spin)
                        self._spawn_sparks(
                            self.bx, self.by, self._color(int(rg["color_idx"])),
                            count=5, speed=150.0, strength=0.7,
                        )
                        self._record_sound(self.bounce_count % 5, self.bx, self.by, strength=0.45)
                        self.bounce_count += 1
                    rg["flash"] = min(1.0, float(rg["flash"]) + 0.65)
                rg["side"] = 1

        for idx, _radius, _color_idx in sorted(broken, key=lambda item: item[0], reverse=True):
            if 0 <= idx < len(self.rings):
                self.rings.pop(idx)
        for _idx, R, color_idx in broken:
            col = self._color(color_idx)
            self.break_count += 1
            self.last_broken_radius = R
            circumference = max(6, int(round(24.0 * (0.8 + 0.2 * self.density))))
            for k in range(circumference):
                a = 2.0 * math.pi * k / circumference
                self._spawn_sparks(
                    self.cx + math.cos(a) * R,
                    self.cy + math.sin(a) * R,
                    col, count=1, speed=250.0, strength=1.0,
                )
            self.shockwaves.append({
                "x": self.cx,
                "y": self.cy,
                "r": R,
                "speed": 320.0 * self.s,
                "life": 0.55,
                "max_life": 0.55,
                "color": col,
            })
            self._record_sound(5 + (self.break_count % 5), self.bx, self.by, strength=1.0)
            # Новое кольцо плавно расширяется снаружи от лопнувшего.
            start_r = min(
                self.max_ring_r,
                max(R + self.ball_r * 2.2 + 10.0 * self.s, self.unit * 0.14),
            )
            target_r = min(self.max_ring_r, start_r + 70.0 * self.s)
            if target_r <= start_r + 4.0 * self.s:
                start_r = max(self.ball_r * 2.0, self.max_ring_r - 70.0 * self.s)
                target_r = min(self.max_ring_r, start_r + 70.0 * self.s)
            self._spawn_ring(target=target_r, start=min(start_r, target_r))

        # Внешняя круговая арена.
        dx = self.bx - self.cx
        dy = self.by - self.cy
        dist = math.hypot(dx, dy)
        limit = max(2.0, self.outer_r - self.ball_r)
        if dist > limit:
            if dist < 1e-6:
                nx, ny, dist = 0.0, -1.0, 1e-6
            else:
                nx, ny = dx / dist, dy / dist
            self.bx = self.cx + nx * limit
            self.by = self.cy + ny * limit
            vn = self.vx * nx + self.vy * ny
            if vn > 0.0:
                self.vx -= 2.0 * vn * nx
                self.vy -= 2.0 * vn * ny
                self._spawn_sparks(self.bx, self.by, self.colors[2], count=4, speed=140.0, strength=0.6)
                self._record_sound(self.bounce_count % 5, self.bx, self.by, strength=0.35)
                self.bounce_count += 1

        spd = math.hypot(self.vx, self.vy)
        min_spd = 140.0 * self.s
        if spd < min_spd:
            if spd < 1e-3:
                self.vx, self.vy = 0.0, -min_spd
            else:
                self.vx *= min_spd / spd
                self.vy *= min_spd / spd
        spd = math.hypot(self.vx, self.vy)
        cap = 1800.0 * self.s
        if spd > cap:
            self.vx *= cap / spd
            self.vy *= cap / spd

        while len(self.rings) < self.target_rings:
            self._spawn_ring()
        if len(self.rings) > self.target_rings + 2:
            self.rings = self.rings[-(self.target_rings + 2):]
        self._advance_sparks(sdt)

    def _after_frame(self) -> None:
        self._push_trail(self.trail, self.bx, self.by, self._trail_base)

    def _draw(self, active: np.ndarray, trail: np.ndarray) -> None:
        for sw in self.shockwaves:
            k = max(0.0, min(1.0, float(sw["life"]) / max(1e-4, float(sw["max_life"]))))
            col = _scale_bgr(tuple(sw["color"]), 0.25 + 0.75 * k)
            _neon_circle(
                active, int(round(float(sw["x"]))), int(round(float(sw["y"]))),
                int(round(float(sw["r"]))), col,
                max(1, int(round((2.0 + 4.0 * k) * self.s))),
            )
        for rg in self.rings:
            r = int(round(float(rg["r"])))
            if r <= 2:
                continue
            col = self._color(int(rg["color_idx"]))
            flash = float(rg["flash"])
            if flash > 0.15:
                col = _mix_bgr(col, self.colors[2], min(0.75, flash * 0.75))
            half_gap = float(rg["gap"]) * 0.5
            start_deg = math.degrees(float(rg["angle"]) + half_gap)
            end_deg = math.degrees(float(rg["angle"]) + 2.0 * math.pi - half_gap)
            _neon_arc(
                active, int(round(self.cx)), int(round(self.cy)), r, start_deg, end_deg,
                col, max(2, int(round(self.ring_thick))),
            )
            for edge in (float(rg["angle"]) - half_gap, float(rg["angle"]) + half_gap):
                ex = self.cx + math.cos(edge) * float(rg["r"])
                ey = self.cy + math.sin(edge) * float(rg["r"])
                cv2.circle(
                    active, (int(round(ex)), int(round(ey))),
                    max(2, int(round(4.4 * self.s))),
                    _mix_bgr(col, (255, 255, 255), 0.55), -1, cv2.LINE_AA,
                )
        self._draw_trail(self.trail, self.colors[1], 7.0 * self.s)
        self._draw_sparks(active)
        ball_col = _mix_bgr(self.colors[0], (255, 255, 255), 0.25)
        _draw_ball(active, self.bx, self.by, self.ball_r, ball_col)


class _GrowingBounceScene(_BaseScene):
    scene_id = "growing_bounce"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.cx = self.w / 2.0
        self.cy = self.h / 2.0
        self.arena_r = min(self.w, self.h) * 0.44
        self.arena_radius = self.arena_r
        self.base_r = max(2.0, 15.0 * self.s * self.object_scale)
        self.r = self.base_r
        self.max_r = min(52.0 * self.s * self.object_scale, self.arena_r * 0.30)
        if self.max_r <= self.base_r * 1.05:
            self.max_r = self.base_r * 1.5
        self.growth_rate = 1.07
        self.x = self.cx
        self.y = self.cy - self.arena_r * 0.35
        ang = float(self.rng.uniform(-0.75, -0.25))
        spd = 320.0 * self.s
        self.vx = math.cos(ang) * spd
        if abs(self.vx) < 120.0 * self.s:
            self.vx = 160.0 * self.s * (1.0 if self.rng.random() < 0.5 else -1.0)
        self.vy = math.sin(ang) * spd
        self.gravity = 1050.0 * self.s
        self.color_idx = 0
        self.bounce_count = 0
        self.explode_count = 0
        self.trail: list[tuple[float, float]] = []
        self.ball_flash = 0.0
        self.impact_angle = 0.0
        self.impact_flash = 0.0
        self._trail_base = 30

    def _explode(self) -> None:
        self.explode_count += 1
        ex, ey = self.x, self.y
        for k in range(3):
            self._spawn_sparks(ex, ey, self._color(k), count=20, speed=300.0, strength=1.15)
        self.r = self.base_r
        self.color_idx = (self.color_idx + 1) % len(self.colors)
        self.ball_flash = 1.0
        self._record_sound(self.bounce_count % len(_PENTATONIC_FREQS), ex, ey, strength=1.0)

    def _bounce(self, nx: float, ny: float, sound_strength: float = 0.9) -> None:
        self.bounce_count += 1
        self.color_idx = (self.color_idx + 1) % len(self.colors)
        self.ball_flash = 1.0
        self.impact_angle = math.atan2(ny, nx)
        self.impact_flash = 1.0
        if self.r >= self.max_r - 1e-6:
            self._explode()
            return
        grown = self.r * self.growth_rate + 0.35 * self.s
        if grown >= self.max_r - 1e-6:
            self.r = self.max_r
            self._spawn_sparks(self.x, self.y, self._color(self.color_idx), count=14, speed=230.0, strength=1.0)
            self._record_sound(self.bounce_count % len(_PENTATONIC_FREQS), self.x, self.y, strength=sound_strength)
            self._explode()
        else:
            self.r = grown
            self._spawn_sparks(self.x, self.y, self._color(self.color_idx), count=9, speed=190.0, strength=0.85)
            self._record_sound(self.bounce_count % len(_PENTATONIC_FREQS), self.x, self.y, strength=sound_strength)

    def _advance(self, sdt: float, rdt: float) -> None:
        self.vy += self.gravity * self.gravity_scale * sdt
        self.x += self.vx * sdt
        self.y += self.vy * sdt
        self.ball_flash = max(0.0, self.ball_flash - 2.8 * rdt)
        self.impact_flash = max(0.0, self.impact_flash - 3.0 * rdt)
        dx = self.x - self.cx
        dy = self.y - self.cy
        dist = math.hypot(dx, dy)
        limit = max(1.0, self.arena_r - self.r)
        if dist > limit:
            if dist < 1e-6:
                nx, ny, dist = 0.0, -1.0, 1e-6
            else:
                nx, ny = dx / dist, dy / dist
            self.x = self.cx + nx * limit
            self.y = self.cy + ny * limit
            vn = self.vx * nx + self.vy * ny
            if vn > 0.0:
                self.vx -= 2.0 * vn * nx
                self.vy -= 2.0 * vn * ny
                spin = float(self.rng.uniform(-0.08, 0.08))
                c = math.cos(spin)
                s = math.sin(spin)
                vx0, vy0 = self.vx, self.vy
                self.vx = vx0 * c - vy0 * s
                self.vy = vx0 * s + vy0 * c
                spd = math.hypot(self.vx, self.vy)
                min_spd = 170.0 * self.s
                if spd < min_spd:
                    if spd < 1e-6:
                        self.vx, self.vy = -nx * min_spd, -ny * min_spd
                    else:
                        self.vx *= min_spd / spd
                        self.vy *= min_spd / spd
                spd = math.hypot(self.vx, self.vy)
                cap = 1800.0 * self.s
                if spd > cap:
                    self.vx *= cap / spd
                    self.vy *= cap / spd
                self._bounce(nx, ny, 0.9)
                # После роста радиуса удерживаем шар ровно внутри арены.
                self.x = self.cx + nx * max(1.0, self.arena_r - self.r)
                self.y = self.cy + ny * max(1.0, self.arena_r - self.r)
        self._advance_sparks(sdt)

    def _after_frame(self) -> None:
        self._push_trail(self.trail, self.x, self.y, self._trail_base)

    def _draw(self, active: np.ndarray, trail: np.ndarray) -> None:
        cx, cy, R = int(round(self.cx)), int(round(self.cy)), int(round(self.arena_r))
        thick = max(2, int(round(6.0 * self.s * (0.8 + 0.2 * self.object_scale))))
        _neon_circle(active, cx, cy, R, self.colors[0], thick)
        inner_r = max(2, R - int(round(12.0 * self.s)))
        _neon_circle(active, cx, cy, inner_r, _scale_bgr(self.colors[2], 0.78), max(1, thick // 2))
        if self.impact_flash > 0.02:
            half = 0.35 + 0.35 * self.impact_flash
            start_deg = math.degrees(self.impact_angle - half)
            end_deg = math.degrees(self.impact_angle + half)
            flash_col = _mix_bgr(self.colors[2], (255, 255, 255), min(0.8, self.impact_flash))
            _neon_arc(active, cx, cy, R, start_deg, end_deg, flash_col,
                      max(3, int(round((7.0 + 6.0 * self.impact_flash) * self.s))))
        ball_col = self._color(self.color_idx)
        if self.ball_flash > 0.1:
            ball_col = _mix_bgr(ball_col, (255, 255, 255), min(0.7, self.ball_flash * 0.65))
        self._draw_trail(self.trail, ball_col, 8.5 * self.s)
        self._draw_sparks(active)
        _draw_ball(active, self.x, self.y, self.r, ball_col)


class _TerritoryClashScene(_BaseScene):
    scene_id = "territory_clash"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.cols = 12
        self.rows = max(6, min(24, int(round(12.0 * self.h / max(1, self.w)))))
        self.cw = self.w / self.cols
        self.ch = self.h / self.rows
        self.owner = np.full((self.rows, self.cols), -1, dtype=np.int16)
        self.cell_flash = np.zeros((self.rows, self.cols), dtype=np.float32)
        count = max(2, min(4, int(round(2.0 + (self.density - 0.5) * 1.5))))
        self.ball_count = count
        self.ball_r = max(2.0, 17.0 * self.s * self.object_scale)
        self.balls: list[dict[str, Any]] = []
        for i in range(count):
            ang = 2.0 * math.pi * i / count + 0.4
            bx = self.w * 0.5 + math.cos(ang) * self.unit * 0.22
            by = self.h * 0.5 + math.sin(ang) * self.unit * 0.22
            bx = max(self.ball_r + 1.0, min(self.w - self.ball_r - 1.0, bx))
            by = max(self.ball_r + 1.0, min(self.h - self.ball_r - 1.0, by))
            dir_ang = ang + math.pi * 0.5 + float(self.rng.uniform(-0.35, 0.35))
            spd = 230.0 * self.s
            self.balls.append({
                "x": float(bx),
                "y": float(by),
                "vx": math.cos(dir_ang) * spd,
                "vy": math.sin(dir_ang) * spd,
                "color_idx": i % len(self.colors),
                "flash": 0.0,
                "claim_cd": 0.0,
                "trail": [],
            })
        self.changes_count = 0
        self.cell_bounces = 0
        self.wall_bounces = 0
        self.ball_collisions = 0
        self._trail_base = 28
        for idx, ball in enumerate(self.balls):
            self._claim_unowned(self._cell_of(float(ball["x"]), float(ball["y"])), idx, radius=1)
        self.changes_count = 0

    def _cell_of(self, x: float, y: float) -> tuple[int, int]:
        col = max(0, min(self.cols - 1, int(x / max(1e-6, self.cw))))
        row = max(0, min(self.rows - 1, int(y / max(1e-6, self.ch))))
        return col, row

    def _owner_color(self, owner_idx: int) -> tuple[int, int, int]:
        if owner_idx < 0:
            return (40, 40, 40)
        if 0 <= owner_idx < len(self.balls):
            return self._color(int(self.balls[owner_idx]["color_idx"]))
        return self._color(owner_idx)

    def _claim_unowned(self, cell: tuple[int, int], owner_idx: int, radius: int = 1) -> int:
        col, row = cell
        claimed = 0
        for rr in range(max(0, row - radius), min(self.rows, row + radius + 1)):
            for cc in range(max(0, col - radius), min(self.cols, col + radius + 1)):
                if int(self.owner[rr, cc]) == -1:
                    self.owner[rr, cc] = owner_idx
                    self.cell_flash[rr, cc] = max(float(self.cell_flash[rr, cc]), 0.35)
                    claimed += 1
        if claimed:
            self.changes_count += claimed
        return claimed

    def _clamp_ball_in_frame(self, ball: dict[str, Any]) -> None:
        r = self.ball_r
        if float(ball["x"]) < r:
            ball["x"] = r
            if float(ball["vx"]) < 0.0:
                ball["vx"] = abs(float(ball["vx"]))
                self.wall_bounces += 1
        elif float(ball["x"]) > self.w - r:
            ball["x"] = self.w - r
            if float(ball["vx"]) > 0.0:
                ball["vx"] = -abs(float(ball["vx"]))
                self.wall_bounces += 1
        if float(ball["y"]) < r:
            ball["y"] = r
            if float(ball["vy"]) < 0.0:
                ball["vy"] = abs(float(ball["vy"]))
                self.wall_bounces += 1
        elif float(ball["y"]) > self.h - r:
            ball["y"] = self.h - r
            if float(ball["vy"]) > 0.0:
                ball["vy"] = -abs(float(ball["vy"]))
                self.wall_bounces += 1

    def _bounce_enemy_cell(self, idx: int, ball: dict[str, Any], col: int, row: int) -> None:
        x0 = col * self.cw
        x1 = x0 + self.cw
        y0 = row * self.ch
        y1 = y0 + self.ch
        x = float(ball["x"])
        y = float(ball["y"])
        d_left = x - x0
        d_right = x1 - x
        d_top = y - y0
        d_bottom = y1 - y
        nearest = min(d_left, d_right, d_top, d_bottom)
        if nearest == d_left:
            nx, ny = -1.0, 0.0
            x = x0 - self.ball_r
        elif nearest == d_right:
            nx, ny = 1.0, 0.0
            x = x1 + self.ball_r
        elif nearest == d_top:
            nx, ny = 0.0, -1.0
            y = y0 - self.ball_r
        else:
            nx, ny = 0.0, 1.0
            y = y1 + self.ball_r
        x = max(self.ball_r, min(self.w - self.ball_r, x))
        y = max(self.ball_r, min(self.h - self.ball_r, y))
        ball["x"] = x
        ball["y"] = y
        vx = float(ball["vx"])
        vy = float(ball["vy"])
        vn = vx * nx + vy * ny
        if vn < 0.0:
            vx -= 2.0 * vn * nx
            vy -= 2.0 * vn * ny
        if vx * nx + vy * ny <= 0.0:
            vx += nx * 40.0 * self.s
            vy += ny * 40.0 * self.s
        spd = math.hypot(vx, vy)
        cap = 1500.0 * self.s
        if spd > cap:
            vx *= cap / spd
            vy *= cap / spd
        ball["vx"] = vx
        ball["vy"] = vy
        self.owner[row, col] = idx
        self.cell_flash[row, col] = 1.0
        self.changes_count += 1
        self.cell_bounces += 1
        ball["flash"] = 1.0
        self._spawn_sparks(x, y, self._owner_color(idx), count=5, speed=150.0, strength=0.65)
        self._record_sound(8, x, y, strength=0.35)

    def _advance(self, sdt: float, rdt: float) -> None:
        np.maximum(self.cell_flash - 3.2 * rdt, 0.0, out=self.cell_flash)
        r = self.ball_r
        for idx, ball in enumerate(self.balls):
            ball["x"] = float(ball["x"]) + float(ball["vx"]) * sdt
            ball["y"] = float(ball["y"]) + float(ball["vy"]) * sdt
            ball["flash"] = max(0.0, float(ball["flash"]) - 3.2 * rdt)
            ball["claim_cd"] = max(0.0, float(ball["claim_cd"]) - rdt)
            self._clamp_ball_in_frame(ball)
            cell = self._cell_of(float(ball["x"]), float(ball["y"]))
            own = int(self.owner[cell[1], cell[0]])
            if own >= 0 and own != idx:
                self._bounce_enemy_cell(idx, ball, cell[0], cell[1])
            elif float(ball["claim_cd"]) <= 0.0:
                self._claim_unowned(cell, idx, radius=1)
                ball["claim_cd"] = 0.11
        n = len(self.balls)
        for i in range(n):
            for j in range(i + 1, n):
                a = self.balls[i]
                b = self.balls[j]
                dx = float(b["x"]) - float(a["x"])
                dy = float(b["y"]) - float(a["y"])
                dist = math.hypot(dx, dy)
                min_d = r * 2.0
                if dist >= min_d:
                    continue
                if dist < 1e-6:
                    nx, ny, dist = 1.0, 0.0, 1e-6
                else:
                    nx, ny = dx / dist, dy / dist
                overlap = (min_d - dist) * 0.5
                a["x"] = float(a["x"]) - nx * overlap
                a["y"] = float(a["y"]) - ny * overlap
                b["x"] = float(b["x"]) + nx * overlap
                b["y"] = float(b["y"]) + ny * overlap
                self._clamp_ball_in_frame(a)
                self._clamp_ball_in_frame(b)
                rvx = float(b["vx"]) - float(a["vx"])
                rvy = float(b["vy"]) - float(a["vy"])
                vn = rvx * nx + rvy * ny
                if vn < 0.0:
                    impulse = -vn
                    a["vx"] = float(a["vx"]) - impulse * nx
                    a["vy"] = float(a["vy"]) - impulse * ny
                    b["vx"] = float(b["vx"]) + impulse * nx
                    b["vy"] = float(b["vy"]) + impulse * ny
                    self.ball_collisions += 1
                a["flash"] = 1.0
                b["flash"] = 1.0
                mid_x = (float(a["x"]) + float(b["x"])) * 0.5
                mid_y = (float(a["y"]) + float(b["y"])) * 0.5
                cell = self._cell_of(mid_x, mid_y)
                stolen = 0
                for rr in range(max(0, cell[1] - 2), min(self.rows, cell[1] + 3)):
                    for cc in range(max(0, cell[0] - 2), min(self.cols, cell[0] + 3)):
                        prev = int(self.owner[rr, cc])
                        if prev == j:
                            self.owner[rr, cc] = i
                            self.cell_flash[rr, cc] = 1.0
                            stolen += 1
                        elif prev == i and (rr + cc) % 2 == 0:
                            self.owner[rr, cc] = j
                            self.cell_flash[rr, cc] = 1.0
                            stolen += 1
                if stolen > 0:
                    self.changes_count += stolen
                    self._spawn_sparks(
                        mid_x, mid_y,
                        _mix_bgr(self._owner_color(i), self._owner_color(j), 0.5),
                        count=12, speed=230.0, strength=1.0,
                    )
                    self._record_sound((i + j) % len(_PENTATONIC_FREQS), mid_x, mid_y, strength=0.9)
        self._advance_sparks(sdt)

    def _after_frame(self) -> None:
        for ball in self.balls:
            self._push_trail(ball["trail"], float(ball["x"]), float(ball["y"]), self._trail_base)

    def _draw(self, active: np.ndarray, trail: np.ndarray) -> None:
        for rr in range(self.rows):
            for cc in range(self.cols):
                own = int(self.owner[rr, cc])
                flash = float(self.cell_flash[rr, cc])
                x0 = int(round(cc * self.cw))
                y0 = int(round(rr * self.ch))
                x1 = int(round((cc + 1) * self.cw))
                y1 = int(round((rr + 1) * self.ch))
                if own >= 0:
                    col = self._owner_color(own)
                    fill = _scale_bgr(col, 0.10)
                    if flash > 0.02:
                        fill = _mix_bgr(fill, _mix_bgr(col, (255, 255, 255), 0.35), min(1.0, flash))
                    cv2.rectangle(active, (x0 + 1, y0 + 1), (x1 - 1, y1 - 1), fill, -1)
                if cc + 1 < self.cols:
                    right_own = int(self.owner[rr, cc + 1])
                    if own != right_own:
                        edge_col = _scale_bgr(self._owner_color(own if own >= 0 else right_own), 0.62)
                        cv2.line(active, (x1, y0), (x1, y1), edge_col,
                                 max(1, int(round(1.8 * self.s))), cv2.LINE_AA)
                if rr + 1 < self.rows:
                    down_own = int(self.owner[rr + 1, cc])
                    if own != down_own:
                        edge_col = _scale_bgr(self._owner_color(own if own >= 0 else down_own), 0.62)
                        cv2.line(active, (x0, y1), (x1, y1), edge_col,
                                 max(1, int(round(1.8 * self.s))), cv2.LINE_AA)
        grid_dim = _scale_bgr(self.colors[2], 0.16)
        for cc in range(1, self.cols):
            x = int(round(cc * self.cw))
            cv2.line(active, (x, 0), (x, self.h), grid_dim, 1, cv2.LINE_AA)
        for rr in range(1, self.rows):
            y = int(round(rr * self.ch))
            cv2.line(active, (0, y), (self.w, y), grid_dim, 1, cv2.LINE_AA)
        for idx, ball in enumerate(self.balls):
            col = self._owner_color(idx)
            if float(ball["flash"]) > 0.15:
                col = _mix_bgr(col, (255, 255, 255), min(0.65, float(ball["flash"]) * 0.6))
            self._draw_trail(ball["trail"], col, 7.0 * self.s)
            _draw_ball(active, float(ball["x"]), float(ball["y"]), self.ball_r, col)
        self._draw_sparks(active)


class _PendulumWaveScene(_BaseScene):
    scene_id = "pendulum_wave"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.margin = max(8.0, 15.0 * self.s * self.object_scale + 6.0 * self.s)
        self.x0 = self.w * 0.19
        self.x1 = self.w * 0.81
        self.pivot_y = max(self.margin + 14.0 * self.s, self.h * 0.12)
        self.bob_r = max(1.5, 15.0 * self.s * self.object_scale)
        swing_avail = max(8.0, min(self.x0 - self.margin, self.w - self.margin - self.x1))
        max_drop = max(20.0, self.h - self.margin - self.pivot_y - self.bob_r * 1.4)
        self.length = max(10.0, min(self.h * 0.66, max_drop * 0.80))
        max_sin = max(0.05, min(0.95, swing_avail * 0.94 / self.length))
        self.amplitude = min(0.56, math.asin(max_sin))
        self.count = max(8, min(20, int(round(15.0 * self.density))))
        self.f0 = 0.35
        self.df = 0.045
        self.wave_count = 2 if self.density < 1.25 else 3
        self.wave_lines = self.wave_count
        self.items: list[dict[str, Any]] = []
        for i in range(self.count):
            frac = i / max(1, self.count - 1)
            px = self.x0 + (self.x1 - self.x0) * frac
            theta0 = self._theta_at(i, 0.0)
            self.items.append({
                "px": float(px),
                "py": float(self.pivot_y),
                "color_idx": i % len(self.colors),
                "flash": 0.0,
                "prev_theta": float(theta0),
                "theta": float(theta0),
                "trail": [],
            })
        self._trail_base = 28
        self.wave_amp = max(2.0, self.h * 0.022)
        avail_top = self.pivot_y + self.length + self.margin + self.wave_amp
        avail_bottom = self.h - self.margin - self.wave_amp
        self.wave_center = (avail_top + avail_bottom) * 0.5 if avail_top <= avail_bottom else self.h * 0.5

    def _theta_at(self, i: int, t: float | None = None) -> float:
        tt = self.sim_t if t is None else float(t)
        freq = self.f0 + float(i) * self.df
        return self.amplitude * math.cos(2.0 * math.pi * freq * tt)

    def _bob_pos(self, item: dict[str, Any], theta: float | None = None) -> tuple[float, float]:
        th = float(item["theta"]) if theta is None else float(theta)
        bx = float(item["px"]) + math.sin(th) * self.length
        by = float(item["py"]) + math.cos(th) * self.length
        return bx, by

    def _advance(self, sdt: float, rdt: float) -> None:
        threshold = self.amplitude * 0.93
        for i, item in enumerate(self.items):
            prev = float(item["theta"])
            theta = self._theta_at(i)
            item["prev_theta"] = prev
            item["theta"] = theta
            item["flash"] = max(0.0, float(item["flash"]) - 2.8 * rdt)
            if abs(theta) >= threshold and abs(prev) < threshold:
                item["flash"] = 1.0
                bx, by = self._bob_pos(item, theta)
                self._spawn_sparks(bx, by, self._color(int(item["color_idx"])), count=7, speed=150.0, strength=0.7)
                self._record_sound(i % len(_PENTATONIC_FREQS), bx, by, strength=0.5)
        self._advance_sparks(sdt)

    def _after_frame(self) -> None:
        for item in self.items:
            bx, by = self._bob_pos(item)
            self._push_trail(item["trail"], bx, by, self._trail_base)

    def _draw(self, active: np.ndarray, trail: np.ndarray) -> None:
        # 2–3 бегущие неоновые волны в нижней зоне.
        x_left = max(self.margin, 0.0)
        x_right = min(self.w - self.margin, float(self.w))
        span = max(1.0, x_right - x_left)
        samples = 36
        for k in range(self.wave_count):
            pts: list[tuple[float, float]] = []
            cycles = 1.8 + 0.35 * k
            for j in range(samples + 1):
                nx = j / samples
                x = x_left + span * nx
                phase = 2.0 * math.pi * (cycles * nx + self.sim_t * 0.55) + k * 2.0 * math.pi / max(1, self.wave_count)
                y = self.wave_center + self.wave_amp * math.sin(phase)
                pts.append((x, y))
            _neon_polyline(active, pts, self._color(k), max(1, int(round((2.2 + 0.5 * k) * self.s))))
        beam_col = _scale_bgr(self.colors[0], 0.7)
        beam_x0 = max(self.margin, self.x0 - 28.0 * self.s)
        beam_x1 = min(self.w - self.margin, self.x1 + 28.0 * self.s)
        _neon_line(active, (int(round(beam_x0)), int(round(self.pivot_y))),
                   (int(round(beam_x1)), int(round(self.pivot_y))), beam_col,
                   max(2, int(round(3.5 * self.s))))
        amp_deg = math.degrees(self.amplitude)
        for item in self.items:
            col = self._color(int(item["color_idx"]))
            px, py = float(item["px"]), float(item["py"])
            theta = float(item["theta"])
            bx, by = self._bob_pos(item, theta)
            _neon_arc(active, int(round(px)), int(round(py)), int(round(self.length)),
                      90.0 - amp_deg, 90.0 + amp_deg, _scale_bgr(col, 0.24),
                      max(1, int(round(1.6 * self.s))))
            _neon_line(active, (int(round(px)), int(round(py))), (int(round(bx)), int(round(by))),
                       _scale_bgr(col, 0.64), max(1, int(round(2.4 * self.s))))
            cv2.circle(active, (int(round(px)), int(round(py))),
                       max(2, int(round(4.2 * self.s))), col, -1, cv2.LINE_AA)
            self._draw_trail(item["trail"], col, 5.0 * self.s)
            flash = float(item["flash"])
            bob_col = _mix_bgr(col, (255, 255, 255), min(0.7, flash * 0.7)) if flash > 0.1 else col
            _draw_ball(active, bx, by, self.bob_r * (1.0 + 0.18 * flash), bob_col)
        self._draw_sparks(active)


class _MarbleCascadeScene(_BaseScene):
    scene_id = "marble_cascade"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.left = self.w * 0.08
        self.right = self.w * 0.92
        self.pin_rows = 7
        self.pin_cols = 8
        self.pin_r = max(2.0, 7.5 * self.s * self.object_scale)
        self.ball_r = max(2.6, 12.5 * self.s * self.object_scale)
        self.gravity = 620.0 * self.s
        self.pins: list[dict[str, Any]] = []
        y0 = self.h * 0.17
        y1 = self.h * 0.75
        spacing_x = (self.right - self.left) / self.pin_cols
        for rr in range(self.pin_rows):
            py = y0 + (y1 - y0) * rr / max(1, self.pin_rows - 1)
            if rr % 2 == 0:
                xs = [self.left + spacing_x * (cc + 0.5) for cc in range(self.pin_cols)]
            else:
                xs = [self.left + spacing_x * (cc + 1.0) for cc in range(self.pin_cols - 1)]
            for cc, px in enumerate(xs):
                self.pins.append({
                    "x": float(px),
                    "y": float(py),
                    "flash": 0.0,
                    "cd": 0.0,
                    "color_idx": (rr + cc) % len(self.colors),
                })
        self.coll_top = self.h * 0.84
        self.coll_bottom = self.h * 0.955
        self.coll_cols = 8
        self.collectors: list[dict[str, Any]] = [
            {"hits": 0, "flash": 0.0, "color_idx": i % len(self.colors)}
            for i in range(self.coll_cols)
        ]
        self.collector_cells = self.collectors
        self.max_balls = max(3, min(10, int(round(6.0 * self.density))))
        self.spawn_interval = 0.62 / max(0.4, self.density)
        self.spawn_timer = 0.0
        self.balls: list[dict[str, Any]] = []
        self.recycled_count = 0
        self._trail_base = 28
        for idx in range(min(4, self.max_balls)):
            y = max(self.ball_r + 1.0, self.h * (0.025 + 0.015 * idx))
            self._spawn_ball(y=y)

    def _spawn_ball(self, y: float | None = None) -> None:
        if len(self.balls) >= self.max_balls:
            return
        min_x = self.left + self.ball_r + 1.0
        max_x = self.right - self.ball_r - 1.0
        if max_x <= min_x:
            x = (self.left + self.right) * 0.5
        else:
            x = float(self.rng.uniform(min_x, max_x))
        if y is None:
            y = max(self.ball_r + 1.0, self.h * float(self.rng.uniform(0.025, 0.08)))
        self.balls.append({
            "x": float(x),
            "y": float(max(self.ball_r + 1.0, y)),
            "vx": float(self.rng.uniform(-35.0, 35.0)) * self.s,
            "vy": float(self.rng.uniform(40.0, 110.0)) * self.s,
            "color_idx": len(self.balls) % len(self.colors),
            "trail": [],
            "alive": True,
        })

    def _advance(self, sdt: float, rdt: float) -> None:
        self.spawn_timer -= sdt
        if self.spawn_timer <= 0.0:
            self.spawn_timer += self.spawn_interval
            if len(self.balls) < self.max_balls:
                self._spawn_ball()
        for pin in self.pins:
            pin["flash"] = float(pin["flash"]) * math.exp(-4.2 * rdt)
            if float(pin["flash"]) < 0.004:
                pin["flash"] = 0.0
            pin["cd"] = max(0.0, float(pin["cd"]) - rdt)
        for collector in self.collectors:
            collector["flash"] = float(collector["flash"]) * math.exp(-3.6 * rdt)
            if float(collector["flash"]) < 0.004:
                collector["flash"] = 0.0
        r = self.ball_r
        for ball in self.balls:
            if not ball.get("alive", True):
                continue
            ball["vy"] = float(ball["vy"]) + self.gravity * self.gravity_scale * sdt
            ball["x"] = float(ball["x"]) + float(ball["vx"]) * sdt
            ball["y"] = float(ball["y"]) + float(ball["vy"]) * sdt
            if float(ball["x"]) < self.left + r:
                ball["x"] = self.left + r
                ball["vx"] = abs(float(ball["vx"])) * 0.96
            elif float(ball["x"]) > self.right - r:
                ball["x"] = self.right - r
                ball["vx"] = -abs(float(ball["vx"])) * 0.96
            for pin_idx, pin in enumerate(self.pins):
                dx = float(ball["x"]) - float(pin["x"])
                dy = float(ball["y"]) - float(pin["y"])
                dist = math.hypot(dx, dy)
                min_d = r + self.pin_r
                if dist >= min_d:
                    continue
                if dist < 1e-6:
                    nx, ny, dist = 0.0, -1.0, 1e-6
                else:
                    nx, ny = dx / dist, dy / dist
                ball["x"] = float(pin["x"]) + nx * min_d
                ball["y"] = float(pin["y"]) + ny * min_d
                vn = float(ball["vx"]) * nx + float(ball["vy"]) * ny
                if vn < 0.0:
                    vx = float(ball["vx"]) - 2.0 * vn * nx
                    vy = float(ball["vy"]) - 2.0 * vn * ny
                    jitter = float(self.rng.uniform(-1.0, 1.0)) * 0.07
                    c = math.cos(jitter)
                    s = math.sin(jitter)
                    ball["vx"] = vx * c - vy * s
                    ball["vy"] = vx * s + vy * c
                    spd = math.hypot(float(ball["vx"]), float(ball["vy"]))
                    cap = 1400.0 * self.s
                    if spd > cap:
                        ball["vx"] = float(ball["vx"]) * cap / spd
                        ball["vy"] = float(ball["vy"]) * cap / spd
                if float(pin["cd"]) <= 0.0:
                    pin["flash"] = 1.0
                    pin["cd"] = 0.12
                    self._spawn_sparks(
                        float(ball["x"]), float(ball["y"]),
                        self._color(int(pin["color_idx"])),
                        count=5, speed=145.0, strength=0.65,
                    )
                    self._record_sound(pin_idx % len(_PENTATONIC_FREQS), float(ball["x"]), float(ball["y"]), strength=0.55)
            if float(ball["x"]) < self.left + r:
                ball["x"] = self.left + r
                ball["vx"] = abs(float(ball["vx"])) * 0.96
            elif float(ball["x"]) > self.right - r:
                ball["x"] = self.right - r
                ball["vx"] = -abs(float(ball["vx"])) * 0.96
            if ball.get("alive", True) and float(ball["y"]) + r >= self.coll_top:
                span = max(1e-6, self.right - self.left)
                cell_idx = int((float(ball["x"]) - self.left) / span * self.coll_cols)
                cell_idx = max(0, min(self.coll_cols - 1, cell_idx))
                collector = self.collectors[cell_idx]
                collector["hits"] = int(collector["hits"]) + 1
                collector["flash"] = 1.0
                self._spawn_sparks(
                    float(ball["x"]), self.coll_top,
                    self._color(int(collector["color_idx"])),
                    count=6, speed=150.0, strength=0.7,
                )
                self._record_sound(cell_idx % len(_PENTATONIC_FREQS), float(ball["x"]), self.coll_top, strength=0.5)
                ball["alive"] = False
                self.recycled_count += 1
        self.balls = [ball for ball in self.balls if ball.get("alive", True)]
        self._advance_sparks(sdt)

    def _after_frame(self) -> None:
        for ball in self.balls:
            self._push_trail(ball["trail"], float(ball["x"]), float(ball["y"]), self._trail_base)

    def _draw(self, active: np.ndarray, trail: np.ndarray) -> None:
        header_y = self.h * 0.10
        _neon_line(active, (int(self.left), int(header_y)), (int(self.right), int(header_y)),
                   _scale_bgr(self.colors[2], 0.55), max(2, int(round(3.0 * self.s))))
        for pin in self.pins:
            flash = float(pin["flash"])
            col = self._color(int(pin["color_idx"]))
            if flash > 0.08:
                col = _mix_bgr(col, (255, 255, 255), min(0.8, flash * 0.75))
                cv2.circle(
                    active, (int(round(float(pin["x"]))), int(round(float(pin["y"])))),
                    int(round(self.pin_r * (2.4 + 1.8 * flash))),
                    _scale_bgr(col, 0.28), -1, cv2.LINE_AA,
                )
            _neon_circle(
                active, int(round(float(pin["x"]))), int(round(float(pin["y"]))),
                max(2, int(round(self.pin_r * (1.0 + 0.25 * flash)))), col,
                max(1, int(round((1.7 + 1.2 * flash) * self.s))),
            )
        span = max(1e-6, self.right - self.left)
        cell_w = span / self.coll_cols
        for idx, collector in enumerate(self.collectors):
            flash = float(collector["flash"])
            col = self._color(int(collector["color_idx"]))
            x0 = int(round(self.left + cell_w * idx))
            x1 = int(round(self.left + cell_w * (idx + 1)))
            y0 = int(round(self.coll_top))
            y1 = int(round(self.coll_bottom))
            if x1 - x0 <= 2 or y1 - y0 <= 2:
                continue
            fill = _scale_bgr(col, 0.10 + 0.55 * flash)
            if flash > 0.05:
                fill = _mix_bgr(fill, col, min(1.0, flash * 0.8))
            cv2.rectangle(active, (x0 + 1, y0 + 1), (x1 - 1, y1 - 1), fill, -1)
            outline = _mix_bgr(col, (255, 255, 255), min(0.45, flash * 0.5))
            cv2.rectangle(active, (x0 + 1, y0 + 1), (x1 - 1, y1 - 1),
                          outline, max(1, int(round((1.4 + 1.4 * flash) * self.s))), cv2.LINE_AA)
        for ball in self.balls:
            col = self._color(int(ball["color_idx"]))
            self._draw_trail(ball["trail"], col, 6.5 * self.s)
            _draw_ball(active, float(ball["x"]), float(ball["y"]), self.ball_r, col)
        self._draw_sparks(active)


_SCENE_CLASSES: dict[str, type[_BaseScene]] = {
    "ring_escape": _RingEscapeScene,
    "growing_bounce": _GrowingBounceScene,
    "territory_clash": _TerritoryClashScene,
    "pendulum_wave": _PendulumWaveScene,
    "marble_cascade": _MarbleCascadeScene,
}


def create_scene_sim(
    scene: str,
    palette: str = "cyberpunk",
    *,
    width: int = 1080,
    height: int = 960,
    seed: int = 42,
    speed: str = "normal",
    sound_enabled: bool = True,
    speed_mult: float | None = None,
    gravity: float = DEFAULT_GRAVITY,
    object_scale: float = DEFAULT_OBJECT_SCALE,
    density: float = DEFAULT_DENSITY,
    trail_length: float = DEFAULT_TRAIL_LENGTH,
    glow_intensity: float = DEFAULT_GLOW_INTENSITY,
) -> _BaseScene:
    scene_id = _resolve_scene(scene)
    _resolve_palette(palette)
    cls = _SCENE_CLASSES[scene_id]
    return cls(
        width=width,
        height=height,
        palette=palette,
        seed=seed,
        speed=speed,
        sound_enabled=sound_enabled,
        speed_mult=speed_mult,
        gravity=gravity,
        object_scale=object_scale,
        density=density,
        trail_length=trail_length,
        glow_intensity=glow_intensity,
    )


def create_legacy_preset_simulation(
    preset_id: str,
    width: int = 1080,
    height: int = 960,
    seed: int = 42,
) -> _BaseScene:
    key = str(preset_id or "").strip()
    if key not in LEGACY_PRESET_MAP:
        raise ValueError(f"Неизвестный пресет залипалки: '{preset_id}'")
    scene_id, palette_id = LEGACY_PRESET_MAP[key]
    return create_scene_sim(
        scene_id, palette_id, width=width, height=height, seed=seed, speed="normal", sound_enabled=False,
    )


def generate_scene_frames(
    scene: str,
    palette: str = "cyberpunk",
    *,
    count: int = 15,
    width: int = 270,
    height: int = 240,
    fps: int = 30,
    seed: int = 42,
    speed: str = "normal",
    speed_mult: float | None = None,
    gravity: float = DEFAULT_GRAVITY,
    object_scale: float = DEFAULT_OBJECT_SCALE,
    density: float = DEFAULT_DENSITY,
    trail_length: float = DEFAULT_TRAIL_LENGTH,
    glow_intensity: float = DEFAULT_GLOW_INTENSITY,
) -> list[np.ndarray]:
    sim = create_scene_sim(
        scene, palette, width=width, height=height, seed=seed, speed=speed,
        sound_enabled=False, speed_mult=speed_mult, gravity=gravity,
        object_scale=object_scale, density=density, trail_length=trail_length,
        glow_intensity=glow_intensity,
    )
    dt = 1.0 / max(1, int(fps))
    return [sim.step(dt).copy() for _ in range(max(1, int(count)))]


def render_preview_png_bytes(
    scene: str,
    palette: str = "cyberpunk",
    *,
    seed: int = 42,
    width: int | None = None,
    height: int | None = None,
    aspect: str = "half",
    warmup_frames: int = 32,
) -> bytes:
    """Быстрый стильный PNG-кадр для сцены+палитры (для превью в UI и тестов)."""
    scene_id = _resolve_scene(scene)
    _resolve_palette(palette)
    aspect_id = str(aspect or "half").strip()
    if aspect_id not in PREVIEW_SIZES and aspect_id not in ASPECT_SIZES:
        raise ValueError(f"Неизвестный формат превью: '{aspect}'")
    if width is None or height is None:
        pw, ph = PREVIEW_SIZES.get(aspect_id, ASPECT_SIZES.get(aspect_id, (720, 640)))
    else:
        pw, ph = int(width), int(height)
    pw = max(64, pw // 2 * 2)
    ph = max(64, ph // 2 * 2)
    sim = create_scene_sim(
        scene_id, palette, width=pw, height=ph, seed=int(seed), speed="normal", sound_enabled=False,
    )
    sim.warmup(frames=warmup_frames, fps=30)
    frame = sim.step(1.0 / 30.0)
    ok, buf = cv2.imencode(".png", frame)
    if not ok:
        raise RuntimeError(f"Не удалось закодировать PNG превью для {scene_id}/{palette}")
    return buf.tobytes()


def render_legacy_preview_png(preset_id: str, size_mode: str = "hd") -> bytes:
    """PNG-превью встроенного пресета в новом дизайне (старые размеры сохранены)."""
    key = str(preset_id or "").strip()
    if key not in LEGACY_PRESET_MAP:
        raise ValueError(f"Неизвестный пресет залипалки: '{preset_id}'")
    scene_id, palette_id = LEGACY_PRESET_MAP[key]
    mode = (size_mode or "hd").strip().lower()
    if mode == "thumb":
        png = render_preview_png_bytes(scene_id, palette_id, seed=42, width=480, height=360, warmup_frames=28)
        arr = cv2.imdecode(np.frombuffer(png, dtype=np.uint8), cv2.IMREAD_COLOR)
        if arr is None:
            raise RuntimeError(f"Не удалось декодировать превью для {preset_id}")
        arr = cv2.resize(arr, (240, 180), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".png", arr)
        if not ok:
            raise RuntimeError(f"Не удалось закодировать PNG превью для {preset_id}")
        return buf.tobytes()
    return render_preview_png_bytes(scene_id, palette_id, seed=42, width=720, height=640, warmup_frames=32)


# --------------------------------------------------------------------------- procedural sound
def synthesize_soundtrack(
    events: list[dict[str, Any]],
    duration_sec: float,
    volume: float = DEFAULT_SOUND_VOLUME,
    *,
    sample_rate: int = SOUND_SAMPLE_RATE,
) -> np.ndarray:
    """Синтезирует мягкие пентатонические ноты (маримба-синус) в float32 stereo [-1..1]."""
    sr = max(8000, int(sample_rate))
    dur = max(0.05, float(duration_sec))
    total_samples = int(math.ceil(dur * sr))
    audio = np.zeros((total_samples, 2), dtype=np.float32)
    vol = max(0.0, min(1.0, float(volume)))
    if vol <= 0.0 or not events:
        return audio
    note_len = min(0.42, max(0.18, dur))
    n_note = int(note_len * sr)
    t_note = np.arange(n_note, dtype=np.float32) / sr
    attack = np.minimum(1.0, t_note / 0.005)
    for ev in events:
        try:
            start = int(round(float(ev.get("t", 0.0)) * sr))
            step = int(ev.get("step", 0)) % len(_PENTATONIC_FREQS)
            pan = max(-1.0, min(1.0, float(ev.get("pan", 0.0))))
            strength = max(0.05, min(1.5, float(ev.get("strength", 1.0))))
        except (TypeError, ValueError):
            continue
        if start >= total_samples:
            continue
        freq = _PENTATONIC_FREQS[step]
        decay = np.exp(-t_note / 0.115)
        decay2 = np.exp(-t_note / 0.055)
        wave_data = (
            np.sin(2.0 * math.pi * freq * t_note).astype(np.float32)
            + 0.24 * np.sin(2.0 * math.pi * freq * 2.0 * t_note).astype(np.float32) * decay2
            + 0.10 * np.sin(2.0 * math.pi * freq * 3.0 * t_note).astype(np.float32) * decay2
        )
        env = attack * decay
        amp = 0.26 * strength * vol
        note = (wave_data * env * amp).astype(np.float32)
        # equal-power pan
        ang = (pan + 1.0) * math.pi * 0.25
        left = math.cos(ang)
        right = math.sin(ang)
        end = min(total_samples, start + n_note)
        seg_len = end - start
        if seg_len <= 0:
            continue
        audio[start:end, 0] += note[:seg_len] * left
        audio[start:end, 1] += note[:seg_len] * right
    peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    if peak > 0.94:
        audio *= 0.94 / peak
    return audio


def write_soundtrack_wav(
    events: list[dict[str, Any]],
    duration_sec: float,
    volume: float,
    wav_path: Path,
    *,
    sample_rate: int = SOUND_SAMPLE_RATE,
) -> Path:
    """Записывает стерео WAV PCM16 без клиппинга; возвращает путь."""
    audio = synthesize_soundtrack(events, duration_sec, volume, sample_rate=sample_rate)
    pcm = np.clip(audio, -0.98, 0.98)
    pcm16 = (pcm * 32767.0).astype("<i2")
    interleaved = np.ascontiguousarray(pcm16).tobytes()
    out = Path(wav_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate))
        wf.writeframes(interleaved)
    return out


# --------------------------------------------------------------------------- video render
def _resolve_ffmpeg(ffmpeg: str | None) -> str:
    raw = str(ffmpeg or "").strip()
    if raw:
        return raw
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        from utils.system_check import check_system

        return str(check_system().ffmpeg)
    except Exception as exc:
        raise RuntimeError(f"FFmpeg не найден для генерации залипалки: {exc}") from exc


def part_path_for(out_path: Path) -> Path:
    """Путь временного `.part`-файла рядом с итоговым MP4."""
    p = Path(out_path)
    return p.with_name(f"{p.name}.part")


def cleanup_partial_outputs(out_path: Path) -> None:
    """Удаляет все недописанные `.part`-файлы этой генерации."""
    p = Path(out_path)
    candidates = [
        part_path_for(p),
        p.with_name(f".{p.stem}.video.part"),
        p.with_name(f".{p.stem}.audio.part.wav"),
    ]
    for cand in candidates:
        try:
            cand.unlink(missing_ok=True)
        except OSError:
            pass
    try:
        for extra in p.parent.glob(f"{p.name}.*.part*"):
            extra.unlink(missing_ok=True)
    except OSError:
        pass


def _drain_stderr(proc: subprocess.Popen, chunks: list[str]) -> None:
    try:
        if proc.stderr is None:
            return
        for line in proc.stderr:
            chunks.append(line.decode("utf-8", errors="replace"))
    except (OSError, ValueError):
        pass


def _close_proc_pipes(proc: subprocess.Popen) -> None:
    for pipe in (getattr(proc, "stdin", None), getattr(proc, "stderr", None)):
        if pipe is None:
            continue
        try:
            pipe.close()
        except (OSError, ValueError):
            pass


def render_scene_video(
    scene: str,
    palette: str,
    out_path: Path,
    *,
    duration_sec: float = DEFAULT_DURATION_SEC,
    fps: int = DEFAULT_FPS,
    speed: str = DEFAULT_SPEED,
    aspect: str = DEFAULT_ASPECT,
    sound_enabled: bool = DEFAULT_SOUND_ENABLED,
    sound_volume: float = DEFAULT_SOUND_VOLUME,
    seed: int | None = None,
    speed_mult: float | None = None,
    gravity: float = DEFAULT_GRAVITY,
    object_scale: float = DEFAULT_OBJECT_SCALE,
    density: float = DEFAULT_DENSITY,
    trail_length: float = DEFAULT_TRAIL_LENGTH,
    glow_intensity: float = DEFAULT_GLOW_INTENSITY,
    ffmpeg: str | None = None,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[float], None] | None = None,
    log: Callable[[str], None] | None = None,
    width: int | None = None,
    height: int | None = None,
    crf: int = 20,
) -> Path:
    """Рендерит сцену в H.264 MP4 (yuv420p, faststart) через rawvideo-пайп FFmpeg.

    duration_sec здесь не ограничен API-диапазоном 10..90: это позволяет
    использовать короткие тестовые ролики. Валидация пользовательских
    параметров выполняется в validate_generation_params / API.
    """
    scene_id = _resolve_scene(scene)
    _resolve_palette(palette)
    if aspect not in ASPECT_SIZES:
        raise ValueError(f"Неизвестный формат: '{aspect}'")
    if speed_mult is not None:
        speed_mult = _parse_ranged_float(speed_mult, "speed_mult", MIN_SPEED_MULT, MAX_SPEED_MULT)
    gravity = _parse_ranged_float(gravity, "gravity", MIN_GRAVITY, MAX_GRAVITY)
    object_scale = _parse_ranged_float(object_scale, "object_scale", MIN_OBJECT_SCALE, MAX_OBJECT_SCALE)
    density = _parse_ranged_float(density, "density", MIN_DENSITY, MAX_DENSITY)
    trail_length = _parse_ranged_float(trail_length, "trail_length", MIN_TRAIL_LENGTH, MAX_TRAIL_LENGTH)
    glow_intensity = _parse_ranged_float(
        glow_intensity, "glow_intensity", MIN_GLOW_INTENSITY, MAX_GLOW_INTENSITY
    )
    dur = float(duration_sec)
    if not math.isfinite(dur) or dur <= 0.0:
        raise ValueError("Длительность генерации должна быть положительной")
    fps_val = 30 if int(fps) not in (30, 60) else int(fps)
    if width is not None and height is not None:
        w = max(64, int(width) // 2 * 2)
        h = max(64, int(height) // 2 * 2)
    else:
        w, h = ASPECT_SIZES[aspect]
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_bin = _resolve_ffmpeg(ffmpeg)
    eff_seed = int(seed) if seed is not None else int(time.time_ns() & 0x7FFFFFFF)
    total_frames = max(1, int(math.ceil(dur * fps_val)))
    dt = 1.0 / fps_val
    staged = part_path_for(out_path)
    video_part = out_path.with_name(f".{out_path.stem}.video.part")
    audio_part = out_path.with_name(f".{out_path.stem}.audio.part.wav")
    cleanup_partial_outputs(out_path)

    def _progress(value: float) -> None:
        if progress_cb is None:
            return
        try:
            progress_cb(max(0.0, min(100.0, float(value))))
        except Exception:
            pass

    def _write_frames() -> tuple[list[dict[str, float | int]], list[str]]:
        sim = create_scene_sim(
            scene_id, palette, width=w, height=h, seed=eff_seed, speed=speed,
            sound_enabled=sound_enabled, speed_mult=speed_mult, gravity=gravity,
            object_scale=object_scale, density=density, trail_length=trail_length,
            glow_intensity=glow_intensity,
        )
        cmd = [
            ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "bgr24",
            "-s", f"{w}x{h}", "-r", str(fps_val),
            "-i", "-",
            "-an",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", str(int(crf)),
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            "-f", "mp4", str(video_part),
        ]
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            **runtime.subprocess_hidden_kwargs(),
        )
        stderr_chunks: list[str] = []
        reader = threading.Thread(target=_drain_stderr, args=(proc, stderr_chunks), daemon=True)
        reader.start()
        last_pct = -1
        try:
            assert proc.stdin is not None
            for idx in range(total_frames):
                if cancel_event is not None and cancel_event.is_set():
                    runtime.kill_process_tree(proc)
                    raise RetentionGenerationCancelled("Генерация залипалки отменена")
                frame = sim.step(dt)
                proc.stdin.write(frame.tobytes())
                pct = int((idx + 1) * 92 / total_frames)
                if pct != last_pct:
                    last_pct = pct
                    _progress(pct)
            proc.stdin.close()
        except (BrokenPipeError, OSError) as exc:
            try:
                rc = proc.wait(timeout=15)
            except Exception:
                runtime.kill_process_tree(proc)
                rc = -1
            reader.join(timeout=5)
            _close_proc_pipes(proc)
            raise RuntimeError(
                f"FFmpeg прервал приём кадров залипалки (код {rc}): {''.join(stderr_chunks)[-300:]}"
            ) from exc
        except RetentionGenerationCancelled:
            reader.join(timeout=3)
            _close_proc_pipes(proc)
            raise
        try:
            rc = proc.wait(timeout=max(120.0, dur * 8.0))
        except subprocess.TimeoutExpired as exc:
            runtime.kill_process_tree(proc)
            serr = ""
            reader.join(timeout=3)
            _close_proc_pipes(proc)
            raise RuntimeError(f"FFmpeg не завершил рендер залипалки за {max(120.0, dur * 8.0):.0f} с{serr}") from exc
        reader.join(timeout=10)
        _close_proc_pipes(proc)
        stderr_data = "".join(stderr_chunks)
        if rc != 0 or not video_part.is_file() or video_part.stat().st_size < 1000:
            raise RuntimeError(f"FFmpeg сбой при рендере залипалки (код {rc}): {stderr_data[-300:]}")
        return sim.sound_events, stderr_chunks

    try:
        _progress(0.0)
        events, _chunks = _write_frames()
        if cancel_event is not None and cancel_event.is_set():
            raise RetentionGenerationCancelled("Генерация залипалки отменена")
        _progress(94.0)
        if sound_enabled and sound_volume > 0.0:
            write_soundtrack_wav(events, dur, float(sound_volume), audio_part)
            _progress(95.0)
            mux_cmd = [
                ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(video_part),
                "-i", str(audio_part),
                "-map", "0:v:0", "-map", "1:a:0",
                "-c:v", "copy",
                "-c:a", "aac", "-b:a", "160k",
                "-shortest",
                "-movflags", "+faststart",
                "-f", "mp4", str(staged),
            ]
            mux = subprocess.Popen(
                mux_cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                **runtime.subprocess_hidden_kwargs(),
            )
            mux_chunks: list[str] = []
            mux_reader = threading.Thread(target=_drain_stderr, args=(mux, mux_chunks), daemon=True)
            mux_reader.start()
            try:
                if cancel_event is not None and cancel_event.is_set():
                    runtime.kill_process_tree(mux)
                    raise RetentionGenerationCancelled("Генерация залипалки отменена")
                mux_rc = mux.wait(timeout=max(120.0, dur * 4.0))
            except subprocess.TimeoutExpired as exc:
                runtime.kill_process_tree(mux)
                raise RuntimeError("FFmpeg не успел смешать звук залипалки") from exc
            finally:
                _close_proc_pipes(mux)
            mux_reader.join(timeout=10)
            if mux_rc != 0 or not staged.is_file() or staged.stat().st_size < 1000:
                raise RuntimeError(
                    f"FFmpeg сбой при смешивании звука залипалки (код {mux_rc}): {''.join(mux_chunks)[-300:]}"
                )
            source_file = staged
        else:
            source_file = video_part
        if cancel_event is not None and cancel_event.is_set():
            raise RetentionGenerationCancelled("Генерация залипалки отменена")
        try:
            safe_replace_file(source_file, out_path)
        except OSError:
            if not out_path.is_file() or out_path.stat().st_size < 1000:
                raise
        _progress(100.0)
        if log:
            log(f"Залипалка готова: {out_path.name} ({w}x{h}, {dur:.1f} с, {fps_val} fps)")
        return out_path
    except RetentionGenerationCancelled:
        cleanup_partial_outputs(out_path)
        raise
    except BaseException:
        cleanup_partial_outputs(out_path)
        raise
    finally:
        cleanup_partial_outputs(out_path)
        try:
            if staged.exists() and staged.resolve() != out_path.resolve():
                safe_unlink(staged)
        except OSError:
            pass
        for p in (video_part, audio_part):
            try:
                if p.exists() and p.resolve() != out_path.resolve():
                    safe_unlink(p)
            except OSError:
                pass


def ensure_generated_preview_png(
    scene: str,
    palette: str,
    *,
    seed: int = 42,
    aspect: str = "half",
) -> bytes:
    """Совместимый алиас для API: рендер PNG-превью выбранной сцены/палитры."""
    return render_preview_png_bytes(scene, palette, seed=seed, aspect=aspect)
