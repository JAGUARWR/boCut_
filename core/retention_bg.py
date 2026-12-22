"""Процедурный генератор 8 «залипалок» (retention backgrounds) на Python + OpenCV + NumPy.

Вся геометрия, толщины линий, радиусы, свечение и скорости строго пропорциональны
размеру холста (s = min(width, height) / 1000.0), симуляция идёт с подшагами (SUBSTEPS = 6),
используется сглаживание cv2.LINE_AA.
"""
from __future__ import annotations

import math
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from core import paths, runtime
from core.fs_utils import safe_replace_file, safe_unlink

DEFAULT_WIDTH = 1080
DEFAULT_HEIGHT = 960
DEFAULT_FPS = 30
SUBSTEPS = 6
RETENTION_PREVIEW_VERSION = "3"

# BGR палитра (OpenCV использует порядок B, G, R)
_BG_COLOR = (16, 11, 10)
_NEON_BGR = (
    (255, 224, 52),   # циан
    (246, 102, 168),  # неоновый маджента
    (138, 102, 255),  # коралл/розовый
    (74, 226, 255),   # жёлтый/золото
    (136, 255, 112),  # изумрудный
    (68, 152, 255),   # оранжевый
)

RETENTION_PRESETS: tuple[dict[str, str], ...] = (
    {
        "id": "ring_escape",
        "name": "Побег из колец",
        "description": "Шарик отскакивает внутри вращающихся колец с прорезями; пробитые кольца рассыпаются искрами.",
        "accent": "#22D3EE",
    },
    {
        "id": "duplicator_traps",
        "name": "Ловушки-размножители",
        "description": "Две встречные вращающиеся дуги внутри круга: при касании и пролёте шарики размножаются.",
        "accent": "#F472B6",
    },
    {
        "id": "spike_shaft",
        "name": "Шахта с шипами",
        "description": "Вертикальный коридор с шипами и зелёным выходом снизу: фигуры падают, рикошетят и плодятся.",
        "accent": "#34D399",
    },
    {
        "id": "spiral_pipe",
        "name": "Множители (спираль)",
        "description": "Шарики катятся по концентрическим дугам-желобам через зазоры и высыпаются вниз.",
        "accent": "#FBBF24",
    },
    {
        "id": "breaker_cluster",
        "name": "Разбивалка",
        "description": "Плотный гексагональный кластер шариков внутри круга, который выбивает быстрый шар-биток.",
        "accent": "#FB7185",
    },
    {
        "id": "laser_battle",
        "name": "Лазерные битвы",
        "description": "Вращающиеся цветные секторы с лазерными границами вытесняют друг друга с искрами.",
        "accent": "#A78BFA",
    },
    {
        "id": "core_rings",
        "name": "Кольца с мишенью",
        "description": "Плотные кольца с ярким центральным ядром-мишенью и тонким неоновым шлейфом.",
        "accent": "#F97316",
    },
    {
        "id": "neon_rings",
        "name": "Неоновые кольца",
        "description": "Минималистичные светящиеся кольца с зазорами и гравитационный шарик с радужным шлейфом.",
        "accent": "#38BDF8",
    },
)

RETENTION_PRESET_IDS: frozenset[str] = frozenset(p["id"] for p in RETENTION_PRESETS)


def list_retention_presets() -> list[dict[str, str]]:
    return [dict(p) for p in RETENTION_PRESETS]


def get_preset_info(preset_id: str | None) -> dict[str, str] | None:
    key = (preset_id or "").strip()
    if not key:
        return None
    for p in RETENTION_PRESETS:
        if p["id"] == key:
            return dict(p)
    return None


def _dim_bgr(color: tuple[int, int, int], scale: float) -> tuple[int, int, int]:
    return (
        max(0, min(255, int(color[0] * scale))),
        max(0, min(255, int(color[1] * scale))),
        max(0, min(255, int(color[2] * scale))),
    )


def _norm_angle(a: float) -> float:
    return a % (2.0 * math.pi)


def _angle_in_arc(theta: float, arc_start: float, arc_span: float) -> bool:
    if arc_span <= 0.0:
        return False
    if arc_span >= 2.0 * math.pi:
        return True
    rel = (theta - arc_start) % (2.0 * math.pi)
    return rel <= arc_span


def _draw_neon_arc(
    frame: np.ndarray,
    cx: int,
    cy: int,
    radius: int,
    start_deg: float,
    end_deg: float,
    color: tuple[int, int, int],
    thickness: int,
) -> None:
    if radius < 3:
        return
    t_core = max(1, int(thickness))
    t_glow = max(2, round(t_core * 2.2))
    cv2.ellipse(frame, (cx, cy), (radius, radius), 0.0, start_deg, end_deg, _dim_bgr(color, 0.28), t_glow, cv2.LINE_AA)
    cv2.ellipse(frame, (cx, cy), (radius, radius), 0.0, start_deg, end_deg, color, t_core, cv2.LINE_AA)


def _draw_neon_circle(
    frame: np.ndarray,
    cx: int,
    cy: int,
    radius: int,
    color: tuple[int, int, int],
    thickness: int,
) -> None:
    if radius < 3:
        return
    t_core = max(1, int(thickness))
    t_glow = max(2, round(t_core * 2.2))
    cv2.circle(frame, (cx, cy), radius, _dim_bgr(color, 0.28), t_glow, cv2.LINE_AA)
    cv2.circle(frame, (cx, cy), radius, color, t_core, cv2.LINE_AA)


def _draw_neon_line(
    frame: np.ndarray,
    p0: tuple[int, int],
    p1: tuple[int, int],
    color: tuple[int, int, int],
    thickness: int,
) -> None:
    t_core = max(1, int(thickness))
    t_glow = max(2, round(t_core * 2.2))
    cv2.line(frame, p0, p1, _dim_bgr(color, 0.28), t_glow, cv2.LINE_AA)
    cv2.line(frame, p0, p1, color, t_core, cv2.LINE_AA)


@dataclass
class _Spark:
    x: float
    y: float
    vx: float
    vy: float
    life: float
    max_life: float
    color: tuple[int, int, int]


