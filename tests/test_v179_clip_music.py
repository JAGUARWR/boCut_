"""Офлайн-тесты v1.7.9: фоновая музыка клипов, лимит 59 с, FFmpeg-сведение и API."""
from __future__ import annotations

import json
import math
import re
import shutil
import struct
import subprocess
import tempfile
import unittest
import wave
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from core import ai_assistant
from core import local_analyze
from core import paths
from core import pipeline
from core import processor
from core import smart_cutter
from core import splitter
from core import uniquifier
from core.processor import BannerSettings, Segment
from core.transcriber import Word
from studio.server import config_bridge, jobs
from studio.server.app import create_app
from studio.server.db import StudioDB


def _find_tool(name: str) -> str | None:
    root = Path(__file__).resolve().parent.parent
    for cand in (root / "tools" / f"{name}.exe", root / "tools" / name):
        if cand.is_file():
            return str(cand)
    return shutil.which(name)


def _make_wav(path: Path, seconds: float = 1.0, rate: int = 44100) -> None:
    frames = bytearray()
    total = int(seconds * rate)
    for i in range(total):
        sample = int(12000 * math.sin(2.0 * math.pi * 440.0 * i / rate))
        frames += struct.pack("<h", sample)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(bytes(frames))


def _ffprobe(path: Path, ffprobe: str) -> dict:
    proc = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries",
         "format=duration:stream=codec_type,codec_name,width,height",
         "-of", "json", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
    )
    if proc.returncode != 0:
        raise AssertionError(proc.stderr)
    return json.loads(proc.stdout)


def validate_command_graph(
    cmd: list[str], *, source_has_audio: bool, expect_audio: bool | None = None,
) -> list[str]:
    """Статически проверяет filter_complex и -map: метки, пады, входы и отсутствие -af."""
    if expect_audio is None:
        expect_audio = source_has_audio
    problems: list[str] = []
    if "-filter_complex" not in cmd:
        return ["нет -filter_complex"]
    graph = cmd[cmd.index("-filter_complex") + 1]
    maps = [cmd[i + 1] for i, tok in enumerate(cmd) if tok == "-map" and i + 1 < len(cmd)]
    input_count = sum(1 for tok in cmd if tok == "-i")
    if input_count < 1:
        problems.append("нет входов -i")
    if expect_audio:
        if not any(m == "0:a?" or m.startswith("0:a") or m == "[a_out]" for m in maps):
            problems.append(f"нет аудио в -map: {maps}")
    else:
        if any(m.startswith("0:a") or m == "[a_out]" for m in maps):
            problems.append(f"аудио замаплено без ожидаемой дорожки: {maps}")
    if not source_has_audio:
        if "[0:a" in graph:
            problems.append("filter_complex ссылается на [0:a] при source_has_audio=False")
        if "-af" in cmd:
            problems.append("-af задан при source_has_audio=False")
    if "[a_out]" in maps and "-af" in cmd:
        problems.append("-af смешан с filter_complex audio map")

    chains = [c.strip() for c in graph.split(";") if c.strip()]
    defined: list[str] = []
    consumed: Counter[str] = Counter()
    mapped_labels = {m.strip("[]") for m in maps if m.startswith("[")}
    chain_info: list[tuple[list[str], list[str], str]] = []
    for idx, chain in enumerate(chains):
        rest = chain
        ins: list[str] = []
        while rest.startswith("["):
            end = rest.find("]")
            if end == -1:
                problems.append(f"chain {idx}: незакрытая входная метка")
                break
            ins.append(rest[1:end])
            rest = rest[end + 1:]
        outs = re.findall(r"\[([^\]]+)\]", rest)
        filt = re.sub(r"\[[^\]]+\]", "", rest).strip()
        if not filt:
            problems.append(f"chain {idx}: пустая цепочка фильтров")
        if not outs:
            problems.append(f"chain {idx}: нет выходной метки")
        for raw in ins:
            if re.match(r"^\d+:", raw):
                num = int(raw.split(":", 1)[0])
                if num >= input_count:
                    problems.append(f"chain {idx}: вход [{raw}] вне списка -i ({input_count})")
                if not source_has_audio and raw.startswith("0:a"):
                    problems.append(f"chain {idx}: [0:a] при source_has_audio=False")
            else:
                consumed[raw] += 1
                if raw not in defined:
                    problems.append(f"chain {idx}: неизвестный вход [{raw}]")
        for out in outs:
            if out in defined:
                problems.append(f"chain {idx}: дублирующаяся выходная метка [{out}]")
            defined.append(out)
        chain_info.append((ins, outs, chain))
    for out in defined:
        count = consumed[out]
        if out in mapped_labels:
            if count != 0:
                problems.append(f"метка [{out}] одновременно в -map и внутри графа")
        elif count != 1:
            problems.append(f"выходная метка [{out}] использована {count} раз(а)")
    for m in maps:
        if m.startswith("["):
            if m.strip("[]") not in defined:
                problems.append(f"-map {m}: метка не определена")
    return problems


