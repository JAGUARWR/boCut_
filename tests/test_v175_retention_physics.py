"""Офлайн-тесты v1.7.5: физика/геометрия сцен, тонкая настройка и совместимость API."""
from __future__ import annotations

import math
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
from fastapi.testclient import TestClient

from core import retention_generator
from core.fs_utils import safe_replace_file
from studio.server import app as studio_app
from studio.server.db import StudioDB
from studio.server.jobs import JobManager

SCENES = (
    "ring_escape",
    "growing_bounce",
    "territory_clash",
    "pendulum_wave",
    "marble_cascade",
)
FINE_PARAMS = (
    "speed_mult",
    "gravity",
    "object_scale",
    "density",
    "trail_length",
    "glow_intensity",
)


def _assert_finite_pos(name: str, x: float, y: float, margin: float, w: int, h: int) -> None:
    if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(margin)):
        raise AssertionError(f"{name}: нечисловые координаты {x}, {y}, {margin}")
    eps = 0.75
    if x - margin < -eps or x + margin > w + eps or y - margin < -eps or y + margin > h + eps:
        raise AssertionError(f"{name}: выход за кадр ({x:.1f}, {y:.1f}), r={margin:.1f}, кадр {w}x{h}")


def _check_scene_state(sim, scene: str) -> None:
    w, h = sim.w, sim.h
    if scene == "ring_escape":
        _assert_finite_pos("ring_escape.ball", sim.bx, sim.by, sim.ball_r, w, h)
        dist = math.hypot(sim.bx - sim.cx, sim.by - sim.cy)
        if dist + sim.ball_r > sim.outer_r + 1.0:
            raise AssertionError("ring_escape: шар вышел за внешнюю арену")
        for idx, rg in enumerate(sim.rings):
            for key in ("r", "target", "angle", "omega", "gap", "flash"):
                if not math.isfinite(float(rg[key])):
                    raise AssertionError(f"ring_escape.ring[{idx}].{key} не число")
            if not (-math.pi - 1e-6 <= float(rg["angle"]) <= math.pi + 1e-6):
                raise AssertionError(f"ring_escape: угол прорези не нормализован: {rg['angle']}")
            if float(rg["r"]) <= 0.0 or float(rg["r"]) > sim.max_ring_r + 1.5:
                raise AssertionError("ring_escape: радиус кольца вне допустимого диапазона")
        for sw in sim.shockwaves:
            for key in ("x", "y", "r", "speed", "life"):
                if not math.isfinite(float(sw[key])):
                    raise AssertionError(f"ring_escape.shockwave.{key} не число")
    elif scene == "growing_bounce":
        if not all(math.isfinite(float(v)) for v in (sim.x, sim.y, sim.vx, sim.vy, sim.r)):
            raise AssertionError("growing_bounce: нечисловое состояние")
        _assert_finite_pos("growing_bounce.ball", sim.x, sim.y, sim.r, w, h)
        dist = math.hypot(sim.x - sim.cx, sim.y - sim.cy)
        if dist + sim.r > sim.arena_r + 1e-2:
            raise AssertionError("growing_bounce: шар вышел за круглую арену")
        if sim.r < sim.base_r - 1e-6 or sim.r > sim.max_r + 1e-6:
            raise AssertionError("growing_bounce: радиус вне [base_r, max_r]")
    elif scene == "territory_clash":
        if not (2 <= len(sim.balls) <= 4):
            raise AssertionError("territory_clash: количество шаров должно быть 2..4")
        if sim.owner.shape != (sim.rows, sim.cols):
            raise AssertionError("territory_clash: сетка владельцев не совпадает с размерами")
        for idx, ball in enumerate(sim.balls):
            if not all(math.isfinite(float(ball[k])) for k in ("x", "y", "vx", "vy")):
                raise AssertionError(f"territory_clash.ball[{idx}] нечисловой")
            _assert_finite_pos(f"territory_clash.ball[{idx}]", float(ball["x"]), float(ball["y"]), sim.ball_r, w, h)
    elif scene == "pendulum_wave":
        if sim.wave_count not in (2, 3):
            raise AssertionError("pendulum_wave: должно быть 2..3 бегущих волны")
        if len(sim.items) != sim.count:
            raise AssertionError("pendulum_wave: количество маятников не совпадает")
        for idx, item in enumerate(sim.items):
            bx, by = sim._bob_pos(item)
            if not all(math.isfinite(float(v)) for v in (item["px"], item["py"], item["theta"], bx, by)):
                raise AssertionError(f"pendulum_wave.item[{idx}] нечисловой")
            _assert_finite_pos(f"pendulum_wave.bob[{idx}]", bx, by, sim.bob_r, w, h)
    elif scene == "marble_cascade":
        for idx, ball in enumerate(sim.balls):
            if not all(math.isfinite(float(ball[k])) for k in ("x", "y", "vx", "vy")):
                raise AssertionError(f"marble_cascade.ball[{idx}] нечисловой")
            _assert_finite_pos(f"marble_cascade.ball[{idx}]", float(ball["x"]), float(ball["y"]), sim.ball_r, w, h)
        for idx, pin in enumerate(sim.pins):
            if not all(math.isfinite(float(pin[k])) for k in ("x", "y", "flash", "cd")):
                raise AssertionError(f"marble_cascade.pin[{idx}] нечисловой")
            _assert_finite_pos(f"marble_cascade.pin[{idx}]", float(pin["x"]), float(pin["y"]), sim.pin_r, w, h)
            if float(pin["flash"]) < -1e-9 or float(pin["flash"]) > 1.0 + 1e-6:
                raise AssertionError("marble_cascade: flash пина вне [0, 1]")
        # Сетка пинов треугольная и без наложений.
        for i in range(len(sim.pins)):
            for j in range(i + 1, len(sim.pins)):
                dist = math.hypot(
                    float(sim.pins[i]["x"]) - float(sim.pins[j]["x"]),
                    float(sim.pins[i]["y"]) - float(sim.pins[j]["y"]),
                )
                if dist < sim.pin_r * 2.0 - 1e-6:
                    raise AssertionError("marble_cascade: пины перекрываются")
        if not (sim.coll_top < sim.coll_bottom <= h and sim.left < sim.right <= w):
            raise AssertionError("marble_cascade: коллекторы вне кадра")
        for collector in sim.collectors:
            if int(collector["hits"]) < 0 or not (0.0 <= float(collector["flash"]) <= 1.0):
                raise AssertionError("marble_cascade: некорректное состояние коллектора")


