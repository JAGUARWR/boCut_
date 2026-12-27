"""Юнит-тесты редактора клипов: ASS с hidden/censored, пик в FFmpeg, API и словарь мата.

Запуск из корня проекта:
    .venv\\Scripts\\python.exe -m unittest tests.test_clip_editor -v
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import processor, splitter, transcriber  # noqa: E402
from studio.server import app as studio_app  # noqa: E402
from studio.server.db import StudioDB  # noqa: E402
from studio.server.jobs import JobManager  # noqa: E402


class TestAssHiddenAndCensored(unittest.TestCase):
    def test_karaoke_ass_skips_hidden_censors_word_and_preserves_timings(self):
        cues = [
            {
                "start": 0.0,
                "end": 3.0,
                "words": [
                    {"word": "Привет", "start": 0.0, "end": 0.7},
                    {"word": "секрет", "start": 0.8, "end": 1.3, "hidden": True},
                    {"word": "блядь", "start": 1.4, "end": 2.0, "censored": True},
                    {"word": "мир", "start": 2.1, "end": 2.9},
                ],
            }
        ]
        with tempfile.TemporaryDirectory() as tmp:
            ass = Path(tmp) / "kar.ass"
            transcriber.write_ass_karaoke(cues, ass, uppercase=True)
            txt = ass.read_text(encoding="utf-8")

        self.assertNotIn("секрет", txt.lower())
        self.assertNotIn("блядь", txt.lower())
        self.assertIn("***", txt)
        self.assertIn("ПРИВЕТ", txt)
        self.assertIn("МИР", txt)
        # Тайминг первого слова тянется до следующего видимого слова (1.40 с -> \k140), а не 0.80 с
        self.assertIn("{\\k140}ПРИВЕТ", txt)
        self.assertIn("{\\k70}***", txt)
        self.assertIn("{\\k90}МИР", txt)

    def test_ass_events_with_word_flags_and_write_ass(self):
        words = [
            transcriber.Word(10.0, 10.5, "Раз"),
            transcriber.Word(10.6, 11.0, "скрыть", hidden=True),
            transcriber.Word(11.1, 11.7, "пиздец", censored=True),
            transcriber.Word(11.8, 12.3, "два"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            ass = Path(tmp) / "phrases.ass"
            transcriber.write_ass(words, 10.0, 13.0, ass)
            txt = ass.read_text(encoding="utf-8")
        self.assertIn("Раз *** два", txt)
        self.assertNotIn("скрыть", txt)
        self.assertNotIn("пиздец", txt)

        # Прямая передача dict-событий в write_ass_events
        events = [
            {"start": 10.0, "end": 10.5, "text": "слово"},
            {"start": 10.5, "end": 11.0, "text": "убрать", "hidden": True},
            {"start": 11.0, "end": 12.0, "text": "мат", "censored": True},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            ass2 = Path(tmp) / "events.ass"
            transcriber.write_ass_events(events, 10.0, 12.5, ass2)
            txt2 = ass2.read_text(encoding="utf-8")
        self.assertIn("слово", txt2)
        self.assertNotIn("убрать", txt2)
        self.assertIn("***", txt2)
        self.assertNotIn(",мат", txt2)


class TestFfmpegCensorBeep(unittest.TestCase):
    def test_censor_intervals_standalone_and_with_timed_banner(self):
        seg = splitter.Segment(0.0, 30.0)
        cmd = processor.build_command(
            "ffmpeg",
            "in.mp4",
            seg,
            "out.mp4",
            "center",
            "libx264",
            censor_intervals=[(1.2, 1.8), (5.0, 5.4)],
        )
        graph = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("volume=enable='between(t,1.200,1.800)':volume=0", graph)
        self.assertIn("volume=enable='between(t,5.000,5.400)':volume=0", graph)
        self.assertIn("sine=frequency=1000:duration=30.000", graph)
        self.assertIn("volume=0.22,volume='if(between(t,1.200,1.800)+between(t,5.000,5.400),1,0)':eval=frame", graph)
        self.assertIn("amix=inputs=2:duration=first:normalize=0[a_out]", graph)
        self.assertEqual(cmd[cmd.index("-map", cmd.index("-map") + 1) + 1], "[a_out]")

        # Совместно с timed_banner: запикивание должно идти ДО дакинга и микширования баннера
        banner = processor.BannerSettings(path="b.mp4", position="top", offset_y=280, scale_pct=60)
        with mock.patch("core.processor._probe_banner_codec", return_value="h264"):
            cmd_b = processor.build_command(
                "ffmpeg",
                "in.mp4",
                seg,
                "out.mp4",
                "center",
                "libx264",
                banner=banner,
                timed_plan=(10.0, 20.0),
                banner_has_audio=True,
                censor_intervals=[(2.0, 2.6)],
            )
        graph_b = cmd_b[cmd_b.index("-filter_complex") + 1]
        self.assertIn("[a_muted][a_beep]amix=inputs=2:duration=first:normalize=0[a_cens]", graph_b)
        self.assertIn("[a_cens]volume=", graph_b)
        self.assertIn("[a_duck];", graph_b)
        self.assertLess(graph_b.index("[a_cens]"), graph_b.index("[a_duck]"))

    def test_censor_intervals_merge_above_25(self):
        # 30 близких интервалов (< 0.15 с) должны слиться до <= 25
        many = [(i * 0.5, i * 0.5 + 0.42) for i in range(30)]
        merged = processor.normalize_censor_intervals(many, duration=20.0)
        self.assertLessEqual(len(merged), 25)
        self.assertGreater(len(merged), 0)


class TestProfanityDictionary(unittest.TestCase):
    def test_mat_detected_without_false_positives(self):
        for bad in ("Блядь!", "хуй,", "пиздец", "нахуй", "Ебать", "сука", "выблядок", "заебись", "похуй"):
            self.assertTrue(transcriber.is_profane_ru(bad), f"Ожидалось срабатывание на {bad!r}")

        for ok in (
            "оскорблять",
            "оскорбление",
            "ребёнок",
            "ребенок",
            "употреблять",
            "хлеб",
            "рубля",
            "команда",
            "художник",
            "худой",
            "хуже",
            "хулиган",
            "подстрахуй",
            "эпизод",
            "мудрый",
            "сабля",
            "тебя",
            "себя",
        ):
            self.assertFalse(transcriber.is_profane_ru(ok), f"Ложное срабатывание на {ok!r}")


class TestClipEditorApi(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.db = StudioDB(self.tmp / "studio.db")
        self.jobs = mock.MagicMock(spec=JobManager)
        self.app = studio_app.create_app(db=self.db, job_manager=self.jobs, web_dist=self.tmp / "no_dist")
        self.client = TestClient(self.app, headers={"X-API-Token": self.app.state.api_token})

    def tearDown(self):
        self._tmp.cleanup()

    def test_editor_get_patch_trim_and_filmstrip_and_rerender(self):
        src = self.tmp / "full.mp4"
        src.write_bytes(b"video")
        proj = self.db.create_project("Test", str(src), "video", {"crop_mode": "blur"})
        self.db.update_project(
            proj["id"],
            source_media_path=str(src),
            transcript=[
                {"word": "До", "start": 16.0, "end": 16.8},
                {"word": "Привет", "start": 20.1, "end": 20.6},
                {"word": "мат", "start": 21.0, "end": 21.5},
                {"word": "После", "start": 32.0, "end": 32.7},
            ],
        )
        clips = self.db.replace_project_clips(
            proj["id"],
            [
                {
                    "index_num": 0,
                    "title": "Клип 1",
                    "start_sec": 20.0,
                    "end_sec": 30.0,
                    "source_media_path": str(src),
                    "rel_start_sec": 20.0,
                    "rel_end_sec": 30.0,
                    "status": "ready",
                    "mp4_path": str(src),
                    "words": [
                        {"word": "Привет", "start": 20.1, "end": 20.6},
                        {"word": "мат", "start": 21.0, "end": 21.5},
                    ],
                }
            ],
        )
        cid = clips[0]["id"]
        sysinfo = SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264")

        with (
            mock.patch.object(studio_app, "check_system", return_value=sysinfo),
            mock.patch.object(studio_app.splitter, "probe_duration", return_value=120.0),
        ):
            ed = self.client.get(f"/api/clips/{cid}/editor")
            self.assertEqual(ed.status_code, 200)
            body = ed.json()
            self.assertEqual(body["min_start"], 0.0)
            self.assertEqual(body["max_end"], 90.0)
            # Должны подтянуться слова «До» и «После» из transcript проекта
            self.assertEqual([w["word"] for w in body["words"]], ["До", "Привет", "мат", "После"])

            # Подрезка начала на -3 с и пометка слов hidden/censored
            patch_resp = self.client.patch(
                f"/api/clips/{cid}",
                json={
                    "title": "Обновлённый клип",
                    "start_sec": 17.0,
                    "end_sec": 31.0,
                    "words": [
                        {"word": "До", "start": 16.0, "end": 16.8},
                        {"word": "Привет", "start": 20.1, "end": 20.6, "hidden": True},
                        {"word": "мат", "start": 21.0, "end": 21.5, "censored": True},
                    ],
                    "overrides": {"hook_text": "ТОП", "hook_enabled": True},
                },
            )
            self.assertEqual(patch_resp.status_code, 200)
            updated = patch_resp.json()["clip"]
            self.assertEqual(updated["start_sec"], 17.0)
            self.assertEqual(updated["end_sec"], 31.0)
            self.assertEqual(updated["rel_start_sec"], 17.0)
            self.assertEqual(updated["rel_end_sec"], 31.0)
            self.assertEqual(updated["duration_sec"], 14.0)
            words_by_text = {word["word"]: word for word in updated["words"]}
            self.assertTrue(words_by_text["Привет"]["hidden"])
            self.assertTrue(words_by_text["мат"]["censored"])

            # Проверяем генерацию filmstrip и перерендер
            def fake_ffmpeg(args, **_kwargs):
                pattern = Path(args[-1])
                for n in range(1, 11):
                    pattern.with_name(f"frame_{n:02d}.jpg").write_bytes(b"jpg")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            with (
                mock.patch.object(studio_app.paths, "TEMP_DIR", self.tmp),
                mock.patch.object(studio_app, "run_hidden", side_effect=fake_ffmpeg),
            ):
                fs = self.client.get(f"/api/clips/{cid}/filmstrip")
                self.assertEqual(fs.status_code, 200)
                self.assertEqual(len(fs.json()["frames"]), 10)
                frame_img = self.client.get(fs.json()["frames"][0])
                self.assertEqual(frame_img.status_code, 200)

            self.jobs.rerender_clip_async.return_value = updated
            rr = self.client.post(f"/api/clips/{cid}/rerender", json={"overrides": {"banner_y": 500}})
            self.assertEqual(rr.status_code, 200)
            self.jobs.rerender_clip_async.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