class TestMusicAPI(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.music_dir = self.root / "music"
        self.music_dir.mkdir()
        self.temp_dir = self.root / "temp"
        self.temp_dir.mkdir()
        self.enterContext(patch.object(paths, "music_dir", return_value=self.music_dir))
        self.enterContext(patch.object(paths, "TEMP_DIR", self.temp_dir))
        self.db = StudioDB(self.root / "studio.db")
        self.app = create_app(
            db=self.db,
            job_manager=Mock(is_busy=lambda: False),
            web_dist=self.root,
            api_token="music-test",
        )
        self.client = TestClient(self.app, headers={"X-API-Token": "music-test"})
        self.addCleanup(self.client.close)
        self.addCleanup(self.app.state.shutdown_services)

    def test_upload_list_assets_delete_and_reject_bad_files(self) -> None:
        wav_path = self.root / "src.wav"
        _make_wav(wav_path, 1.0)
        wav_bytes = wav_path.read_bytes()
        up = self.client.post(
            "/api/music/upload",
            files={"file": ("My Track.wav", wav_bytes, "audio/wav")},
        )
        self.assertEqual(up.status_code, 200, up.text)
        data = up.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["uploaded"]["name"], "My Track.wav")
        self.assertGreater(data["uploaded"]["size"], 1000)
        self.assertAlmostEqual(data["uploaded"]["duration"], 1.0, delta=0.15)
        self.assertTrue((self.music_dir / "My Track.wav").is_file())

        listed = self.client.get("/api/music")
        self.assertEqual(listed.status_code, 200, listed.text)
        names = [item["name"] for item in listed.json()["music"]]
        self.assertEqual(names, ["My Track.wav"])
        self.assertGreater(listed.json()["music"][0]["duration"], 0.7)

        assets = self.client.get("/api/assets")
        self.assertEqual(assets.status_code, 200, assets.text)
        self.assertIn("music", assets.json())
        self.assertEqual(assets.json()["music"][0]["name"], "My Track.wav")

        # Не-аудио с допустимым расширением отклоняется по ffprobe.
        bad_audio = self.client.post(
            "/api/music/upload",
            files={"file": ("fake.mp3", b"not an audio stream at all", "audio/mpeg")},
        )
        self.assertEqual(bad_audio.status_code, 400, bad_audio.text)
        self.assertFalse((self.music_dir / "fake.mp3").exists())

        bad_ext = self.client.post(
            "/api/music/upload",
            files={"file": ("script.exe", b"MZ", "application/octet-stream")},
        )
        self.assertEqual(bad_ext.status_code, 400, bad_ext.text)
        self.assertEqual(sorted(p.name for p in self.music_dir.iterdir()), ["My Track.wav"])

        # Удаление: только basename из music_dir; path traversal отклоняется.
        outside = self.root / "evil.wav"
        _make_wav(outside, 0.2)
        for path in ("/api/music/..%2Fevil.wav", "/api/music/..%5Cevil.wav"):
            trav = self.client.delete(path)
            self.assertIn(trav.status_code, (400, 404), trav.text)
        self.assertTrue(outside.is_file())
        del_ok = self.client.delete("/api/music/My%20Track.wav")
        self.assertEqual(del_ok.status_code, 200, del_ok.text)
        self.assertEqual(del_ok.json()["music"], [])
        self.assertFalse((self.music_dir / "My Track.wav").exists())
        self.assertEqual(self.client.delete("/api/music/missing.wav").status_code, 404)

    def test_patch_clip_clamps_with_music_and_null_clears_override(self) -> None:
        dummy = self.root / "source.mp4"
        dummy.write_bytes(b"not a real video")
        project = self.db.create_project(
            title="Music API",
            source_url_or_path=str(dummy),
            source_mode="video",
            config={"music_file": "track.wav", "music_volume": 0.25},
            output_dir=str(self.root / "project_out"),
        )
        clip = self.db.replace_project_clips(
            project["id"],
            [{
                "index_num": 0, "title": "Клип", "start_sec": 0.0, "end_sec": 70.0,
                "duration_sec": 70.0, "rel_start_sec": 0.0, "rel_end_sec": 70.0,
                "words": [],
            }],
        )[0]
        clamped = self.client.patch(
            f"/api/clips/{clip['id']}",
            json={"end_sec": 75.0, "overrides": {"music_file": "track.wav", "music_volume": 0.4}},
        )
        self.assertEqual(clamped.status_code, 200, clamped.text)
        c1 = clamped.json()["clip"]
        self.assertAlmostEqual(float(c1["end_sec"]), 59.0, delta=0.01)
        self.assertAlmostEqual(float(c1["duration_sec"]), 59.0, delta=0.01)
        self.assertEqual(c1["overrides"].get("music_file"), "track.wav")
        self.assertAlmostEqual(float(c1["overrides"].get("music_volume")), 0.4)

        # «Без музыки» в per-clip overrides сохраняется как null и снимает лимит.
        cleared = self.client.patch(
            f"/api/clips/{clip['id']}",
            json={"end_sec": 65.0, "overrides": {"music_file": None}},
        )
        self.assertEqual(cleared.status_code, 200, cleared.text)
        c2 = cleared.json()["clip"]
        self.assertAlmostEqual(float(c2["end_sec"]), 65.0, delta=0.01)
        self.assertIn("music_file", c2["overrides"])
        self.assertIsNone(c2["overrides"]["music_file"])