class TestRetentionPhysicsV175(unittest.TestCase):
    def test_all_five_scenes_120_steps_no_nan_or_offscreen(self) -> None:
        param_variants = (
            {},
            {
                "object_scale": 1.6,
                "density": 1.8,
                "speed_mult": 2.0,
                "gravity": 2.0,
                "trail_length": 1.0,
                "glow_intensity": 1.5,
            },
        )
        for scene in SCENES:
            for variant in param_variants:
                sim = retention_generator.create_scene_sim(
                    scene,
                    "cyberpunk",
                    width=220,
                    height=184,
                    seed=42,
                    sound_enabled=True,
                    **variant,
                )
                for step in range(120):
                    frame = sim.step(1.0 / 30.0)
                    self.assertEqual(frame.shape, (sim.h, sim.w, 3), scene)
                    self.assertEqual(frame.dtype, np.uint8, scene)
                    self.assertTrue(np.isfinite(frame.astype(np.float32)).all(), f"{scene} кадр {step}")
                    _check_scene_state(sim, scene)
                self.assertEqual(retention_generator.SUBSTEPS, 4)

    def test_ring_escape_bounces_breaks_and_expands_new_ring(self) -> None:
        sim = retention_generator.create_scene_sim(
            "ring_escape",
            "cyberpunk",
            width=260,
            height=220,
            seed=42,
            sound_enabled=True,
        )
        saw_shockwave = False
        saw_expansion_after_break = False
        break_step = -1
        prev_break = sim.break_count
        prev_ring_ids = {id(rg) for rg in sim.rings}
        for step in range(120):
            sim.step(1.0 / 30.0)
            if sim.shockwaves:
                saw_shockwave = True
            if sim.break_count > prev_break:
                prev_break = sim.break_count
                break_step = step
                new_rings = [rg for rg in sim.rings if id(rg) not in prev_ring_ids]
                if any(
                    float(rg["r"]) > sim.last_broken_radius
                    and float(rg["target"]) > float(rg["start"])
                    for rg in new_rings
                ):
                    saw_expansion_after_break = True
            prev_ring_ids = {id(rg) for rg in sim.rings}
        self.assertGreaterEqual(sim.break_count, 1, "шар не пробил ни одного кольца")
        self.assertGreaterEqual(sim.bounce_count, 1, "не зафиксирован отскок от кольца/арены")
        self.assertGreaterEqual(break_step, 0)
        self.assertGreater(sim.last_broken_radius, 0.0)
        self.assertTrue(saw_shockwave, "при проходе через прорезь не появилась ударная волна")
        self.assertTrue(saw_expansion_after_break, "новое кольцо не расширяется снаружи")
        for rg in sim.rings:
            self.assertGreaterEqual(float(rg["angle"]), -math.pi - 1e-6)
            self.assertLessEqual(float(rg["angle"]), math.pi + 1e-6)

    def test_growing_bounce_stays_inside_circle_and_grows(self) -> None:
        sim = retention_generator.create_scene_sim(
            "growing_bounce",
            "synthwave",
            width=260,
            height=220,
            seed=11,
            sound_enabled=True,
        )
        r0 = sim.r
        self.assertGreater(sim.max_r, r0)
        hits_before = sim.bounce_count
        for _ in range(120):
            sim.step(1.0 / 30.0)
            dist = math.hypot(sim.x - sim.cx, sim.y - sim.cy)
            self.assertLessEqual(dist + sim.r, sim.arena_r + 1e-2)
        self.assertGreater(sim.bounce_count, hits_before, "шар не коснулся арены")
        self.assertTrue(sim.r > r0 or sim.explode_count > 0, "шар не вырос и не взорвался-сбросился")
        self.assertGreaterEqual(sim.explode_count, 0)
        self.assertGreater(len(sim.sound_events), 0)

    def test_territory_clash_changes_cells_and_density_controls_balls(self) -> None:
        sim = retention_generator.create_scene_sim(
            "territory_clash",
            "pastel",
            width=260,
            height=220,
            seed=7,
            sound_enabled=True,
        )
        initial_owner = sim.owner.copy()
        for _ in range(120):
            sim.step(1.0 / 30.0)
            _check_scene_state(sim, "territory_clash")
        self.assertTrue((sim.owner != initial_owner).any(), "территория не изменилась")
        self.assertGreater(sim.changes_count, 0)
        low = retention_generator.create_scene_sim(
            "territory_clash", "cyberpunk", width=180, height=160, density=0.5
        )
        high = retention_generator.create_scene_sim(
            "territory_clash", "cyberpunk", width=180, height=160, density=1.8
        )
        self.assertEqual(len(low.balls), 2)
        self.assertEqual(len(high.balls), 4)

    def test_pendulum_harmonic_phases_and_marble_collectors(self) -> None:
        sim = retention_generator.create_scene_sim(
            "pendulum_wave",
            "gold",
            width=240,
            height=200,
            seed=3,
            density=1.5,
        )
        self.assertEqual(sim.wave_count, 3)
        self.assertAlmostEqual(sim._theta_at(0, 0.0), sim.amplitude, places=6)
        self.assertAlmostEqual(sim._theta_at(1, 0.0), sim.amplitude, places=6)
        t_probe = 0.37
        expected_freq = sim.f0 + 2 * sim.df
        self.assertAlmostEqual(
            sim._theta_at(2, t_probe),
            sim.amplitude * math.cos(2.0 * math.pi * expected_freq * t_probe),
            places=6,
        )
        for _ in range(120):
            sim.step(1.0 / 30.0)
            _check_scene_state(sim, "pendulum_wave")

        marble = retention_generator.create_scene_sim(
            "marble_cascade",
            "acid",
            width=260,
            height=220,
            seed=5,
            sound_enabled=True,
        )
        for _ in range(120):
            marble.step(1.0 / 30.0)
            _check_scene_state(marble, "marble_cascade")
        self.assertGreater(marble.recycled_count, 0, "поток шаров не дошёл до коллекторов")
        self.assertGreater(sum(int(c["hits"]) for c in marble.collectors), 0)
        self.assertTrue(any(float(p["flash"]) > 0.0 for p in marble.pins) or marble.recycled_count > 0)

    def test_fine_params_are_wired_into_scenes(self) -> None:
        # speed_mult и legacy-совместимость
        fast = retention_generator.create_scene_sim("ring_escape", "cyberpunk", speed_mult=2.0)
        fast.step(1.0 / 30.0)
        self.assertAlmostEqual(fast.sim_t, 2.0 / 30.0, places=6)
        legacy_fast = retention_generator.create_scene_sim("ring_escape", "cyberpunk", speed="fast")
        self.assertAlmostEqual(legacy_fast.speed_mult, 1.4, places=6)
        legacy_slow = retention_generator.create_scene_sim("ring_escape", "cyberpunk", speed="slow")
        self.assertAlmostEqual(legacy_slow.speed_mult, 0.7, places=6)

        # gravity
        low_g = retention_generator.create_scene_sim(
            "ring_escape", "cyberpunk", width=240, height=200, seed=9, gravity=0.3
        )
        high_g = retention_generator.create_scene_sim(
            "ring_escape", "cyberpunk", width=240, height=200, seed=9, gravity=2.0
        )
        vy0 = low_g.vy
        low_g.step(1.0 / 30.0)
        high_g.step(1.0 / 30.0)
        self.assertGreater(high_g.vy - vy0, low_g.vy - vy0)

        # object_scale
        small = retention_generator.create_scene_sim(
            "growing_bounce", "ice", width=240, height=200, seed=4, object_scale=0.6
        )
        large = retention_generator.create_scene_sim(
            "growing_bounce", "ice", width=240, height=200, seed=4, object_scale=1.6
        )
        self.assertGreater(large.r, small.r)

        # density
        sparse = retention_generator.create_scene_sim(
            "pendulum_wave", "ice", width=300, height=260, seed=4, density=0.5
        )
        dense = retention_generator.create_scene_sim(
            "pendulum_wave", "ice", width=300, height=260, seed=4, density=1.8
        )
        self.assertGreater(dense.count, sparse.count)
        self.assertEqual(sparse.wave_count, 2)

        # trail_length
        no_trail = retention_generator.create_scene_sim(
            "growing_bounce", "gold", width=240, height=200, seed=4, trail_length=0.0
        )
        long_trail = retention_generator.create_scene_sim(
            "growing_bounce", "gold", width=240, height=200, seed=4, trail_length=1.0
        )
        for _ in range(10):
            no_trail.step(1.0 / 30.0)
            long_trail.step(1.0 / 30.0)
        self.assertEqual(len(no_trail.trail), 0)
        self.assertGreater(len(long_trail.trail), 0)

        # glow_intensity
        dim = retention_generator.create_scene_sim(
            "ring_escape", "cyberpunk", width=200, height=176, seed=4, glow_intensity=0.0
        )
        bright = retention_generator.create_scene_sim(
            "ring_escape", "cyberpunk", width=200, height=176, seed=4, glow_intensity=1.5
        )
        dim_frame = dim.step(1.0 / 30.0)
        bright_frame = bright.step(1.0 / 30.0)
        self.assertFalse(np.array_equal(dim_frame, bright_frame))
        self.assertGreater(float(bright_frame.astype(np.int64).sum()), float(dim_frame.astype(np.int64).sum()))