class _BaseSim:
    def __init__(self, width: int = DEFAULT_WIDTH, height: int = DEFAULT_HEIGHT, seed: int = 42) -> None:
        self.w = int(width)
        self.h = int(height)
        self.cx = self.w // 2
        self.cy = self.h // 2
        self.unit = min(self.w, self.h)
        # Единый коэффициент масштабирования относительно эталонного холста 1000px
        self.s = self.unit / 1000.0
        self.rng = np.random.default_rng(seed)
        self.t = 0.0
        self.sparks: list[_Spark] = []
        self.frame = np.empty((self.h, self.w, 3), dtype=np.uint8)

    def px(self, val: float, min_px: int = 1) -> int:
        return max(min_px, round(val * self.s))

    def _clear(self) -> np.ndarray:
        self.frame[:] = _BG_COLOR
        step = max(16, self.px(110))
        grid_col = (22, 16, 14)
        self.frame[::step, :] = grid_col
        self.frame[:, ::step] = grid_col
        return self.frame

    def _spawn_burst(
        self,
        x: float,
        y: float,
        color: tuple[int, int, int],
        count: int = 14,
        speed: float = 280.0,
    ) -> None:
        spd_scaled = speed * self.s
        for _ in range(count):
            ang = float(self.rng.uniform(0.0, 2.0 * math.pi))
            spd = float(self.rng.uniform(0.35 * spd_scaled, 1.15 * spd_scaled))
            life = float(self.rng.uniform(0.26, 0.60))
            self.sparks.append(
                _Spark(
                    x=x,
                    y=y,
                    vx=math.cos(ang) * spd,
                    vy=math.sin(ang) * spd,
                    life=life,
                    max_life=life,
                    color=color,
                )
            )
        if len(self.sparks) > 260:
            self.sparks = self.sparks[-260:]

    def _step_and_draw_sparks(self, dt: float, frame: np.ndarray) -> None:
        alive: list[_Spark] = []
        g_spark = 280.0 * self.s
        base_r = max(1.0, 3.2 * self.s)
        for sp in self.sparks:
            sp.life -= dt
            if sp.life <= 0:
                continue
            sp.x += sp.vx * dt
            sp.y += sp.vy * dt
            sp.vy += g_spark * dt
            k = max(0.15, sp.life / sp.max_life)
            ix, iy = round(sp.x), round(sp.y)
            if 1 <= ix < self.w - 1 and 1 <= iy < self.h - 1:
                rad = max(1, round(base_r * k))
                cv2.circle(frame, (ix, iy), rad, _dim_bgr(sp.color, k), -1, cv2.LINE_AA)
            alive.append(sp)
        self.sparks = alive

    def _draw_trail(
        self,
        frame: np.ndarray,
        pts: list[tuple[float, float]],
        color: tuple[int, int, int],
        ball_r: int,
        rainbow: bool = False,
    ) -> None:
        n = len(pts)
        if n < 2:
            return
        max_thick = max(1.0, ball_r * 0.92)
        for i in range(1, n):
            alpha = i / n
            p0 = (round(pts[i - 1][0]), round(pts[i - 1][1]))
            p1 = (round(pts[i][0]), round(pts[i][1]))
            c = _NEON_BGR[i % len(_NEON_BGR)] if rainbow else color
            thick = max(1, round(max_thick * (alpha ** 1.35)))
            cv2.line(frame, p0, p1, _dim_bgr(c, 0.12 + 0.72 * alpha), thick, cv2.LINE_AA)

    def _draw_ball(
        self,
        frame: np.ndarray,
        x: float,
        y: float,
        r: int,
        color: tuple[int, int, int],
    ) -> None:
        ix, iy = round(x), round(y)
        glow_r = max(r + 1, round(r * 1.45))
        cv2.circle(frame, (ix, iy), glow_r, _dim_bgr(color, 0.24), -1, cv2.LINE_AA)
        cv2.circle(frame, (ix, iy), max(2, r), color, -1, cv2.LINE_AA)
        hi_r = max(1, round(r * 0.28))
        cv2.circle(
            frame,
            (max(0, ix - r // 3), max(0, iy - r // 3)),
            hi_r,
            (255, 255, 255),
            -1,
            cv2.LINE_AA,
        )

    @staticmethod
    def _reflect_segment(
        obj: dict,
        r: float,
        x0: float,
        y0: float,
        x1: float,
        y1: float,
        pad: float = 0.0,
        restitution: float = 0.96,
    ) -> tuple[bool, float, float]:
        sx, sy = x1 - x0, y1 - y0
        len2 = sx * sx + sy * sy
        if len2 < 1e-6:
            return False, 0.0, 0.0
        t = max(0.0, min(1.0, ((obj["x"] - x0) * sx + (obj["y"] - y0) * sy) / len2))
        px = x0 + t * sx
        py = y0 + t * sy
        dx = obj["x"] - px
        dy = obj["y"] - py
        dist = math.hypot(dx, dy)
        reach = r + pad
        if dist < reach and dist > 1e-6:
            nx, ny = dx / dist, dy / dist
            obj["x"] = px + nx * reach
            obj["y"] = py + ny * reach
            vn = obj["vx"] * nx + obj["vy"] * ny
            if vn < 0:
                obj["vx"] -= (1.0 + restitution) * vn * nx
                obj["vy"] -= (1.0 + restitution) * vn * ny
                return True, px, py
        return False, px, py

    def step(self, dt: float) -> np.ndarray:
        raise NotImplementedError


# ---------------------------------------------------------------------------
# 1. Побег из колец
# ---------------------------------------------------------------------------
class _RingEscapeSim(_BaseSim):
    """8 концентрических колец с проёмами; пробитое кольцо рассыпается искрами."""

    def __init__(self, width: int, height: int, seed: int = 42) -> None:
        super().__init__(width, height, seed)
        self.ball_r = self.px(16.0, 3)
        self.ring_thick = self.px(4.5, 1)
        self.bx = float(self.cx + 12.0 * self.s)
        self.by = float(self.cy - 22.0 * self.s)
        self.vx = 320.0 * self.s
        self.vy = -240.0 * self.s
        self.trail: list[tuple[float, float]] = []
        self.rings: list[dict] = []
        self.reset_timer = 0.0
        self._init_rings()

    def _init_rings(self) -> None:
        self.rings.clear()
        n_rings = 8
        r_min = 125.0 * self.s
        r_step = 42.0 * self.s
        for i in range(n_rings):
            self.rings.append({
                "r": r_min + i * r_step,
                "angle": _norm_angle(i * 0.72),
                "omega": (1.15 + 0.14 * (i % 4)) * (1.0 if i % 2 == 0 else -1.0),
                "gap": 0.92,  # ~53°
                "color": _NEON_BGR[i % len(_NEON_BGR)],
            })
        self.bx = float(self.cx + 12.0 * self.s)
        self.by = float(self.cy - 22.0 * self.s)
        self.vx = float(self.rng.choice([-1.0, 1.0])) * 310.0 * self.s
        self.vy = -250.0 * self.s
        self.trail.clear()

    def step(self, dt: float) -> np.ndarray:
        self.t += dt
        frame = self._clear()

        if not self.rings:
            self.reset_timer += dt
            if self.reset_timer >= 0.45:
                self.reset_timer = 0.0
                self._init_rings()
        else:
            g = 960.0 * self.s
            sdt = dt / SUBSTEPS
            broken: list[int] = []
            for _ in range(SUBSTEPS):
                self.vy += g * sdt
                self.bx += self.vx * sdt
                self.by += self.vy * sdt

                for idx, rg in enumerate(self.rings):
                    rg["angle"] = _norm_angle(rg["angle"] + rg["omega"] * sdt)
                    r = rg["r"]
                    dx = self.bx - self.cx
                    dy = self.by - self.cy
                    dist = math.hypot(dx, dy) + 1e-6
                    hit_band = self.ball_r + self.ring_thick * 0.55

                    if abs(dist - r) <= hit_band:
                        theta = _norm_angle(math.atan2(dy, dx))
                        margin = min(rg["gap"] * 0.28, self.ball_r / max(r, 1.0))
                        in_clean_gap = _angle_in_arc(
                            theta,
                            _norm_angle(rg["angle"] + margin),
                            max(0.05, rg["gap"] - 2.0 * margin),
                        )
                        if in_clean_gap:
                            if dist >= r + self.ball_r * 0.35 and idx not in broken:
                                broken.append(idx)
                        else:
                            nx, ny = dx / dist, dy / dist
                            vn = self.vx * nx + self.vy * ny
                            if (dist < r and vn > 0) or (dist > r and vn < 0):
                                if dist < r:
                                    self.bx = self.cx + nx * (r - hit_band)
                                    self.by = self.cy + ny * (r - hit_band)
                                else:
                                    self.bx = self.cx + nx * (r + hit_band)
                                    self.by = self.cy + ny * (r + hit_band)
                                self.vx -= 2.01 * vn * nx
                                self.vy -= 2.01 * vn * ny
                                spd = math.hypot(self.vx, self.vy)
                                tgt = max(360.0 * self.s, min(820.0 * self.s, spd * 1.015))
                                if spd > 1e-3:
                                    self.vx *= tgt / spd
                                    self.vy *= tgt / spd

                # Если проскочили за внешнее кольцо — удаляем его, чтобы шарик не застрял
                max_bound = 465.0 * self.s
                dist_c = math.hypot(self.bx - self.cx, self.by - self.cy)
                if dist_c > max_bound:
                    nx = (self.bx - self.cx) / dist_c
                    ny = (self.by - self.cy) / dist_c
                    self.bx = self.cx + nx * max_bound
                    self.by = self.cy + ny * max_bound
                    vn = self.vx * nx + self.vy * ny
                    if vn > 0:
                        self.vx -= 2.0 * vn * nx
                        self.vy -= 2.0 * vn * ny

            for idx in sorted(set(broken), reverse=True):
                rg = self.rings.pop(idx)
                for k in range(24):
                    a = 2.0 * math.pi * k / 24.0
                    self.sparks.append(
                        _Spark(
                            x=self.cx + math.cos(a) * rg["r"],
                            y=self.cy + math.sin(a) * rg["r"],
                            vx=math.cos(a) * 210.0 * self.s,
                            vy=math.sin(a) * 210.0 * self.s,
                            life=0.52,
                            max_life=0.52,
                            color=rg["color"],
                        )
                    )

        self.trail.append((self.bx, self.by))
        if len(self.trail) > 14:
            self.trail.pop(0)

        for rg in self.rings:
            start_deg = math.degrees(rg["angle"] + rg["gap"])
            end_deg = math.degrees(rg["angle"] + 2.0 * math.pi)
            _draw_neon_arc(frame, self.cx, self.cy, round(rg["r"]), start_deg, end_deg, rg["color"], self.ring_thick)

        self._step_and_draw_sparks(dt, frame)
        self._draw_trail(frame, self.trail, (255, 240, 120), self.ball_r)
        self._draw_ball(frame, self.bx, self.by, self.ball_r, (255, 255, 255))
        return frame


# ---------------------------------------------------------------------------
# 2. Ловушки-размножители
# ---------------------------------------------------------------------------
class _DuplicatorTrapsSim(_BaseSim):
    """Замкнутая круглая арена с 2 встречными цветными дугами-ловушками."""

    def __init__(self, width: int, height: int, seed: int = 42) -> None:
        super().__init__(width, height, seed)
        self.arena_r = 425.0 * self.s
        self.trap_r1 = 230.0 * self.s
        self.trap_r2 = 165.0 * self.s
        self.trap_span = 1.65  # ~95° дуга-ловушка
        self.ball_r = self.px(14.0, 2)
        self.arc_thick = self.px(5.0, 1)
        self.ring_thick = self.px(4.5, 1)
        self.arc1_a = 0.2
        self.arc2_a = 3.3
        self.balls = [
            {"x": self.cx - 45.0 * self.s, "y": self.cy - 60.0 * self.s, "vx": 280.0 * self.s, "vy": -160.0 * self.s, "col": _NEON_BGR[0], "cd": 0.0},
            {"x": self.cx + 45.0 * self.s, "y": self.cy - 25.0 * self.s, "vx": -250.0 * self.s, "vy": -210.0 * self.s, "col": _NEON_BGR[1], "cd": 0.0},
        ]

    def step(self, dt: float) -> np.ndarray:
        self.t += dt
        frame = self._clear()
        g = 860.0 * self.s
        sdt = dt / SUBSTEPS
        spawned: list[dict] = []

        for _ in range(SUBSTEPS):
            self.arc1_a = _norm_angle(self.arc1_a + 1.9 * sdt)
            self.arc2_a = _norm_angle(self.arc2_a - 2.25 * sdt)

            for b in self.balls:
                b["cd"] = max(0.0, b["cd"] - sdt)
                b["vy"] += g * sdt
                b["x"] += b["vx"] * sdt
                b["y"] += b["vy"] * sdt

                dx = b["x"] - self.cx
                dy = b["y"] - self.cy
                dist = math.hypot(dx, dy) + 1e-6
                theta = _norm_angle(math.atan2(dy, dx))

                limit = self.arena_r - self.ball_r - self.ring_thick * 0.5
                if dist > limit:
                    nx, ny = dx / dist, dy / dist
                    b["x"] = self.cx + nx * limit
                    b["y"] = self.cy + ny * limit
                    vn = b["vx"] * nx + b["vy"] * ny
                    if vn > 0:
                        b["vx"] -= 2.01 * vn * nx
                        b["vy"] -= 2.01 * vn * ny

                for trap_r, arc_a, trap_col in (
                    (self.trap_r1, self.arc1_a, _NEON_BGR[0]),
                    (self.trap_r2, self.arc2_a, _NEON_BGR[2]),
                ):
                    if abs(dist - trap_r) <= self.ball_r + self.arc_thick * 0.6:
                        if _angle_in_arc(theta, arc_a, self.trap_span):
                            nx, ny = dx / dist, dy / dist
                            if dist < trap_r:
                                b["x"] = self.cx + nx * (trap_r - self.ball_r - self.arc_thick)
                                b["y"] = self.cy + ny * (trap_r - self.ball_r - self.arc_thick)
                            else:
                                b["x"] = self.cx + nx * (trap_r + self.ball_r + self.arc_thick)
                                b["y"] = self.cy + ny * (trap_r + self.ball_r + self.arc_thick)
                            vn = b["vx"] * nx + b["vy"] * ny
                            if (dist < trap_r and vn > 0) or (dist > trap_r and vn < 0):
                                b["vx"] -= 1.95 * vn * nx
                                b["vy"] -= 1.95 * vn * ny
                            if b["cd"] <= 0.0 and (len(self.balls) + len(spawned) < 44):
                                b["cd"] = 0.55
                                self._spawn_burst(b["x"], b["y"], trap_col, count=8, speed=210.0)
                                col = _NEON_BGR[(len(self.balls) + len(spawned)) % len(_NEON_BGR)]
                                spawned.append({
                                    "x": b["x"],
                                    "y": b["y"],
                                    "vx": -b["vx"] + float(self.rng.uniform(-90.0, 90.0)) * self.s,
                                    "vy": -abs(b["vy"]) - 90.0 * self.s,
                                    "col": col,
                                    "cd": 0.65,
                                })

        self.balls.extend(spawned)
        if len(self.balls) >= 42:
            for old in self.balls[:-4]:
                self._spawn_burst(old["x"], old["y"], old["col"], count=4, speed=260.0)
            self.balls = self.balls[-4:]

        _draw_neon_circle(frame, self.cx, self.cy, round(self.arena_r), _NEON_BGR[3], self.ring_thick)
        _draw_neon_arc(frame, self.cx, self.cy, round(self.trap_r1), math.degrees(self.arc1_a), math.degrees(self.arc1_a + self.trap_span), _NEON_BGR[0], self.arc_thick)
        _draw_neon_arc(frame, self.cx, self.cy, round(self.trap_r2), math.degrees(self.arc2_a), math.degrees(self.arc2_a + self.trap_span), _NEON_BGR[2], self.arc_thick)
        self._step_and_draw_sparks(dt, frame)
        for b in self.balls:
            self._draw_ball(frame, b["x"], b["y"], self.ball_r, b["col"])
        return frame


# ---------------------------------------------------------------------------
# 3. Шахта с шипами
# ---------------------------------------------------------------------------
class _SpikeShaftSim(_BaseSim):
    """Вертикальный коридор с треугольными шипами по стенкам, пинами и зелёным выходом снизу."""

    def __init__(self, width: int, height: int, seed: int = 42) -> None:
        super().__init__(width, height, seed)
        half_w = min(self.w * 0.34, 330.0 * self.s)
        self.wall_l = float(self.cx - half_w)
        self.wall_r = float(self.cx + half_w)
        self.floor_y = float(self.h - 46.0 * self.s)
        self.exit_half = 115.0 * self.s
        self.spike_h = 26.0 * self.s
        self.spike_step = 48.0 * self.s

        # Стенные треугольные шипы (сегменты для честной физики отскока)
        self.wall_spikes: list[tuple[float, float, float, float]] = []
        self.wall_tris: list[np.ndarray] = []
        y = 32.0 * self.s
        while y < self.floor_y - 24.0 * self.s:
            hh = 14.0 * self.s
            # Левый шип
            self.wall_spikes.append((self.wall_l, y - hh, self.wall_l + self.spike_h, y))
            self.wall_spikes.append((self.wall_l + self.spike_h, y, self.wall_l, y + hh))
            self.wall_tris.append(np.array([
                [round(self.wall_l), round(y - hh)],
                [round(self.wall_l + self.spike_h), round(y)],
                [round(self.wall_l), round(y + hh)],
            ], np.int32))
            # Правый шип
            self.wall_spikes.append((self.wall_r, y - hh, self.wall_r - self.spike_h, y))
            self.wall_spikes.append((self.wall_r - self.spike_h, y, self.wall_r, y + hh))
            self.wall_tris.append(np.array([
                [round(self.wall_r), round(y - hh)],
                [round(self.wall_r - self.spike_h), round(y)],
                [round(self.wall_r), round(y + hh)],
            ], np.int32))
            y += self.spike_step

        # Шахматные ромбовидные шипы-препятствия внутри коридора (НЕ полки!)
        self.pegs: list[tuple[float, float, float]] = []
        peg_r = 22.0 * self.s
        rows_y = [0.22, 0.39, 0.56, 0.73]
        for r_idx, ry_frac in enumerate(rows_y):
            py = self.h * ry_frac
            offsets = (-0.42, 0.0, 0.42) if r_idx % 2 == 0 else (-0.23, 0.23)
            for off in offsets:
                self.pegs.append((self.cx + off * half_w, py, peg_r))

        self.shapes: list[dict] = []
        for k in range(6):
            self._spawn_shape(y_init=self.h * (0.04 + k * 0.06))

    def _spawn_shape(self, y_init: float | None = None) -> None:
        margin = 56.0 * self.s
        self.shapes.append({
            "x": float(self.rng.uniform(self.wall_l + margin, self.wall_r - margin)),
            "y": y_init if y_init is not None else 22.0 * self.s,
            "vx": float(self.rng.uniform(-180.0, 180.0)) * self.s,
            "vy": float(self.rng.uniform(40.0, 140.0)) * self.s,
            "r": self.px(16.0, 3),
            "kind": int(self.rng.integers(0, 4)),  # 0=circle, 1=square, 2=triangle, 3=star
            "ang": float(self.rng.uniform(0.0, 360.0)),
            "col": _NEON_BGR[int(self.rng.integers(0, len(_NEON_BGR)))],
        })

    def step(self, dt: float) -> np.ndarray:
        self.t += dt
        frame = self._clear()
        g = 860.0 * self.s
        sdt = dt / SUBSTEPS
        exit_l = self.cx - self.exit_half
        exit_r = self.cx + self.exit_half
        spawns = 0

        for _ in range(SUBSTEPS):
            for sh in self.shapes:
                sh["vy"] += g * sdt
                sh["x"] += sh["vx"] * sdt
                sh["y"] += sh["vy"] * sdt
                sh["ang"] = (sh["ang"] + sh["vx"] * 0.4 * sdt) % 360.0
                r = float(sh["r"])

                # Стенки шахты
                if sh["x"] - r < self.wall_l:
                    sh["x"] = self.wall_l + r
                    sh["vx"] = abs(sh["vx"]) * 0.90 + 40.0 * self.s
                elif sh["x"] + r > self.wall_r:
                    sh["x"] = self.wall_r - r
                    sh["vx"] = -abs(sh["vx"]) * 0.90 - 40.0 * self.s

                # Треугольные шипы вдоль стенок
                for x0, y0, x1, y1 in self.wall_spikes:
                    if abs(sh["y"] - y0) > r + self.spike_step:
                        continue
                    self._reflect_segment(sh, r, x0, y0, x1, y1, restitution=0.92)

                # Внутренние ромбы-препятствия
                for px_c, py_c, pr in self.pegs:
                    dx = sh["x"] - px_c
                    dy = sh["y"] - py_c
                    dist = math.hypot(dx, dy) + 1e-6
                    reach = r + pr
                    if dist < reach:
                        nx, ny = dx / dist, dy / dist
                        sh["x"] = px_c + nx * reach
                        sh["y"] = py_c + ny * reach
                        vn = sh["vx"] * nx + sh["vy"] * ny
                        if vn < 0:
                            sh["vx"] -= 1.92 * vn * nx
                            sh["vy"] -= 1.92 * vn * ny
                            sh["vx"] += float(self.rng.uniform(-35.0, 35.0)) * self.s

                # Нижний пол и зелёные ворота
                if sh["y"] + r >= self.floor_y:
                    if exit_l <= sh["x"] <= exit_r:
                        self._spawn_burst(sh["x"], self.floor_y, (136, 255, 112), count=10, speed=260.0)
                        margin = 56.0 * self.s
                        sh["x"] = float(self.rng.uniform(self.wall_l + margin, self.wall_r - margin))
                        sh["y"] = 20.0 * self.s
                        sh["vx"] = float(self.rng.uniform(-180.0, 180.0)) * self.s
                        sh["vy"] = 60.0 * self.s
                        spawns += 1
                    else:
                        sh["y"] = self.floor_y - r
                        sh["vy"] = -abs(sh["vy"]) * 0.85 - 90.0 * self.s
                        # Лёгкий импульс к центру, чтобы не застревало в углах
                        sh["vx"] += (self.cx - sh["x"]) * 0.45 * sdt

        for _ in range(min(spawns, max(0, 28 - len(self.shapes)))):
            self._spawn_shape()
        if len(self.shapes) > 28:
            self.shapes = self.shapes[-16:]

        # Отрисовка коридора и шипов
        wall_t = self.px(4.5, 1)
        _draw_neon_line(frame, (round(self.wall_l), 0), (round(self.wall_l), self.h), (145, 150, 195), wall_t)
        _draw_neon_line(frame, (round(self.wall_r), 0), (round(self.wall_r), self.h), (145, 150, 195), wall_t)
        if self.wall_tris:
            cv2.fillPoly(frame, self.wall_tris, (95, 88, 245), cv2.LINE_AA)

        for px_c, py_c, pr in self.pegs:
            ipx, ipy, ipr = round(px_c), round(py_c), round(pr)
            diamond = np.array([
                [ipx, ipy - ipr],
                [ipx + ipr, ipy],
                [ipx, ipy + ipr],
                [ipx - ipr, ipy],
            ], np.int32)
            cv2.fillPoly(frame, [diamond], (56, 46, 120), cv2.LINE_AA)
            cv2.polylines(frame, [diamond], True, (130, 120, 255), self.px(3.0, 1), cv2.LINE_AA)

        fy = round(self.floor_y)
        _draw_neon_line(frame, (round(self.wall_l), fy), (round(exit_l), fy), (110, 110, 245), self.px(5.0, 1))
        _draw_neon_line(frame, (round(exit_r), fy), (round(self.wall_r), fy), (110, 110, 245), self.px(5.0, 1))
        _draw_neon_line(frame, (round(exit_l), fy), (round(exit_r), fy), (136, 255, 112), self.px(6.0, 2))

        self._step_and_draw_sparks(dt, frame)
        for sh in self.shapes:
            ix, iy, r = round(sh["x"]), round(sh["y"]), int(sh["r"])
            if sh["kind"] == 0:
                self._draw_ball(frame, sh["x"], sh["y"], r, sh["col"])
            elif sh["kind"] == 1:
                rad_ang = math.radians(sh["ang"])
                pts = [
                    [round(ix + math.cos(rad_ang + k * math.pi / 2.0 + math.pi / 4.0) * r * 1.15),
                     round(iy + math.sin(rad_ang + k * math.pi / 2.0 + math.pi / 4.0) * r * 1.15)]
                    for k in range(4)
                ]
                cv2.fillPoly(frame, [np.array(pts, np.int32)], sh["col"], cv2.LINE_AA)
            elif sh["kind"] == 2:
                rad_ang = math.radians(sh["ang"])
                pts = [
                    [round(ix + math.cos(rad_ang + k * 2.0 * math.pi / 3.0) * r * 1.25),
                     round(iy + math.sin(rad_ang + k * 2.0 * math.pi / 3.0) * r * 1.25)]
                    for k in range(3)
                ]
                cv2.fillPoly(frame, [np.array(pts, np.int32)], sh["col"], cv2.LINE_AA)
            else:
                rad_ang = math.radians(sh["ang"])
                pts = []
                for k in range(10):
                    rr = r * (1.28 if k % 2 == 0 else 0.56)
                    a = rad_ang + k * math.pi / 5.0
                    pts.append([round(ix + math.cos(a) * rr), round(iy + math.sin(a) * rr)])
                cv2.fillPoly(frame, [np.array(pts, np.int32)], sh["col"], cv2.LINE_AA)
        return frame


# ---------------------------------------------------------------------------
# 4. Множители (спираль)
# ---------------------------------------------------------------------------
class _SpiralPipeSim(_BaseSim):
    """Концентрические круговые желоба с входной трубой сверху и переходами по разрывам."""

    def __init__(self, width: int, height: int, seed: int = 42) -> None:
        super().__init__(width, height, seed)
        self.ball_r = self.px(12.0, 2)
        self.ring_thick = self.px(4.0, 1)
        self.pipe_half = 34.0 * self.s
        self.pipe_y0 = 24.0 * self.s
        self.pipe_y1 = self.cy - 375.0 * self.s

        # 4 концентрических желоба внутри круга: на каждом витке разрыв для перехода глубже
        self.tracks = [
            {"r": 390.0 * self.s, "gap_start": 1.25, "gap_span": 0.72, "omega": 0.55, "col": _NEON_BGR[0]},
            {"r": 300.0 * self.s, "gap_start": 4.10, "gap_span": 0.78, "omega": -0.70, "col": _NEON_BGR[3]},
            {"r": 210.0 * self.s, "gap_start": 2.15, "gap_span": 0.85, "omega": 0.85, "col": _NEON_BGR[4]},
            {"r": 120.0 * self.s, "gap_start": 0.90, "gap_span": 1.15, "omega": -0.95, "col": _NEON_BGR[1]},
        ]
        self.marbles: list[dict] = []
        self.spawn_timer = 0.0
        for k in range(10):
            self._spawn_marble(y_offset=k * 36.0 * self.s)

    def _spawn_marble(self, y_offset: float = 0.0) -> None:
        self.marbles.append({
            "x": self.cx + float(self.rng.uniform(-14.0, 14.0)) * self.s,
            "y": min(self.cy - 20.0 * self.s, self.pipe_y0 + y_offset),
            "vx": float(self.rng.uniform(-45.0, 45.0)) * self.s,
            "vy": 90.0 * self.s,
            "col": _NEON_BGR[int(self.rng.integers(0, len(_NEON_BGR)))],
            "duped": False,
        })

    def step(self, dt: float) -> np.ndarray:
        self.t += dt
        frame = self._clear()
        g = 900.0 * self.s
        sdt = dt / SUBSTEPS

        self.spawn_timer += dt
        if self.spawn_timer >= 0.42 and len(self.marbles) < 28:
            self.spawn_timer = 0.0
            self._spawn_marble()

        new_spawns: list[dict] = []
        for _ in range(SUBSTEPS):
            for tr in self.tracks:
                tr["gap_start"] = _norm_angle(tr["gap_start"] + tr["omega"] * sdt)

            for m in self.marbles:
                m["vy"] += g * sdt
                m["x"] += m["vx"] * sdt
                m["y"] += m["vy"] * sdt

                # Верхняя входная труба (направляющие стенки)
                if m["y"] <= self.cy - 340.0 * self.s:
                    if m["x"] - self.ball_r < self.cx - self.pipe_half:
                        m["x"] = self.cx - self.pipe_half + self.ball_r
                        m["vx"] = abs(m["vx"]) * 0.7
                    elif m["x"] + self.ball_r > self.cx + self.pipe_half:
                        m["x"] = self.cx + self.pipe_half - self.ball_r
                        m["vx"] = -abs(m["vx"]) * 0.7

                dx = m["x"] - self.cx
                dy = m["y"] - self.cy
                dist = math.hypot(dx, dy) + 1e-6
                theta = _norm_angle(math.atan2(dy, dx))

                for idx, tr in enumerate(self.tracks):
                    r = tr["r"]
                    in_gap = _angle_in_arc(theta, tr["gap_start"], tr["gap_span"])
                    # В верхнем секторе внешнего кольца есть вход для падающей трубы
                    in_entry = (idx == 0) and (abs(m["x"] - self.cx) < self.pipe_half) and (m["y"] < self.cy)
                    if in_gap or in_entry:
                        if idx == 2 and in_gap and not m["duped"] and len(self.marbles) + len(new_spawns) < 32:
                            m["duped"] = True
                            self._spawn_burst(m["x"], m["y"], tr["col"], count=6, speed=180.0)
                            new_spawns.append({
                                "x": m["x"],
                                "y": m["y"],
                                "vx": -m["vx"] + 60.0 * self.s,
                                "vy": m["vy"] * 0.85,
                                "col": _NEON_BGR[(idx + 2) % len(_NEON_BGR)],
                                "duped": True,
                            })
                        continue

                    band = self.ball_r + self.ring_thick * 0.55
                    if abs(dist - r) <= band:
                        nx, ny = dx / dist, dy / dist
                        if dist < r:
                            m["x"] = self.cx + nx * (r - band)
                            m["y"] = self.cy + ny * (r - band)
                        else:
                            m["x"] = self.cx + nx * (r + band)
                            m["y"] = self.cy + ny * (r + band)
                        vn = m["vx"] * nx + m["vy"] * ny
                        if (dist < r and vn > 0) or (dist > r and vn < 0):
                            # Качение по кривизне желоба (низкий отскок + сохранение касательной скорости)
                            m["vx"] -= 1.38 * vn * nx
                            m["vy"] -= 1.38 * vn * ny

                # Если провалился в самое ядро/выпал ниже арены — респавн в трубу
                if dist < 48.0 * self.s or m["y"] > self.h - 24.0 * self.s or dist > 450.0 * self.s:
                    if dist < 48.0 * self.s:
                        self._spawn_burst(m["x"], m["y"], m["col"], count=5, speed=170.0)
                    m["x"] = self.cx + float(self.rng.uniform(-14.0, 14.0)) * self.s
                    m["y"] = self.pipe_y0
                    m["vx"] = float(self.rng.uniform(-40.0, 40.0)) * self.s
                    m["vy"] = 85.0 * self.s
                    m["duped"] = False

        self.marbles.extend(new_spawns)
        if len(self.marbles) > 30:
            self.marbles = self.marbles[-22:]

        # Отрисовка входной трубы
        xl = round(self.cx - self.pipe_half)
        xr = round(self.cx + self.pipe_half)
        yt = round(self.pipe_y0)
        yb = round(self.cy - self.tracks[0]["r"] - 4.0 * self.s)
        _draw_neon_line(frame, (xl, yt), (xl, max(yt + 8, yb)), _NEON_BGR[0], self.ring_thick)
        _draw_neon_line(frame, (xr, yt), (xr, max(yt + 8, yb)), _NEON_BGR[0], self.ring_thick)

        # Концентрические дуги-желоба
        for tr in self.tracks:
            s_deg = math.degrees(tr["gap_start"] + tr["gap_span"])
            e_deg = math.degrees(tr["gap_start"] + 2.0 * math.pi)
            _draw_neon_arc(frame, self.cx, self.cy, round(tr["r"]), s_deg, e_deg, tr["col"], self.ring_thick)

        # Центральная воронка приёма
        pulse_r = self.px(38.0 + 4.0 * math.sin(self.t * 6.0), 4)
        _draw_neon_circle(frame, self.cx, self.cy, pulse_r, _NEON_BGR[5], self.ring_thick)

        self._step_and_draw_sparks(dt, frame)
        for m in self.marbles:
            self._draw_ball(frame, m["x"], m["y"], self.ball_r, m["col"])
        return frame


# ---------------------------------------------------------------------------
# 5. Разбивалка
# ---------------------------------------------------------------------------
class _BreakerClusterSim(_BaseSim):
    """Гексагональный кластер мишеней внутри арены; биток выбивает шарики с отскоком."""

    def __init__(self, width: int, height: int, seed: int = 42) -> None:
        super().__init__(width, height, seed)
        self.arena_r = 425.0 * self.s
        self.orb_r = self.px(20.0, 3)
        self.cue_r = self.px(26.0, 4)
        self.ring_thick = self.px(4.5, 1)
        self.cue = {
            "x": float(self.cx),
            "y": float(self.cy + self.arena_r * 0.62),
            "vx": 420.0 * self.s,
            "vy": -610.0 * self.s,
        }
        self.trail: list[tuple[float, float]] = []
        self.orbs: list[dict] = []
        self._populate_cluster()

    def _populate_cluster(self) -> None:
        self.orbs.clear()
        step = self.orb_r * 2.25
        lim = self.arena_r * 0.64
        y = -lim * 0.85
        row = 0
        while y <= lim * 0.35:
            x_off = (step * 0.5) if row % 2 else 0.0
            x = -lim + x_off
            while x <= lim:
                if math.hypot(x, y) <= lim:
                    # Полосатая/диагональная неоновая раскраска кластера
                    c_idx = (row + int((x + lim) / max(1.0, step))) % len(_NEON_BGR)
                    self.orbs.append({
                        "x": float(self.cx + x),
                        "y": float(self.cy + y),
                        "col": _NEON_BGR[c_idx],
                    })
                x += step
            y += step * 0.87
            row += 1

    def step(self, dt: float) -> np.ndarray:
        self.t += dt
        frame = self._clear()
        g = 480.0 * self.s
        sdt = dt / SUBSTEPS

        for _ in range(SUBSTEPS):
            self.cue["vy"] += g * sdt
            self.cue["x"] += self.cue["vx"] * sdt
            self.cue["y"] += self.cue["vy"] * sdt

            dx = self.cue["x"] - self.cx
            dy = self.cue["y"] - self.cy
            dist = math.hypot(dx, dy) + 1e-6
            limit = self.arena_r - self.cue_r - self.ring_thick * 0.5
            if dist > limit:
                nx, ny = dx / dist, dy / dist
                self.cue["x"] = self.cx + nx * limit
                self.cue["y"] = self.cy + ny * limit
                vn = self.cue["vx"] * nx + self.cue["vy"] * ny
                if vn > 0:
                    self.cue["vx"] -= 2.02 * vn * nx
                    self.cue["vy"] -= 2.02 * vn * ny

            # Стабильная высокая энергия битка
            spd = math.hypot(self.cue["vx"], self.cue["vy"])
            min_spd = 520.0 * self.s
            max_spd = 860.0 * self.s
            if spd > 1e-3:
                clamped = max(min_spd, min(max_spd, spd))
                if abs(clamped - spd) > 1.0:
                    self.cue["vx"] *= clamped / spd
                    self.cue["vy"] *= clamped / spd

            hit_r = self.cue_r + self.orb_r
            remain: list[dict] = []
            bounced = False
            for o in self.orbs:
                ox = self.cue["x"] - o["x"]
                oy = self.cue["y"] - o["y"]
                od = math.hypot(ox, oy)
                if od < hit_r:
                    self._spawn_burst(o["x"], o["y"], o["col"], count=10, speed=260.0)
                    if not bounced and od > 1e-3:
                        nx, ny = ox / od, oy / od
                        vn = self.cue["vx"] * nx + self.cue["vy"] * ny
                        if vn < 0:
                            self.cue["vx"] -= 1.98 * vn * nx
                            self.cue["vy"] -= 1.98 * vn * ny
                        bounced = True
                else:
                    remain.append(o)
            self.orbs = remain

        if len(self.orbs) < 3:
            self._populate_cluster()

        self.trail.append((self.cue["x"], self.cue["y"]))
        if len(self.trail) > 12:
            self.trail.pop(0)

        _draw_neon_circle(frame, self.cx, self.cy, round(self.arena_r), _NEON_BGR[2], self.ring_thick)
        for o in self.orbs:
            self._draw_ball(frame, o["x"], o["y"], self.orb_r, o["col"])
        self._step_and_draw_sparks(dt, frame)
        self._draw_trail(frame, self.trail, (255, 255, 255), self.cue_r)
        self._draw_ball(frame, self.cue["x"], self.cue["y"], self.cue_r, (255, 255, 255))
        return frame


# ---------------------------------------------------------------------------
# 6. Лазерные битвы
# ---------------------------------------------------------------------------
class _LaserBattleSim(_BaseSim):
    """Круглая арена с 5 цветными секторами; лазерные лучи динамически вытесняют соседей."""

    def __init__(self, width: int, height: int, seed: int = 42) -> None:
        super().__init__(width, height, seed)
        self.arena_r = round(420.0 * self.s)
        self.ring_thick = self.px(4.5, 1)
        self.beam_thick = self.px(2.5, 1)
        self.colors = [_NEON_BGR[0], _NEON_BGR[1], _NEON_BGR[3], _NEON_BGR[4], _NEON_BGR[5]]
        self.sectors: list[dict] = []
        self._reset_sectors()

    def _reset_sectors(self) -> None:
        self.sectors.clear()
        n = 5
        step = 2.0 * math.pi / n
        for i in range(n):
            self.sectors.append({
                "col": self.colors[i % len(self.colors)],
                "weight": 1.0,
                "phase": float(self.rng.uniform(0.0, 2.0 * math.pi)),
                "freq": float(self.rng.uniform(1.3, 2.5)),
            })
        self.rot = 0.0
        self.step_angle = step

    def step(self, dt: float) -> np.ndarray:
        self.t += dt
        frame = self._clear()
        self.rot += 0.72 * dt

        # Каждый живой сектор борется за угловую площадь; слишком слабый вытесняется
        alive: list[dict] = []
        for s_item in self.sectors:
            delta = (0.48 * math.sin(self.t * s_item["freq"] + s_item["phase"]) - 0.05) * dt
            s_item["weight"] = max(0.0, s_item["weight"] + delta)
            if s_item["weight"] > 0.14:
                alive.append(s_item)
            else:
                self._spawn_burst(self.cx, self.cy, s_item["col"], count=16, speed=320.0)
        self.sectors = alive
        if len(self.sectors) <= 1:
            self._reset_sectors()

        total_w = sum(s_item["weight"] for s_item in self.sectors) or 1.0
        cur_deg = math.degrees(self.rot)
        inner_r = max(10, self.arena_r - self.px(6.0, 2))

        for s_item in self.sectors:
            span = 360.0 * (s_item["weight"] / total_w)
            end_deg = cur_deg + span
            col = s_item["col"]
            cv2.ellipse(
                frame,
                (self.cx, self.cy),
                (inner_r, inner_r),
                0.0,
                cur_deg,
                end_deg,
                _dim_bgr(col, 0.22),
                -1,
                cv2.LINE_AA,
            )
            rad = math.radians(cur_deg)
            lx = round(self.cx + math.cos(rad) * inner_r)
            ly = round(self.cy + math.sin(rad) * inner_r)
            _draw_neon_line(frame, (self.cx, self.cy), (lx, ly), col, self.beam_thick)
            cv2.line(frame, (self.cx, self.cy), (lx, ly), (255, 255, 255), max(1, self.beam_thick // 2), cv2.LINE_AA)
            if self.rng.random() < 0.28:
                frac = float(self.rng.uniform(0.35, 0.95))
                self._spawn_burst(
                    self.cx + math.cos(rad) * inner_r * frac,
                    self.cy + math.sin(rad) * inner_r * frac,
                    col,
                    count=2,
                    speed=180.0,
                )
            cur_deg = end_deg

        self._step_and_draw_sparks(dt, frame)
        _draw_neon_circle(frame, self.cx, self.cy, self.arena_r, (255, 255, 255), self.ring_thick)
        core_r = self.px(32.0 + 4.0 * math.sin(self.t * 8.0), 4)
        self._draw_ball(frame, self.cx, self.cy, core_r, (255, 255, 255))
        return frame


# ---------------------------------------------------------------------------
# 7. Кольца с мишенью
# ---------------------------------------------------------------------------
class _CoreRingsSim(_BaseSim):
    """8 плотных колец с проёмами + светящееся центральное ядро-мишень."""

    def __init__(self, width: int, height: int, seed: int = 42) -> None:
        super().__init__(width, height, seed)
        self.ball_r = self.px(15.0, 2)
        self.ring_thick = self.px(4.0, 1)
        self.core_r = 68.0 * self.s
        self.outer_bound = 435.0 * self.s
        self.rings: list[dict] = []
        self.trail: list[tuple[float, float]] = []
        self.core_pulse = 0.0
        self.bx = 0.0
        self.by = 0.0
        self.vx = 0.0
        self.vy = 0.0
        self._init_level()

    def _init_level(self) -> None:
        self.rings.clear()
        for k in range(8):
            r = 140.0 * self.s + k * 37.0 * self.s
            self.rings.append({
                "r": r,
                "angle": _norm_angle(k * 0.95),
                "omega": (1.0 + 0.16 * k) * (1.0 if k % 2 == 0 else -1.0),
                "gap": 0.95,
                "col": _NEON_BGR[k % len(_NEON_BGR)],
            })
        # Шарик стартует снаружи, пробивается внутрь к ядру-мишени
        self.bx = float(self.cx)
        self.by = float(self.cy - 432.0 * self.s)
        self.vx = float(self.rng.choice([-1.0, 1.0])) * 310.0 * self.s
        self.vy = 260.0 * self.s
        self.trail.clear()

    def step(self, dt: float) -> np.ndarray:
        self.t += dt
        frame = self._clear()
        self.core_pulse = max(0.0, self.core_pulse - dt * 2.5)
        g = 620.0 * self.s
        sdt = dt / SUBSTEPS
        broken: list[int] = []
        hit_core = False

        for _ in range(SUBSTEPS):
            self.vy += g * sdt
            self.bx += self.vx * sdt
            self.by += self.vy * sdt

            dx = self.bx - self.cx
            dy = self.by - self.cy
            dist = math.hypot(dx, dy) + 1e-6
            theta = _norm_angle(math.atan2(dy, dx))

            # Внешняя граница арены
            lim_out = self.outer_bound - self.ball_r
            if dist > lim_out:
                nx, ny = dx / dist, dy / dist
                self.bx = self.cx + nx * lim_out
                self.by = self.cy + ny * lim_out
                vn = self.vx * nx + self.vy * ny
                if vn > 0:
                    self.vx -= 2.0 * vn * nx
                    self.vy -= 2.0 * vn * ny

            for idx, rg in enumerate(self.rings):
                rg["angle"] = _norm_angle(rg["angle"] + rg["omega"] * sdt)
                r = rg["r"]
                band = self.ball_r + self.ring_thick * 0.55
                if abs(dist - r) <= band:
                    margin = min(rg["gap"] * 0.25, self.ball_r / max(r, 1.0))
                    in_gap = _angle_in_arc(
                        theta,
                        _norm_angle(rg["angle"] + margin),
                        max(0.05, rg["gap"] - 2.0 * margin),
                    )
                    if in_gap:
                        if dist < r - self.ball_r * 0.25 and idx not in broken:
                            broken.append(idx)
                    else:
                        nx, ny = dx / dist, dy / dist
                        if dist > r:
                            self.bx = self.cx + nx * (r + band)
                            self.by = self.cy + ny * (r + band)
                        else:
                            self.bx = self.cx + nx * (r - band)
                            self.by = self.cy + ny * (r - band)
                        vn = self.vx * nx + self.vy * ny
                        if (dist > r and vn < 0) or (dist < r and vn > 0):
                            self.vx -= 1.98 * vn * nx
                            self.vy -= 1.98 * vn * ny

            # Попадание в ядро-мишень!
            if math.hypot(self.bx - self.cx, self.by - self.cy) <= self.core_r + self.ball_r:
                hit_core = True
                break

        for idx in sorted(set(broken), reverse=True):
            rg = self.rings.pop(idx)
            for k in range(20):
                a = 2.0 * math.pi * k / 20.0
                self.sparks.append(
                    _Spark(
                        x=self.cx + math.cos(a) * rg["r"],
                        y=self.cy + math.sin(a) * rg["r"],
                        vx=math.cos(a) * 180.0 * self.s,
                        vy=math.sin(a) * 180.0 * self.s,
                        life=0.45,
                        max_life=0.45,
                        color=rg["col"],
                    )
                )

        if hit_core:
            self.core_pulse = 1.0
            self._spawn_burst(self.cx, self.cy, _NEON_BGR[5], count=32, speed=360.0)
            self._spawn_burst(self.cx, self.cy, _NEON_BGR[3], count=20, speed=260.0)
            self._init_level()

        self.trail.append((self.bx, self.by))
        if len(self.trail) > 16:
            self.trail.pop(0)

        _draw_neon_circle(frame, self.cx, self.cy, round(self.outer_bound), (60, 50, 75), max(1, self.ring_thick // 2))
        for rg in self.rings:
            s_deg = math.degrees(rg["angle"] + rg["gap"])
            e_deg = math.degrees(rg["angle"] + 2.0 * math.pi)
            _draw_neon_arc(frame, self.cx, self.cy, round(rg["r"]), s_deg, e_deg, rg["col"], self.ring_thick)

        # Ядро-мишень
        cr_outer = self.px((68.0 + 8.0 * self.core_pulse + 4.0 * math.sin(self.t * 6.0)), 6)
        _draw_neon_circle(frame, self.cx, self.cy, cr_outer, _NEON_BGR[5], self.ring_thick)
        _draw_neon_circle(frame, self.cx, self.cy, max(4, cr_outer // 2), _NEON_BGR[3], max(1, self.ring_thick - 1))
        self._draw_ball(frame, self.cx, self.cy, max(3, cr_outer // 4), (255, 255, 255))

        self._step_and_draw_sparks(dt, frame)
        self._draw_trail(frame, self.trail, _NEON_BGR[3], self.ball_r)
        self._draw_ball(frame, self.bx, self.by, self.ball_r, _NEON_BGR[3])
        return frame


# ---------------------------------------------------------------------------
# 8. Неоновые кольца
# ---------------------------------------------------------------------------
class _NeonRingsSim(_BaseSim):
    """Минималистичная классика: тонкие кольца с зазорами + 1 шарик с радужным шлейфом."""

    def __init__(self, width: int, height: int, seed: int = 42) -> None:
        super().__init__(width, height, seed)
        self.ball_r = self.px(16.0, 3)
        self.ring_thick = self.px(3.5, 1)
        self.rings: list[dict] = []
        self.trail: list[tuple[float, float]] = []
        self.bx = 0.0
        self.by = 0.0
        self.vx = 0.0
        self.vy = 0.0
        self._init_rings()

    def _init_rings(self) -> None:
        self.rings.clear()
        for idx in range(6):
            r = 155.0 * self.s + idx * 52.0 * self.s
            self.rings.append({
                "r": r,
                "angle": _norm_angle(idx * 1.15),
                "omega": (1.25 - 0.12 * idx) * (1.0 if idx % 2 == 0 else -1.0),
                "gap": 0.96,
                "col": _NEON_BGR[(idx + 4) % len(_NEON_BGR)],
                "flash": 0.0,
            })
        self.bx = float(self.cx + 20.0 * self.s)
        self.by = float(self.cy - 45.0 * self.s)
        self.vx = float(self.rng.choice([-1.0, 1.0])) * 320.0 * self.s
        self.vy = -120.0 * self.s
        self.trail.clear()

    def step(self, dt: float) -> np.ndarray:
        self.t += dt
        frame = self._clear()
        g = 1040.0 * self.s
        sdt = dt / SUBSTEPS
        broken: list[int] = []

        for _ in range(SUBSTEPS):
            self.vy += g * sdt
            self.bx += self.vx * sdt
            self.by += self.vy * sdt

            for idx, rg in enumerate(self.rings):
                rg["angle"] = _norm_angle(rg["angle"] + rg["omega"] * sdt)
                rg["flash"] = max(0.0, rg["flash"] - sdt * 3.0)
                r = rg["r"]
                dx = self.bx - self.cx
                dy = self.by - self.cy
                dist = math.hypot(dx, dy) + 1e-6
                band = self.ball_r + self.ring_thick * 0.55

                if abs(dist - r) <= band:
                    theta = _norm_angle(math.atan2(dy, dx))
                    margin = min(rg["gap"] * 0.25, self.ball_r / max(r, 1.0))
                    in_gap = _angle_in_arc(
                        theta,
                        _norm_angle(rg["angle"] + margin),
                        max(0.05, rg["gap"] - 2.0 * margin),
                    )
                    if in_gap:
                        if dist >= r + self.ball_r * 0.35 and idx not in broken:
                            broken.append(idx)
                    else:
                        nx, ny = dx / dist, dy / dist
                        if dist < r:
                            self.bx = self.cx + nx * (r - band)
                            self.by = self.cy + ny * (r - band)
                        else:
                            self.bx = self.cx + nx * (r + band)
                            self.by = self.cy + ny * (r + band)
                        vn = self.vx * nx + self.vy * ny
                        if (dist < r and vn > 0) or (dist > r and vn < 0):
                            self.vx -= 2.02 * vn * nx
                            self.vy -= 2.02 * vn * ny
                            rg["flash"] = 1.0
                            spd = math.hypot(self.vx, self.vy)
                            cap = 880.0 * self.s
                            if spd > cap:
                                self.vx *= cap / spd
                                self.vy *= cap / spd
                            self._spawn_burst(self.bx, self.by, rg["col"], count=4, speed=180.0)

        for idx in sorted(set(broken), reverse=True):
            rg = self.rings.pop(idx)
            for k in range(20):
                a = 2.0 * math.pi * k / 20.0
                self.sparks.append(
                    _Spark(
                        x=self.cx + math.cos(a) * rg["r"],
                        y=self.cy + math.sin(a) * rg["r"],
                        vx=math.cos(a) * 195.0 * self.s,
                        vy=math.sin(a) * 195.0 * self.s,
                        life=0.45,
                        max_life=0.45,
                        color=rg["col"],
                    )
                )

        if not self.rings or math.hypot(self.bx - self.cx, self.by - self.cy) > 470.0 * self.s:
            self._init_rings()

        self.trail.append((self.bx, self.by))
        if len(self.trail) > 18:
            self.trail.pop(0)

        for rg in self.rings:
            s_deg = math.degrees(rg["angle"] + rg["gap"])
            e_deg = math.degrees(rg["angle"] + 2.0 * math.pi)
            draw_col = _NEON_BGR[3] if rg["flash"] > 0.45 else rg["col"]
            _draw_neon_arc(frame, self.cx, self.cy, round(rg["r"]), s_deg, e_deg, draw_col, self.ring_thick)

        self._step_and_draw_sparks(dt, frame)
        self._draw_trail(frame, self.trail, (255, 255, 255), self.ball_r, rainbow=True)
        self._draw_ball(frame, self.bx, self.by, self.ball_r, (255, 255, 255))
        return frame


_SIM_MAP = {
    "ring_escape": _RingEscapeSim,
    "duplicator_traps": _DuplicatorTrapsSim,
    "spike_shaft": _SpikeShaftSim,
    "spiral_pipe": _SpiralPipeSim,
    "breaker_cluster": _BreakerClusterSim,
    "laser_battle": _LaserBattleSim,
    "core_rings": _CoreRingsSim,
    "neon_rings": _NeonRingsSim,
}

_CACHE_LOCK = threading.Lock()


def create_simulation(
    preset_id: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    seed: int = 42,
):
    """Возвращает симуляцию встроенного пресета (новый дизайн Retention Generator 2.0).

    Старые id сохранены как алиасы на пять новых сцен и шесть палитр
    (см. core.retention_generator.LEGACY_PRESET_MAP); неизвестный id — ValueError.
    """
    key = (preset_id or "").strip()
    if key not in RETENTION_PRESET_IDS:
        raise ValueError(f"Неизвестный пресет залипалки: '{preset_id}'")
    from core import retention_generator

    return retention_generator.create_legacy_preset_simulation(key, width=width, height=height, seed=seed)


def generate_frames(
    preset_id: str,
    count: int = 15,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    fps: int = DEFAULT_FPS,
    seed: int = 42,
) -> list[np.ndarray]:
    """Генерирует count BGR-кадров (используется для юнит-тестов и чётких превью)."""
    sim = create_simulation(preset_id, width=width, height=height, seed=seed)
    dt = 1.0 / max(1, int(fps))
    return [sim.step(dt).copy() for _ in range(max(1, int(count)))]


def render_preview_png(preset_id: str, size_mode: str = "hd") -> bytes:
    """Рендерит PNG-превью встроенного пресета в новом неоновом дизайне.

    Размеры сохранены для обратной совместимости: 'thumb' -> 240x180,
    'hd' -> 720x640 (см. core.retention_generator.render_legacy_preview_png).
    """
    from core import retention_generator

    return retention_generator.render_legacy_preview_png(preset_id, size_mode=size_mode)


def _retention_encoder_args(encoder: str) -> list[str]:
    """Параметры видеокодера для залипалки (единообразно с core.processor)."""
    enc = (encoder or "libx264").strip()
    if enc == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "23", "-b:v", "0"]
    if enc == "h264_qsv":
        return ["-c:v", "h264_qsv", "-global_quality", "22", "-preset", "medium"]
    if enc == "h264_amf":
        return ["-c:v", "h264_amf", "-quality", "balanced", "-rc", "cqp", "-qp_i", "22", "-qp_p", "22"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21"]


def render_retention_video(
    preset_id: str,
    duration: float,
    out_path: Path,
    ffmpeg: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    fps: int = DEFAULT_FPS,
    encoder: str = "libx264",
    cancel_event=None,
    log: Callable[[str], None] | None = None,
) -> Path:
    """Рендерит видео «залипалки» заданной длительности в out_path через rawvideo-пайп FFmpeg."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    w = max(64, int(width) // 2 * 2)
    h = max(64, int(height) // 2 * 2)
    fps_val = max(15, int(fps))
    dur = max(1.0, float(duration))
    total_frames = max(1, math.ceil(dur * fps_val))
    dt = 1.0 / fps_val

    if log:
        log(f"Генерация залипалки «{get_preset_info(preset_id)['name']}» ({w}x{h}, {dur:.1f} с)…")

    def _render_once(active_encoder: str) -> Path:
        sim = create_simulation(preset_id, width=w, height=h)
        staged = out_path.with_name(f".ret_tmp_{out_path.stem}_{int(time.time() * 1000)}.mp4")
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "bgr24",
            "-s", f"{w}x{h}", "-r", str(fps_val),
            "-i", "-",
            "-an",
            *_retention_encoder_args(active_encoder),
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            str(staged),
        ]

        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            env=runtime.clean_subprocess_env(),
            **runtime.subprocess_hidden_kwargs(),
        )
        stderr_chunks: list[str] = []

        def _drain_stderr() -> None:
            # stderr вычитывается пока кадры пишутся в stdin: иначе ffmpeg
            # блокируется на полном pipe-буфере, перестаёт читать stdin и
            # генерация зависает навсегда (взаимная блокировка пайпов).
            try:
                for line in proc.stderr:
                    stderr_chunks.append(line.decode("utf-8", errors="replace"))
            except (OSError, ValueError):
                pass

        stderr_reader = threading.Thread(target=_drain_stderr, daemon=True)
        stderr_reader.start()
        try:
            assert proc.stdin is not None
            try:
                for _ in range(total_frames):
                    if cancel_event is not None and cancel_event.is_set():
                        runtime.kill_process_tree(proc)
                        raise RuntimeError("Генерация залипалки отменена")
                    frame = sim.step(dt)
                    proc.stdin.write(frame.tobytes())
            except (BrokenPipeError, OSError) as exc:
                rc = proc.wait(timeout=15)
                stderr_reader.join(timeout=5)
                raise RuntimeError(
                    f"FFmpeg прервал приём кадров залипалки (код {rc}): "
                    f"{''.join(stderr_chunks)[-300:]}"
                ) from exc
            proc.stdin.close()
            try:
                rc = proc.wait(timeout=max(120.0, dur * 10.0))
            except subprocess.TimeoutExpired:
                runtime.kill_process_tree(proc)
                raise RuntimeError(
                    f"FFmpeg не завершил рендер залипалки за {max(120.0, dur * 10.0):.0f} с"
                )
            stderr_reader.join(timeout=10)
            stderr_data = "".join(stderr_chunks)
            if rc != 0 or not staged.is_file() or staged.stat().st_size < 1000:
                raise RuntimeError(f"FFmpeg сбой при рендере залипалки (код {rc}): {stderr_data[-300:]}")
            try:
                safe_replace_file(staged, out_path)
            except OSError:
                if not out_path.is_file() or out_path.stat().st_size < 1000:
                    raise
            return out_path
        except BaseException:
            runtime.kill_process_tree(proc)
            safe_unlink(staged)
            raise
        finally:
            for pipe in (proc.stdin, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass

    chosen_encoder = (encoder or "libx264").strip()
    if chosen_encoder not in ("libx264", "h264_nvenc", "h264_qsv", "h264_amf"):
        chosen_encoder = "libx264"

    try:
        return _render_once(chosen_encoder)
    except Exception as exc:
        if chosen_encoder != "libx264" and not (cancel_event is not None and cancel_event.is_set()):
            if log:
                log(f"Аппаратный кодер {chosen_encoder} не сработал для залипалки ({exc}) — переключаюсь на libx264")
            return _render_once("libx264")
        raise


def ensure_retention_clip(
    preset_id: str,
    min_duration: float,
    ffmpeg: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    fps: int = DEFAULT_FPS,
    encoder: str = "libx264",
    cache_dir: Path | None = None,
    cancel_event=None,
    log: Callable[[str], None] | None = None,
) -> Path:
    """Возвращает готовый (или кэшированный) MP4 «залипалки» достаточной длительности."""
    target_dir = Path(cache_dir) if cache_dir is not None else (paths.TEMP_DIR / "retention_bg")
    w = max(64, int(width) // 2 * 2)
    h = max(64, int(height) // 2 * 2)
    fps_val = max(15, int(fps))
    bucket = max(15, int(math.ceil(max(1.0, float(min_duration)) / 15.0) * 15))
    target = target_dir / f"{preset_id}_v{RETENTION_PREVIEW_VERSION}_{w}x{h}_{fps_val}fps_{bucket}s.mp4"
    with _CACHE_LOCK:
        if target.is_file() and target.stat().st_size > 10_000:
            return target
        return render_retention_video(
            preset_id,
            duration=float(bucket),
            out_path=target,
            ffmpeg=ffmpeg,
            width=w,
            height=h,
            fps=fps_val,
            encoder=encoder,
            cancel_event=cancel_event,
            log=log,
        )