class TestMusicDurationCapAndSelection(unittest.TestCase):
    def _sysinfo(self) -> SimpleNamespace:
        return SimpleNamespace(
            ffmpeg=_find_tool("ffmpeg") or "ffmpeg",
            ffprobe=_find_tool("ffprobe") or "ffprobe",
            encoder="libx264",
            hardware=None,
        )

    def test_config_bridge_clamps_clip_and_movie_parts_when_music_selected(self) -> None:
        cfg = {
            "source_mode": "movies",
            "mode": "duration",
            "clip_len": 120,
            "movie_part_len": 90,
            "music_file": "track.mp3",
            "music_volume": 0.4,
            "music_fade_out": True,
        }
        merged = config_bridge.merge_studio_config({}, cfg)
        self.assertEqual(merged["clip_len"], 59.0)
        self.assertEqual(merged["movie_part_len"], 59.0)
        self.assertEqual(merged["music_file"], "track.mp3")
        self.assertEqual(merged["music_volume"], 0.4)
        job_cfg = config_bridge.build_job_config("movie.mp4", cfg, self._sysinfo(), Path("out"))
        self.assertEqual(job_cfg.clip_len, 59.0)
        self.assertEqual(job_cfg.movie_part_len, 59.0)
        self.assertEqual(job_cfg.music_file, "track.mp3")
        self.assertEqual(job_cfg.music_volume, 0.4)
        self.assertTrue(job_cfg.music_fade_out)

        no_music = config_bridge.build_job_config(
            "movie.mp4",
            {"source_mode": "movies", "mode": "duration", "clip_len": 90, "movie_part_len": 75},
            self._sysinfo(), Path("out"),
        )
        self.assertEqual(no_music.clip_len, 90.0)
        self.assertEqual(no_music.movie_part_len, 75.0)
        self.assertIsNone(no_music.music_file)

        cleared = config_bridge.merge_studio_config(cfg, {"music_file": None})
        self.assertIsNone(cleared["music_file"])
        self.assertEqual(cleared["clip_len"], 120.0)

    def test_moment_selection_limits_smart_local_and_ai(self) -> None:
        cfg = SimpleNamespace(
            search_engine="smart", ai_count=2, clip_len=90.0, source_mode="video",
            smart_fill_mode="strict", music_file="track.mp3", music_volume=0.25,
            music_fade_out=True, max_clips=None,
        )
        long_candidate = local_analyze.Candidate(
            start=0.0, end=85.0, score=80.0, parts={}, title="Длинный", text="текст",
        )
        logs: list[str] = []
        with patch.object(smart_cutter, "find_smart_clips", return_value=[long_candidate]) as smart:
            got, used = pipeline._find_moment_candidates(
                [], 100.0, cfg, Path("v.mp4"),
                on_progress=lambda _s, _f: None, log=logs.append,
            )
        self.assertTrue(used)
        kw = smart.call_args.kwargs
        self.assertLessEqual(kw["max_len"], 59.0)
        self.assertLessEqual(kw["target_len"], 59.0)
        self.assertLessEqual(kw["min_len"], 59.0)
        self.assertTrue(kw.get("music"))
        self.assertLessEqual(got[0].end - got[0].start, 59.0 + 1e-6)

        # Fallback на быстрый локальный поиск тоже ограничен 59 с.
        fallback_candidate = local_analyze.Candidate(
            start=10.0, end=95.0, score=70.0, parts={}, title="Локальный", text="текст",
        )
        local_logs: list[str] = []
        with (
            patch.object(smart_cutter, "find_smart_clips", side_effect=RuntimeError("no E5")),
            patch.object(local_analyze, "find_local", return_value=[fallback_candidate]) as local_mock,
        ):
            got_local, used_local = pipeline._find_moment_candidates(
                [], 120.0, cfg, Path("v.mp4"),
                on_progress=lambda _s, _f: None, log=local_logs.append,
            )
        self.assertFalse(used_local)
        lkw = local_mock.call_args.kwargs
        self.assertLessEqual(lkw["max_dur"], 59.0)
        self.assertLessEqual(lkw["target_dur"], 59.0)
        self.assertLessEqual(lkw["min_dur"], 59.0)
        self.assertTrue(lkw.get("music"))
        self.assertLessEqual(got_local[0].end - got_local[0].start, 59.0 + 1e-6)

        # AI-отбор: границы запроса и ответа ограничены 59 с.
        ai_cfg = SimpleNamespace(**{**cfg.__dict__, "search_engine": "ai"})
        ai_result = {
            "moments": [{"start": 5.0, "end": 90.0, "title": "AI", "score": 88}],
            "remaining": 10, "limit": 12,
        }
        with patch.object(ai_assistant, "select_moments_with_ai", return_value=ai_result) as ai_call:
            got_ai, _ = pipeline._find_moment_candidates(
                [], 120.0, ai_cfg, Path("v.mp4"),
                on_progress=lambda _s, _f: None, log=lambda _m: None,
            )
        akw = ai_call.call_args.kwargs
        self.assertLessEqual(akw["max_duration"], 59)
        self.assertLessEqual(akw["min_duration"], 59)
        self.assertTrue(akw.get("music"))
        self.assertLessEqual(got_ai[0].end - got_ai[0].start, 59.0 + 1e-6)

    def test_ai_local_and_smart_functions_clamp_when_music_flag(self) -> None:
        segments = [{"start": 0.0, "end": 20.0, "text": "Почему это важно?"}]
        with (
            patch.object(ai_assistant, "is_enabled", return_value=True),
            patch.object(
                ai_assistant, "_post",
                return_value={"moments": [{"start": 0, "end": 19, "title": "x", "score": 80}]},
            ) as post,
        ):
            res = ai_assistant.select_moments_with_ai(
                segments, num_clips=1, min_duration=70, max_duration=120, music=True,
            )
        payload = post.call_args.args[1]
        self.assertLessEqual(payload["max_duration"], 59)
        self.assertLessEqual(payload["min_duration"], 59)
        self.assertLessEqual(res["moments"][0]["end"] - res["moments"][0]["start"], 59.0)

        words = [
            Word(text=f"Слово{i}", start=float(i), end=float(i) + 0.9)
            for i in range(100)
        ]
        curve = [-18.0] * 100
        local = local_analyze.find_local(
            words, 100.0, count=2, min_dur=70, max_dur=100, target_dur=90,
            energy=(curve, -18.0), music=True,
        )
        self.assertTrue(local)
        for cand in local:
            self.assertLessEqual(cand.end - cand.start, 59.0 + 1e-6)
            bounds = cand.parts.get("render_bounds")
            if bounds:
                self.assertLessEqual(bounds[1] - bounds[0], 59.0 + 1e-6)

        class FlatEncoder:
            def encode(self, texts, **_kw):
                import numpy as np
                return np.ones((len(texts), 1), dtype=np.float32)

        smart = smart_cutter.find_smart_clips(
            words, 100.0, count=1, min_len=70, max_len=100, target_len=90,
            embedder=FlatEncoder(), smart_fill_mode="fill", music=True,
        )
        for cand in smart:
            self.assertLessEqual(cand.end - cand.start, 59.0 + 1e-6)