class TestRetentionGeneratorValidationV175(unittest.TestCase):
    def test_validate_accepts_ranges_and_maps_legacy_speed(self) -> None:
        valid = retention_generator.validate_generation_params(
            scene="marble_cascade",
            palette="pastel",
            speed="fast",
            speed_mult=1.75,
            gravity=0.4,
            object_scale=1.4,
            density=1.6,
            trail_length=0.9,
            glow_intensity=1.2,
        )
        self.assertEqual(valid["scene"], "marble_cascade")
        self.assertEqual(valid["palette"], "pastel")
        self.assertEqual(valid["speed"], "fast")
        self.assertAlmostEqual(valid["speed_mult"], 1.75)
        self.assertAlmostEqual(valid["gravity"], 0.4)
        self.assertAlmostEqual(valid["object_scale"], 1.4)
        self.assertAlmostEqual(valid["density"], 1.6)
        self.assertAlmostEqual(valid["trail_length"], 0.9)
        self.assertAlmostEqual(valid["glow_intensity"], 1.2)

        defaults = retention_generator.validate_generation_params()
        self.assertAlmostEqual(defaults["speed_mult"], 1.0)
        self.assertAlmostEqual(defaults["gravity"], 1.0)
        self.assertAlmostEqual(defaults["object_scale"], 1.0)
        self.assertAlmostEqual(defaults["density"], 1.0)
        self.assertAlmostEqual(defaults["trail_length"], 0.65)
        self.assertAlmostEqual(defaults["glow_intensity"], 1.0)

        self.assertAlmostEqual(
            retention_generator.validate_generation_params(speed="slow")["speed_mult"], 0.7
        )
        self.assertAlmostEqual(
            retention_generator.validate_generation_params(speed="normal")["speed_mult"], 1.0
        )
        self.assertAlmostEqual(
            retention_generator.validate_generation_params(speed="fast")["speed_mult"], 1.4
        )
        # Явно переданный speed_mult имеет приоритет над legacy-кодом speed.
        overridden = retention_generator.validate_generation_params(speed="slow", speed_mult=1.9)
        self.assertAlmostEqual(overridden["speed_mult"], 1.9)

        # Граничные значения всех шести параметров допустимы.
        extremes = retention_generator.validate_generation_params(
            speed_mult=0.5,
            gravity=0.3,
            object_scale=0.6,
            density=0.5,
            trail_length=0.0,
            glow_intensity=0.0,
        )
        self.assertAlmostEqual(extremes["speed_mult"], 0.5)
        self.assertAlmostEqual(extremes["glow_intensity"], 0.0)
        extremes_hi = retention_generator.validate_generation_params(
            speed_mult=2.0,
            gravity=2.0,
            object_scale=1.6,
            density=1.8,
            trail_length=1.0,
            glow_intensity=1.5,
        )
        self.assertAlmostEqual(extremes_hi["speed_mult"], 2.0)
        self.assertAlmostEqual(extremes_hi["glow_intensity"], 1.5)

    def test_validate_rejects_out_of_range_fine_params(self) -> None:
        bad_cases = [
            {"speed_mult": 0.49},
            {"speed_mult": 2.01},
            {"speed_mult": "abc"},
            {"speed_mult": float("nan")},
            {"gravity": 0.29},
            {"gravity": 2.01},
            {"gravity": "x"},
            {"gravity": float("inf")},
            {"object_scale": 0.59},
            {"object_scale": 1.61},
            {"object_scale": "big"},
            {"density": 0.49},
            {"density": 1.81},
            {"density": "dense"},
            {"trail_length": -0.01},
            {"trail_length": 1.01},
            {"trail_length": "long"},
            {"glow_intensity": -0.01},
            {"glow_intensity": 1.51},
            {"glow_intensity": "bright"},
        ]
        for bad in bad_cases:
            with self.assertRaises(ValueError, msg=str(bad)):
                retention_generator.validate_generation_params(**bad)


class TestRetentionGeneratorApiV175(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.ret_dir = self.root / "retentions"
        self.ret_dir.mkdir(parents=True, exist_ok=True)
        self.db = StudioDB(self.root / "studio.db")
        self.token = "tok-v175"
        self.jobs = mock.MagicMock(spec=JobManager)
        self.app = studio_app.create_app(
            db=self.db,
            job_manager=self.jobs,
            web_dist=self.root / "no_dist",
            api_token=self.token,
        )
        self.client = TestClient(self.app, headers={"X-API-Token": self.token})
        self._patches = [
            mock.patch.object(studio_app.runtime, "retentions_dir", return_value=self.ret_dir),
            mock.patch.object(studio_app, "check_system", return_value=SimpleNamespace(ffmpeg="ffmpeg")),
        ]
        for patch in self._patches:
            patch.start()

    def tearDown(self) -> None:
        for patch in reversed(self._patches):
            patch.stop()
        self._tmp.cleanup()

    def _wait_status(self, job_id: str, *, timeout: float = 5.0) -> dict:
        deadline = time.time() + timeout
        last: dict = {}
        while time.time() < deadline:
            resp = self.client.get(f"/api/retentions/generator/status/{job_id}")
            self.assertEqual(resp.status_code, 200, resp.text)
            last = resp.json()
            if last.get("status") != "running":
                return last
            time.sleep(0.03)
        self.fail(f"Задача не завершилась за {timeout} с: {last}")

    def test_meta_exposes_fine_param_ranges_and_defaults(self) -> None:
        resp = self.client.get("/api/retentions/generator/meta")
        self.assertEqual(resp.status_code, 200, resp.text)
        params = resp.json()["params"]
        expected = {
            "speed_mult": (0.5, 2.0, 1.0),
            "gravity": (0.3, 2.0, 1.0),
            "object_scale": (0.6, 1.6, 1.0),
            "density": (0.5, 1.8, 1.0),
            "trail_length": (0.0, 1.0, 0.65),
            "glow_intensity": (0.0, 1.5, 1.0),
        }
        for key, (lo, hi, default) in expected.items():
            self.assertIn(key, params, f"нет метаданных {key}")
            self.assertAlmostEqual(params[key]["min"], lo)
            self.assertAlmostEqual(params[key]["max"], hi)
            self.assertAlmostEqual(params[key]["default"], default)
        self.assertEqual(params["fps"]["options"], [30, 60])
        self.assertEqual([o["id"] for o in params["speed"]["options"]], ["slow", "normal", "fast"])

    def test_start_rejects_out_of_range_fine_params_with_400(self) -> None:
        bad_payloads = [
            {"scene": "ring_escape", "palette": "cyberpunk", "duration_sec": 30, "speed_mult": 0.3},
            {"scene": "ring_escape", "palette": "cyberpunk", "duration_sec": 30, "speed_mult": 2.5},
            {"scene": "ring_escape", "palette": "cyberpunk", "duration_sec": 30, "gravity": 0.1},
            {"scene": "ring_escape", "palette": "cyberpunk", "duration_sec": 30, "gravity": 2.6},
            {"scene": "ring_escape", "palette": "cyberpunk", "duration_sec": 30, "object_scale": 0.4},
            {"scene": "ring_escape", "palette": "cyberpunk", "duration_sec": 30, "object_scale": 2.0},
            {"scene": "ring_escape", "palette": "cyberpunk", "duration_sec": 30, "density": 0.2},
            {"scene": "ring_escape", "palette": "cyberpunk", "duration_sec": 30, "density": 2.2},
            {"scene": "ring_escape", "palette": "cyberpunk", "duration_sec": 30, "trail_length": -0.5},
            {"scene": "ring_escape", "palette": "cyberpunk", "duration_sec": 30, "trail_length": 1.5},
            {"scene": "ring_escape", "palette": "cyberpunk", "duration_sec": 30, "glow_intensity": -0.1},
            {"scene": "ring_escape", "palette": "cyberpunk", "duration_sec": 30, "glow_intensity": 1.9},
            {"scene": "ring_escape", "palette": "cyberpunk", "duration_sec": 30, "speed_mult": "abc"},
            {"scene": "ring_escape", "palette": "cyberpunk", "duration_sec": 30, "gravity": "abc"},
            {"scene": "ring_escape", "palette": "cyberpunk", "duration_sec": 30, "object_scale": "abc"},
            {"scene": "ring_escape", "palette": "cyberpunk", "duration_sec": 30, "density": "abc"},
            {"scene": "ring_escape", "palette": "cyberpunk", "duration_sec": 30, "trail_length": "abc"},
            {"scene": "ring_escape", "palette": "cyberpunk", "duration_sec": 30, "glow_intensity": "abc"},
        ]
        for payload in bad_payloads:
            resp = self.client.post("/api/retentions/generator/start", json=payload)
            self.assertEqual(resp.status_code, 400, f"{payload}: {resp.text}")

    def test_backward_compatible_old_start_without_fine_params_and_speed_fast(self) -> None:
        captured: dict = {}

        def fake_render(scene, palette, out_path, **kwargs):
            captured.update({"scene": scene, "palette": palette, **kwargs})
            out = Path(out_path)
            part = out.with_name(out.name + ".part")
            part.write_bytes(b"fake-mp4" * 300)
            safe_replace_file(part, out)
            progress_cb = kwargs.get("progress_cb")
            if progress_cb:
                progress_cb(100)
            return out

        with mock.patch.object(retention_generator, "render_scene_video", side_effect=fake_render):
            resp = self.client.post(
                "/api/retentions/generator/start",
                json={
                    "scene": "growing_bounce",
                    "palette": "acid",
                    "duration_sec": 15,
                    "fps": 30,
                    "speed": "fast",
                    "aspect": "half",
                    "sound_enabled": True,
                    "sound_volume": 0.35,
                    "seed": 123,
                    "name": "legacy_ok",
                },
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            body = resp.json()
            self.assertTrue(body["ok"])
            final = self._wait_status(body["job_id"])
        self.assertEqual(final["status"], "done", final)
        self.assertEqual(final["name"], "legacy_ok.mp4")
        self.assertTrue((self.ret_dir / "legacy_ok.mp4").is_file())
        self.assertEqual(captured["scene"], "growing_bounce")
        self.assertEqual(captured["palette"], "acid")
        self.assertAlmostEqual(float(captured["speed_mult"]), 1.4)
        self.assertAlmostEqual(float(captured["gravity"]), 1.0)
        self.assertAlmostEqual(float(captured["object_scale"]), 1.0)
        self.assertAlmostEqual(float(captured["density"]), 1.0)
        self.assertAlmostEqual(float(captured["trail_length"]), 0.65)
        self.assertAlmostEqual(float(captured["glow_intensity"]), 1.0)

    def test_new_start_passes_fine_params_to_renderer_and_status(self) -> None:
        captured: dict = {}

        def fake_render(scene, palette, out_path, **kwargs):
            captured.update({"scene": scene, "palette": palette, **kwargs})
            out = Path(out_path)
            part = out.with_name(out.name + ".part")
            part.write_bytes(b"fine-mp4" * 300)
            safe_replace_file(part, out)
            return out

        with mock.patch.object(retention_generator, "render_scene_video", side_effect=fake_render):
            resp = self.client.post(
                "/api/retentions/generator/start",
                json={
                    "scene": "ring_escape",
                    "palette": "ice",
                    "duration_sec": 15,
                    "fps": 60,
                    "speed": "normal",
                    "aspect": "full",
                    "sound_enabled": False,
                    "sound_volume": 0.0,
                    "speed_mult": 1.8,
                    "gravity": 0.6,
                    "object_scale": 1.4,
                    "density": 1.5,
                    "trail_length": 0.9,
                    "glow_intensity": 0.7,
                    "seed": 55,
                    "name": "fine_ok",
                },
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            body = resp.json()
            final = self._wait_status(body["job_id"])
        self.assertEqual(final["status"], "done", final)
        self.assertAlmostEqual(float(captured["speed_mult"]), 1.8)
        self.assertAlmostEqual(float(captured["gravity"]), 0.6)
        self.assertAlmostEqual(float(captured["object_scale"]), 1.4)
        self.assertAlmostEqual(float(captured["density"]), 1.5)
        self.assertAlmostEqual(float(captured["trail_length"]), 0.9)
        self.assertAlmostEqual(float(captured["glow_intensity"]), 0.7)
        self.assertAlmostEqual(float(final["speed_mult"]), 1.8)
        self.assertAlmostEqual(float(final["glow_intensity"]), 0.7)


if __name__ == "__main__":
    unittest.main()