class TestMusicFFmpegGraphAndRender(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.ffmpeg = _find_tool("ffmpeg")
        cls.ffprobe = _find_tool("ffprobe")
        if not cls.ffmpeg or not cls.ffprobe:
            raise unittest.SkipTest("FFmpeg/FFprobe не найдены")
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name).resolve()
        cls.music_dir = cls.root / "music"
        cls.music_dir.mkdir()
        cls.track = cls.music_dir / "track.wav"
        _make_wav(cls.track, 1.0)
        cls.base_av = cls.root / "base_av.mp4"
        cls.base_silent = cls.root / "base_silent.mp4"
        cls.banner = cls.root / "banner.png"
        cls.subtitles = cls.root / "sub.ass"
        cls.subtitles.write_text(
            "[Script Info]\nScriptType: v4.00+\n\n[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:00.00,0:00:04.00,Default,,0,0,0,,Test\n",
            encoding="utf-8",
        )
        for dest, extra_in, audio_args in (
            (cls.base_av, ["-f", "lavfi", "-i", "sine=f=440:r=48000:d=2"], ["-c:a", "aac", "-shortest"]),
            (cls.base_silent, [], ["-an"]),
        ):
            cmd = [
                cls.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=s=360x640:r=30:d=2", *extra_in,
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                *audio_args, str(dest),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            if proc.returncode != 0:
                raise AssertionError(proc.stderr)
        proc = subprocess.run(
            [cls.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
             "-i", "color=c=red@1.0:s=160x80:d=0.1", "-frames:v", "1", str(cls.banner)],
            capture_output=True, text=True, timeout=60,
        )
        if proc.returncode != 0:
            raise AssertionError(proc.stderr)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def setUp(self) -> None:
        self.enterContext(patch.object(paths, "music_dir", return_value=self.music_dir))

    def _command(
        self, *, has_audio: bool, uniquify: bool = True, banner_pause: bool = False,
        retention: bool = False, censor: bool = True,
    ) -> list[str]:
        segment = Segment(0.0, 4.0)
        timed_plan = None
        banner = None
        banner_has_audio = False
        if banner_pause:
            banner = BannerSettings(path=str(self.banner), pause_video=True)
            timed_plan = (1.0, 3.0)
            banner_has_audio = False
        return processor.build_command(
            self.ffmpeg, self.base_av, segment, self.root / "out.mp4",
            "blur", "libx264", banner=banner,
            subtitles=str(self.subtitles), timed_plan=timed_plan,
            banner_has_audio=banner_has_audio,
            audio_filter=processor.build_audio_filter(None, segment.duration),
            censor_intervals=[(0.4, 0.7)] if censor else None,
            retention_video=str(self.banner) if retention else None,
            overlay_image_path=str(self.banner),
            uniquify_mode="light" if uniquify else "off",
            has_audio=has_audio,
            music_file="track.wav",
            music_volume=0.25,
            music_fade_out=True,
        )

    def test_filtergraph_matrix_with_music_is_valid(self) -> None:
        for has_audio in (True, False):
            for uniquify in (True, False):
                for banner_pause in (True, False):
                    for retention in (True, False):
                        for censor in (True, False):
                            with self.subTest(
                                has_audio=has_audio, uniquify=uniquify,
                                banner_pause=banner_pause, retention=retention, censor=censor,
                            ):
                                cmd = self._command(
                                    has_audio=has_audio, uniquify=uniquify,
                                    banner_pause=banner_pause, retention=retention, censor=censor,
                                )
                                problems = validate_command_graph(
                                    cmd, source_has_audio=has_audio, expect_audio=True,
                                )
                                self.assertEqual(problems, [], cmd[cmd.index("-filter_complex") + 1])
                                self.assertIn("-stream_loop", cmd)
                                li = cmd.index("-stream_loop")
                                self.assertEqual(cmd[li + 1], "-1")
                                graph = cmd[cmd.index("-filter_complex") + 1]
                                self.assertIn("atrim=0:", graph)
                                self.assertIn("volume=0.250", graph)
                                self.assertIn("afade=t=out", graph)
                                has_main_audio = has_audio or banner_pause
                                if has_main_audio:
                                    self.assertIn(
                                        "amix=inputs=2:duration=first:dropout_transition=2:normalize=0",
                                        graph,
                                    )
                                    self.assertIn("alimiter=limit=0.95[a_out]", graph)
                                elif not banner_pause:
                                    # Немой исходник без баннера: музыка сразу становится [a_out].
                                    self.assertNotIn(
                                        "amix=inputs=2:duration=first:dropout_transition=2",
                                        graph,
                                    )
                                self.assertIn("[a_out]", cmd)
                                self.assertNotIn("-af", cmd)
                                if not has_audio:
                                    self.assertNotIn("[0:a", graph)

        # Без затухания фильтр afade не добавляется.
        cmd_no_fade = processor.build_command(
            self.ffmpeg, self.base_silent, Segment(0.0, 4.0), self.root / "o.mp4",
            "center", "libx264", has_audio=False,
            music_file="track.wav", music_volume=0.3, music_fade_out=False,
        )
        graph = cmd_no_fade[cmd_no_fade.index("-filter_complex") + 1]
        self.assertNotIn("afade=t=out", graph)
        self.assertIn("volume=0.300", graph)
        self.assertEqual(
            validate_command_graph(cmd_no_fade, source_has_audio=False, expect_audio=True), []
        )

    def test_music_cap_with_slow_uniquify_and_pause_banner(self) -> None:
        plan = uniquifier.make_plan("light", 90.0, seed=7)
        plan = processor.replace(plan, speed=0.95, trim_start=0.0, trim_end=0.0, source_duration=90.0)
        cmd = processor.build_command(
            self.ffmpeg, self.base_av, Segment(0.0, 90.0), self.root / "long.mp4",
            "center", "libx264", has_audio=True,
            uniquify_plan=plan, music_file="track.wav",
        )
        t_values = [float(cmd[i + 1]) for i, tok in enumerate(cmd) if tok == "-t" and i + 1 < len(cmd)]
        self.assertGreaterEqual(len(t_values), 2)
        self.assertLessEqual(t_values[0], 59.0 * 0.95 + 1e-6)
        self.assertLessEqual(min(t_values[1:]), 59.0 + 1e-6)
        self.assertLessEqual(processor.music_max_source_duration(0.95), 59.0 * 0.95)

        banner = BannerSettings(path=str(self.banner), pause_video=True)
        cmd_pause = processor.build_command(
            self.ffmpeg, self.base_av, Segment(0.0, 90.0), self.root / "long_pause.mp4",
            "center", "libx264", banner=banner, timed_plan=(1.0, 3.0),
            has_audio=True, uniquify_plan=plan, music_file="track.wav",
        )
        t_pause = [float(cmd_pause[i + 1]) for i, tok in enumerate(cmd_pause) if tok == "-t" and i + 1 < len(cmd_pause)]
        self.assertLessEqual(t_pause[0], 59.0 * 0.95 - 1.0 + 0.01)
        self.assertLessEqual(min(t_pause[1:]), 59.0 + 1e-6)

    def test_real_render_two_second_mp4_with_music_audio_and_silent_source(self) -> None:
        for label, source, expected_src_audio in (
            ("audio", self.base_av, True),
            ("silent", self.base_silent, False),
        ):
            with self.subTest(source=label):
                out_dir = self.root / f"render_{label}"
                out_dir.mkdir()
                rendered = processor.render_clips(
                    self.ffmpeg,
                    source,
                    [Segment(0.0, 2.0)],
                    out_dir,
                    "center",
                    "libx264",
                    workers=1,
                    below_normal=False,
                    music_file="track.wav",
                    music_volume=0.25,
                    music_fade_out=True,
                )
                self.assertEqual(len(rendered), 1)
                movie = rendered[0]
                self.assertTrue(movie.is_file())
                self.assertGreater(movie.stat().st_size, 10000)
                info = _ffprobe(movie, self.ffprobe)
                streams = info["streams"]
                video = next(s for s in streams if s["codec_type"] == "video")
                self.assertEqual(video["codec_name"], "h264")
                self.assertEqual((video["width"], video["height"]), (1080, 1920))
                audio = next(s for s in streams if s["codec_type"] == "audio")
                self.assertEqual(audio["codec_name"], "aac")
                self.assertAlmostEqual(float(info["format"]["duration"]), 2.0, delta=0.25)
                self.assertEqual(expected_src_audio, source == self.base_av)

    def test_rerender_clip_with_music_truncates_end_and_logs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            db = StudioDB(root / "studio.db")
            project = db.create_project(
                title="Music rerender",
                source_url_or_path=str(self.base_av),
                source_mode="video",
                config={"music_file": None},
                output_dir=str(root / "out"),
            )
            clips = db.replace_project_clips(
                project["id"],
                [{
                    "index_num": 0, "title": "Долгий", "start_sec": 0.0, "end_sec": 80.0,
                    "duration_sec": 80.0, "rel_start_sec": 0.0, "rel_end_sec": 80.0,
                    "words": [], "overrides": {"music_file": "track.wav", "music_volume": 0.25},
                }],
            )
            clip = clips[0]
            proj = db.get_project(project["id"])
            mgr = jobs.JobManager(db)
            captured: dict = {}

            def fake_render_clips(ffmpeg, src_media, segments, work_dir, *args, **kwargs):
                captured["segments"] = list(segments)
                captured["music_file"] = kwargs.get("music_file")
                captured["music_volume"] = kwargs.get("music_volume")
                out = work_dir / "clip.mp4"
                out.write_bytes(b"x" * 15000)
                return [out]

            sysinfo = SimpleNamespace(
                ffmpeg=self.ffmpeg, ffprobe=self.ffprobe, encoder="libx264", hardware=None,
            )
            job_cfg = pipeline.JobConfig(
                src=str(self.base_av), crop_mode="center", encoder="libx264",
                ffmpeg=self.ffmpeg, ffprobe=self.ffprobe,
                music_file="track.wav", music_volume=0.25, music_fade_out=True,
            )
            logs: list[str] = []
            with (
                patch.object(paths, "TEMP_DIR", root / "temp"),
                patch.object(jobs, "build_job_config", return_value=job_cfg),
                patch.object(processor, "has_video_stream", return_value=True),
                patch.object(jobs, "_build_clip_ass", return_value=(None, None)),
                patch.object(jobs, "_make_thumb", return_value=""),
                patch.object(jobs, "render_clips", side_effect=fake_render_clips),
                patch.object(jobs, "check_system", return_value=sysinfo),
                patch.object(mgr, "_append_log", side_effect=lambda _pid, msg: logs.append(msg)),
            ):
                target = mgr._rerender_single_clip_atomic(proj, clip, self.base_av, sysinfo)
            self.assertTrue(target.is_file())
            seg = captured["segments"][0]
            self.assertLessEqual(seg.duration, 59.0 + 1e-6)
            self.assertEqual(captured["music_file"], "track.wav")
            self.assertEqual(captured["music_volume"], 0.25)
            updated = db.get_clip(clip["id"])
            self.assertLessEqual(float(updated["end_sec"]), 59.0 + 0.01)
            self.assertLessEqual(float(updated["duration_sec"]), 59.0 + 0.01)
            self.assertTrue(any("59" in line and "музык" in line.lower() for line in logs), logs)


if __name__ == "__main__":
    unittest.main()
