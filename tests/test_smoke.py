"""Смоук-тесты: импорты, логика нарезки, команды FFmpeg и реальный рендер.

Запуск из корня проекта:
    .venv\\Scripts\\python.exe tests\\test_smoke.py
"""
from __future__ import annotations

import shutil
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import splitter  # noqa: E402
from core import ai  # noqa: E402
from core import local_analyze  # noqa: E402
from core import transcriber  # noqa: E402
from core.processor import (  # noqa: E402
    BannerSettings,
    CancelledError,
    SplitSettings,
    build_command,
    build_filter_complex,
    render_clips,
    split_heights,
)
from utils import system_check  # noqa: E402


class TestImports(unittest.TestCase):
    def test_ui_imports(self):
        import ui.app  # noqa: F401
        import main  # noqa: F401
        import core.downloader  # noqa: F401


class TestSplitter(unittest.TestCase):
    def test_parse_timecodes(self):
        segments = splitter.parse_timecodes("00:01:10-00:01:55\n01:00-01:30; 10-20")
        self.assertEqual(segments[0], splitter.Segment(70.0, 115.0))
        self.assertEqual(segments[1], splitter.Segment(60.0, 90.0))
        self.assertEqual(segments[2], splitter.Segment(10.0, 20.0))

    def test_parse_invalid(self):
        for bad in ("abc", "00:01:55-00:01:10", "10-20-30", ""):
            with self.assertRaises(ValueError):
                splitter.parse_timecodes(bad)

    def test_equal_segments(self):
        segments = splitter.equal_segments(100.0, 45.0)
        self.assertEqual(len(segments), 3)
        self.assertAlmostEqual(segments[-1].end, 100.0)
        self.assertAlmostEqual(segments[1].end, 90.0)

    def test_short_tail_merged(self):
        segments = splitter.equal_segments(92.0, 45.0)
        self.assertEqual(len(segments), 2)
        self.assertAlmostEqual(segments[-1].end, 92.0)

    def test_format_ts(self):
        self.assertEqual(splitter.format_ts(3725), "01:02:05")


class TestProcessorCommands(unittest.TestCase):
    def test_center_crop_filter(self):
        graph = build_filter_complex("center", None)
        self.assertIn("force_original_aspect_ratio=increase", graph)
        self.assertIn("crop=1080:1920", graph)

    def test_blur_filter(self):
        graph = build_filter_complex("blur", None)
        self.assertIn("gblur", graph)
        self.assertIn("split=2", graph)

    def test_banner_chromakey(self):
        banner = BannerSettings(path="b.mp4", position="top", offset_y=60,
                                scale_pct=50, key_mode="green")
        graph = build_filter_complex("center", banner)
        self.assertIn("colorkey=0x00B140:0.220:0.080", graph)
        self.assertIn("format=rgba,colorkey=", graph)
        self.assertIn("scale=540:-2", graph)
        self.assertIn("y=max(220\\,min(60\\,460-h/2))", graph)
        self.assertIn("[1:v]format=rgba,", graph)
        self.assertIn(":format=rgb:alpha=straight", graph)

    def test_banner_defaults_top_320_60(self):
        banner = BannerSettings(path="b.png")
        self.assertEqual((banner.position, banner.offset_y, banner.scale_pct),
                         ("top", 320, 60))
        graph = build_filter_complex("blur", banner)
        self.assertIn("scale=648:-2", graph)
        self.assertIn("overlay=x=(W-w)/2:y=max(220\\,min(320\\,460-h/2)):format=rgb:alpha=straight", graph)
        self.assertNotIn("colorkey", graph)

    def test_banner_black_key(self):
        banner = BannerSettings(path="b.mp4", key_mode="black")
        graph = build_filter_complex("center", banner)
        self.assertIn("[1:v]format=rgba,", graph)
        self.assertIn("colorkey=0x000000:", graph)
        self.assertIn(":format=rgb:alpha=straight", graph)

    def test_banner_vp9_vp8_decoder_args(self):
        seg = splitter.Segment(0, 3)
        for codec, decoder in (("vp9", "libvpx-vp9"), ("vp8", "libvpx")):
            with mock.patch("core.processor._probe_banner_codec", return_value=codec):
                cmd = build_command("ffmpeg", "in.mp4", seg, "out.mp4", "center",
                                    "libx264", BannerSettings(path="b.webm"))
            i_dec = cmd.index(decoder)
            self.assertEqual(cmd[i_dec - 1], "-c:v")
            self.assertEqual(cmd[i_dec + 1], "-i")  # декодер стоит до -i баннера
            self.assertIn("-stream_loop", cmd)

    def test_banner_loop_inputs(self):
        seg = splitter.Segment(0, 10)
        cmd_mp4 = build_command("ffmpeg", "in.mp4", seg, "out.mp4", "center",
                                "libx264", BannerSettings(path="b.mp4"))
        self.assertIn("-stream_loop", cmd_mp4)
        cmd_gif = build_command("ffmpeg", "in.mp4", seg, "out.mp4", "center",
                                "libx264", BannerSettings(path="b.gif"))
        self.assertIn("-ignore_loop", cmd_gif)
        self.assertIn("-t", cmd_mp4)

    def test_cancel_before_start(self):
        event = threading.Event()
        event.set()
        with self.assertRaises(CancelledError):
            render_clips("ffmpeg", "in.mp4", [splitter.Segment(0, 1)],
                         Path("unused"), "center", "libx264", cancel_event=event)

    def test_subtitles_filter(self):
        graph = build_filter_complex("center", None, subtitles="C:/tmp/sub.ass")
        self.assertIn("ass=C\\\\:/tmp/sub.ass", graph)
        banner = BannerSettings(path="b.png")
        graph = build_filter_complex("blur", banner, subtitles="C:/tmp/sub.ass")
        self.assertIn("[ov]ass=", graph)
        self.assertTrue(graph.endswith("[vout]"))

    def test_subtitles_in_command(self):
        cmd = build_command("ffmpeg", "in.mp4", splitter.Segment(0, 5), "out.mp4",
                            "center", "libx264", subtitles="C:/tmp/sub.ass")
        self.assertTrue(any("ass=C\\\\:/tmp/sub.ass" in part for part in cmd))

    def test_fonts_dir_in_filter(self):
        graph = build_filter_complex("center", None, subtitles="C:/tmp/sub.ass",
                                     fonts_dir="C:/fonts")
        self.assertIn("fontsdir=C\\\\:/fonts", graph)

    def test_audio_filter_loudnorm(self):
        from core.processor import build_audio_filter
        plain = build_audio_filter(None, 10.0)
        self.assertIn("loudnorm=I=-14:TP=-1.5:LRA=11", plain)
        self.assertIn("afade=t=in:st=0:d=0.03", plain)
        measured = {"input_i": -20.0, "input_tp": -3.0, "input_lra": 5.0,
                    "input_thresh": -30.0, "target_offset": 0.5}
        linear = build_audio_filter(measured, 10.0)
        self.assertIn("linear=true", linear)
        self.assertIn("measured_I=-20.0", linear)
        cmd = build_command("ffmpeg", "in.mp4", splitter.Segment(0, 5), "out.mp4",
                            "center", "libx264", audio_filter=linear)
        self.assertIn("-af", cmd)
        self.assertIn("192k", cmd)


class TestTranscriber(unittest.TestCase):
    def test_group_words(self):
        words = [transcriber.Word(i * 0.4, i * 0.4 + 0.35, f"слово{i}") for i in range(10)]
        phrases = transcriber.group_words(words)
        self.assertTrue(all(len(p) <= 4 for p in phrases))
        self.assertEqual(sum(len(p) for p in phrases), 10)

    def test_group_words_gap(self):
        words = [transcriber.Word(0, 0.5, "раз"), transcriber.Word(2.0, 2.5, "два")]
        self.assertEqual(len(transcriber.group_words(words)), 2)

    def test_write_ass_shifts_timings(self):
        words = [transcriber.Word(10.0, 10.5, "привет"), transcriber.Word(10.6, 11.0, "мир")]
        with tempfile.TemporaryDirectory() as tmp:
            path = transcriber.write_ass(words, 10.0, 14.0, Path(tmp) / "sub.ass")
            content = path.read_text(encoding="utf-8")
        self.assertIn("PlayResX: 1080", content)
        self.assertIn("PlayResY: 1920", content)
        self.assertIn("Dialogue: 0,0:00:00.00,0:00:01.00,Shorts,,0,0,0,,привет мир", content)

    def test_write_ass_filters_outside_words(self):
        words = [transcriber.Word(0, 1, "рано"), transcriber.Word(20, 21, "поздно")]
        with tempfile.TemporaryDirectory() as tmp:
            path = transcriber.write_ass(words, 5.0, 10.0, Path(tmp) / "sub.ass")
            content = path.read_text(encoding="utf-8")
        self.assertNotIn("Dialogue:", content)

    def test_karaoke_cues_shift_and_hold(self):
        words = [transcriber.Word(10.0, 10.4, "раз"), transcriber.Word(10.5, 10.9, "два"),
                 transcriber.Word(11.0, 11.4, "три.")]
        cues = transcriber.build_karaoke_cues(words, 10.0, 14.0)
        self.assertEqual(len(cues), 1)
        self.assertAlmostEqual(cues[0]["start"], 0.0)
        self.assertAlmostEqual(cues[0]["words"][0]["start"], 0.0)
        # реплика висит после речи (hold), но не дольше клипа
        self.assertGreater(cues[0]["end"], 1.4)
        self.assertLessEqual(cues[0]["end"], 4.0)

    def test_write_ass_karaoke(self):
        words = [transcriber.Word(0.0, 0.4, "привет"), transcriber.Word(0.5, 0.9, "мир")]
        cues = transcriber.build_karaoke_cues(words, 0.0, 3.0)
        with tempfile.TemporaryDirectory() as tmp:
            path = transcriber.write_ass_karaoke(cues, Path(tmp) / "k.ass", accent="Голубой")
            content = path.read_text(encoding="utf-8")
        self.assertIn("{\\k", content)
        self.assertIn("Style: Karaoke,Montserrat ExtraBold", content)
        self.assertIn("&H00FFC83D", content)  # голубой 3DC8FF в BBGGRR
        self.assertIn("ПРИВЕТ", content)
        style_line = [l for l in content.splitlines() if l.startswith("Style:")][0]
        self.assertEqual(len(style_line.split(":")[1].split(",")), 23)

    def test_phrases_to_events_and_write(self):
        words = [transcriber.Word(10.0, 10.5, "привет"), transcriber.Word(10.6, 11.0, "мир")]
        events = transcriber.phrases_to_events(transcriber.group_words(words))
        self.assertEqual(events, [(10.0, 11.0, "привет мир")])
        with tempfile.TemporaryDirectory() as tmp:
            path = transcriber.write_ass_events(events, 10.0, 14.0, Path(tmp) / "sub.ass")
            content = path.read_text(encoding="utf-8")
        self.assertIn("Dialogue: 0,0:00:00.00,0:00:01.00,Shorts,,0,0,0,,привет мир", content)

    def test_safe_zone_margins(self):
        words = [transcriber.Word(0.0, 0.4, "привет"), transcriber.Word(0.5, 0.9, "мир")]
        with tempfile.TemporaryDirectory() as tmp:
            plain = transcriber.write_ass(words, 0.0, 3.0, Path(tmp) / "p.ass")
            karaoke = transcriber.write_ass_karaoke(
                transcriber.build_karaoke_cues(words, 0.0, 3.0), Path(tmp) / "k.ass")
            plain_text = plain.read_text(encoding="utf-8")
            kar_text = karaoke.read_text(encoding="utf-8")
        self.assertIn(",60,60,400,1", plain_text)
        self.assertIn(",70,70,400,1", kar_text)
        self.assertIn("\\pos(540,1520)", kar_text)
        self.assertNotIn("\\pos(540,1580)", kar_text)

    def test_margin_v_override(self):
        words = [transcriber.Word(0.0, 0.4, "привет"), transcriber.Word(0.5, 0.9, "мир")]
        with tempfile.TemporaryDirectory() as tmp:
            plain = transcriber.write_ass(words, 0.0, 3.0, Path(tmp) / "p.ass", margin_v=702)
            karaoke = transcriber.write_ass_karaoke(
                transcriber.build_karaoke_cues(words, 0.0, 3.0),
                Path(tmp) / "k.ass", margin_v=702)
            plain_text = plain.read_text(encoding="utf-8")
            kar_text = karaoke.read_text(encoding="utf-8")
        self.assertIn(",60,60,702,1", plain_text)
        self.assertIn(",70,70,702,1", kar_text)
        self.assertIn("\\pos(540,1218)", kar_text)


class TestAI(unittest.TestCase):
    def test_parse_highlights(self):
        data = {"highlights": [
            {"start": 50, "end": 90, "title": "b"},
            {"start": 10, "end": 40, "title": "a"},
            {"start": 100, "end": 102, "title": "слишком короткий"},
            {"start": "bad"},
        ]}
        segments = ai.parse_highlights(data, 120.0, 5)
        self.assertEqual(segments, [splitter.Segment(10, 40), splitter.Segment(50, 90)])

    def test_parse_highlights_clamp(self):
        data = {"highlights": [{"start": -5, "end": 500}]}
        segments = ai.parse_highlights(data, 100.0, 5)
        self.assertEqual(segments, [splitter.Segment(0.0, 100.0)])

    def test_parse_highlights_empty(self):
        with self.assertRaises(ValueError):
            ai.parse_highlights({"highlights": []}, 100.0, 5)

    def test_validate_phrases(self):
        self.assertTrue(ai.validate_phrases(["a", "b"], ["x", "y"]))
        self.assertFalse(ai.validate_phrases(["a"], ["x", "y"]))
        self.assertFalse(ai.validate_phrases(["a", ""], ["x", "y"]))
        self.assertFalse(ai.validate_phrases("not a list", ["x"]))

    def test_parse_json_fences(self):
        self.assertEqual(ai._parse_json('```json\n{"ok": true}\n```'), {"ok": True})
        self.assertEqual(ai._parse_json('  {"a": 1}  '), {"a": 1})

    def test_config_dashscope_priority(self):
        original = ai.CONFIG_PATH
        backup = {k: os.environ.pop(k, None) for k in
                  ("DASHSCOPE_API_KEY", "DASHSCOPE_BASE_URL", "DASHSCOPE_MODEL",
                   "BAILIAN_TOKEN_PLAN_API_KEY")}
        try:
            with tempfile.TemporaryDirectory() as tmp:
                ai.CONFIG_PATH = Path(tmp) / "cfg.json"
                os.environ["DASHSCOPE_API_KEY"] = "sk-dash-test"
                cfg = ai.load_config()
                self.assertEqual(cfg["api_key"], "sk-dash-test")
                self.assertEqual(cfg["base_url"], ai.DEFAULT_DASHSCOPE_URL)
                # явно заданный пользователем base_url не перетирается
                ai.save_config({**cfg, "base_url": "https://example.invalid/v1"})
                self.assertEqual(ai.load_config()["base_url"], "https://example.invalid/v1")
                # ключ Token Plan в DASHSCOPE_API_KEY остаётся на token-plan-хосте
                os.environ["DASHSCOPE_API_KEY"] = "sk-sp-abc"
                ai.save_config({"api_key": "x", "base_url": ai.DEFAULT_DASHSCOPE_URL,
                                "model": ai.DEFAULT_MODEL})
                self.assertEqual(ai.load_config()["base_url"], ai.DEFAULT_BASE_URL)
                # замаскированный ключ из окружения игнорируется
                os.environ["DASHSCOPE_API_KEY"] = "sk-sp-H.***"
                self.assertEqual(ai.load_config()["api_key"], "x")
                # без DASHSCOPE-ключа остаётся token-plan-хост из конфига
                del os.environ["DASHSCOPE_API_KEY"]
                ai.save_config({"api_key": "sk-sp-test", "base_url": ai.DEFAULT_BASE_URL,
                                "model": ai.DEFAULT_MODEL})
                self.assertEqual(ai.load_config()["base_url"], ai.DEFAULT_BASE_URL)
        finally:
            ai.CONFIG_PATH = original
            for k, v in backup.items():
                if v is not None:
                    os.environ[k] = v

    def test_correct_texts_mock(self):
        cfg = {"api_key": "k", "base_url": "x", "model": "m"}
        seen = {}

        def fake_chat(cfg, system, user):
            seen["user"] = user
            return '{"phrases": ["исправлено раз", "исправлено два"]}'

        with mock.patch.object(ai, "_chat", side_effect=fake_chat):
            out = ai.correct_texts(["ошибка раз", "ошибка два"], cfg, glossary="БрендX")
        self.assertEqual(out, ["исправлено раз", "исправлено два"])
        self.assertIn("БрендX", seen["user"])
        with mock.patch.object(ai, "_chat", return_value='{"phrases": ["только одна"]}'):
            fallback = ai.correct_texts(["а", "б"], cfg)
        self.assertEqual(fallback, ["а", "б"])

    def test_select_highlights_mock(self):
        cands = [local_analyze.Candidate(start=i * 30.0, end=i * 30.0 + 25.0,
                                         score=1.0 - i * 0.1, parts={},
                                         title=f"t{i}", text=f"текст {i}")
                 for i in range(4)]
        cfg = {"api_key": "k", "base_url": "x", "model": "m"}
        good = '{"selected": [{"index": 3, "title": "новый"}, {"index": 1}]}'
        with mock.patch.object(ai, "_chat", return_value=good):
            picked = ai.select_highlights(cands, 2, cfg)
        # результат сортируется по score, а не по порядку ответа модели
        self.assertEqual([c.start for c in picked], [0.0, 60.0])
        self.assertEqual(picked[1].title, "новый")
        with mock.patch.object(ai, "_chat", return_value="мусор"):
            fallback = ai.select_highlights(cands, 2, cfg)
        self.assertEqual([c.start for c in fallback], [0.0, 30.0])

    def test_config_roundtrip(self):
        original = ai.CONFIG_PATH
        env_backup = {k: os.environ.pop(k, None) for k in
                      ("BAILIAN_TOKEN_PLAN_API_KEY", "DASHSCOPE_API_KEY")}
        try:
            with tempfile.TemporaryDirectory() as tmp:
                ai.CONFIG_PATH = Path(tmp) / "cfg.json"
                cfg = ai.load_config()
                self.assertFalse(ai.has_key(cfg))
                cfg["api_key"] = "test-key"
                ai.save_config(cfg)
                self.assertTrue(ai.has_key(ai.load_config()))
        finally:
            ai.CONFIG_PATH = original
            for k, v in env_backup.items():
                if v is not None:
                    os.environ[k] = v


class TestLocalAnalyze(unittest.TestCase):
    @staticmethod
    def _mk_words(sentences, start=0.0):
        words = []
        t = start
        for sent in sentences:
            for tok in sent.split():
                words.append(transcriber.Word(round(t, 3), round(t + 0.3, 3), tok))
                t += 0.33
            t += 0.1
        return words, t

    def test_build_sentences(self):
        words, _ = self._mk_words(["Привет мир.", "Как дела?"])
        sents = local_analyze.build_sentences(words)
        self.assertEqual(len(sents), 2)
        self.assertEqual(sents[0]["text"], "Привет мир.")
        words, end = self._mk_words(["раз два три"])
        words.append(transcriber.Word(end + 2.0, end + 2.3, "четыре."))
        self.assertEqual(len(local_analyze.build_sentences(words)), 2)

    def test_score_hook_vs_filler(self):
        a, _ = self._mk_words(["Почему ты потерял 100000 рублей?"])
        b, _ = self._mk_words(["ну и вот короче типа ладно окей."])
        _, pa = local_analyze.score_window(local_analyze.build_sentences(a), [], -30.0)
        _, pb = local_analyze.score_window(local_analyze.build_sentences(b), [], -30.0)
        self.assertGreater(pa["hook"], pb["hook"])

    def test_find_local_count_and_overlap(self):
        sents = [
            "почему ты всегда теряешь деньги на старте?",
            "я расскажу про ошибку которую совершил каждый новичок.",
            "секрет успеха оказался проще чем казалось раньше.",
            "никто не говорил что будет легко и быстро.",
            "правда про миллион рублей которую скрывают банки.",
            "представь что твой доход вырос в три раза.",
            "знаешь почему клиент уходит к конкуренту молча?",
            "ошибка стоила мне двух лет жизни и здоровья.",
            "выяснилось что запрет только усилил интерес людей.",
            "внимание этот вывод изменит твой подход к делу.",
        ]
        words, end = self._mk_words(sents)
        curve = [-20.0] * (int(end / 0.25) + 1)
        cands = local_analyze.find_local(words, end, count=3, energy=(curve, -20.0))
        self.assertTrue(1 <= len(cands) <= 3)
        for i, c in enumerate(cands):
            for p in cands[i + 1:]:
                inter = min(c.end, p.end) - max(c.start, p.start)
                if inter > 0:
                    short = min(c.end - c.start, p.end - p.start)
                    self.assertLessEqual(inter / short, 0.18)

    def test_ads_excluded(self):
        normal = [
            "я расскажу про ошибку которую совершил каждый новичок.",
            "секрет успеха оказался проще чем казалось раньше.",
            "никто не говорил что будет легко и быстро.",
            "правда про миллион рублей которую скрывают банки.",
            "представь что твой доход вырос в три раза.",
            "знаешь почему клиент уходит к конкуренту молча?",
        ]
        ads = ["используй промокод SALE и получи скидку сегодня.",
               "ссылка в описании ждёт тебя переходи скорее."]
        words, end = self._mk_words(normal + ads + normal)
        curve = [-20.0] * (int(end / 0.25) + 1)
        blocks = local_analyze.detect_ads(local_analyze.build_sentences(words))
        self.assertTrue(blocks)
        cands = local_analyze.find_local(words, end, count=5, energy=(curve, -20.0))
        self.assertTrue(cands)
        for c in cands:
            span = c.end - c.start
            self.assertLess(local_analyze._ad_overlap(c.start, c.end, blocks), span * 0.35)

    def test_buckets_diversity(self):
        strong = ["почему ты всегда теряешь деньги на старте?",
                  "я расскажу про ошибку которую совершил каждый новичок.",
                  "секрет успеха оказался проще чем казалось раньше."]
        weak = ["потом мы сидели и смотрели в окно долго."] * 12
        strong2 = ["правда про миллион рублей которую скрывают банки.",
                   "представь что твой доход вырос в три раза.",
                   "знаешь почему клиент уходит к конкуренту молча?"]
        words, end = self._mk_words(strong + weak + strong2)
        curve = [-20.0] * (int(end / 0.25) + 1)
        cands = local_analyze.find_local(words, end, count=2, energy=(curve, -20.0))
        self.assertEqual(len(cands), 2)
        self.assertTrue(any(c.start < end / 2 for c in cands))
        self.assertTrue(any(c.start >= end / 2 for c in cands))

    def test_cancel(self):
        words, end = self._mk_words(["почему ты здесь?"])
        event = threading.Event()
        event.set()
        with self.assertRaises(CancelledError):
            local_analyze.find_local(words, end, cancel_event=event)


class TestTokenMerge(unittest.TestCase):
    def test_merge_hyphen_suffix(self):
        words = [transcriber.Word(0.0, 0.4, "26"), transcriber.Word(0.4, 0.8, "-го"),
                 transcriber.Word(0.9, 1.2, "года")]
        out = transcriber.merge_broken_tokens(words)
        self.assertEqual([w.text for w in out], ["26-го", "года"])
        self.assertAlmostEqual(out[0].start, 0.0)
        self.assertAlmostEqual(out[0].end, 0.8)
        self.assertAlmostEqual(out[1].start, 0.9)

    def test_merge_decimal_and_range(self):
        words = [transcriber.Word(0.0, 0.3, "4"), transcriber.Word(0.3, 0.6, ".7"),
                 transcriber.Word(0.7, 1.0, "и"), transcriber.Word(1.0, 1.3, "5"),
                 transcriber.Word(1.3, 1.6, "-6")]
        out = transcriber.merge_broken_tokens(words)
        self.assertEqual([w.text for w in out], ["4.7", "и", "5-6"])

    def test_merge_hyphen_word(self):
        words = [transcriber.Word(0.0, 0.3, "что"), transcriber.Word(0.3, 0.6, "-то"),
                 transcriber.Word(0.7, 1.0, "случилось")]
        out = transcriber.merge_broken_tokens(words)
        self.assertEqual([w.text for w in out], ["что-то", "случилось"])

    def test_merge_digit_after_trailing_punct(self):
        words = [transcriber.Word(0.0, 0.3, "5-"), transcriber.Word(0.3, 0.6, "6")]
        out = transcriber.merge_broken_tokens(words)
        self.assertEqual([w.text for w in out], ["5-6"])

    def test_merged_token_stays_in_one_phrase(self):
        words = [transcriber.Word(i * 0.33, i * 0.33 + 0.3, t)
                 for i, t in enumerate(["раз", "два", "три", "26", "-го"])]
        phrases = transcriber.group_words(words)
        texts = [" ".join(w.text for w in p) for p in phrases]
        self.assertTrue(any("26-го" in t for t in texts))
        self.assertFalse(any(t.split()[-1] == "26" for t in texts))

    def test_karaoke_cues_keep_merged_token(self):
        words = [transcriber.Word(i * 0.33, i * 0.33 + 0.3, t)
                 for i, t in enumerate(["раз", "два", "три", "26", "-го"])]
        cues = transcriber.build_karaoke_cues(words, 0.0, 3.0)
        tokens = [w["word"] for c in cues for w in c["words"]]
        self.assertIn("26-го", tokens)
        self.assertNotIn("-го", tokens)


class TestSentenceBounds(unittest.TestCase):
    SENTS = [{"start": 10.0, "end": 14.0, "text": "первая мысль."},
             {"start": 15.0, "end": 20.0, "text": "вторая мысль."},
             {"start": 21.0, "end": 26.0, "text": "третья мысль."}]

    def test_snap_mid_sentence_bounds(self):
        start, end = local_analyze.snap_to_sentences(12.0, 18.0, self.SENTS, 30.0)
        self.assertAlmostEqual(start, 10.0 - local_analyze.CLIP_LEAD)
        self.assertAlmostEqual(end, 20.0 + local_analyze.CLIP_TAIL)

    def test_snap_gap_bounds(self):
        start, end = local_analyze.snap_to_sentences(14.5, 20.5, self.SENTS, 30.0)
        self.assertAlmostEqual(start, 15.0 - local_analyze.CLIP_LEAD)
        self.assertAlmostEqual(end, 20.0 + local_analyze.CLIP_TAIL)

    def test_snap_contiguous_sentences_not_pulled(self):
        sents = [{"start": 0.0, "end": 5.0, "text": "а."},
                 {"start": 5.0, "end": 10.0, "text": "б."}]
        start, end = local_analyze.snap_to_sentences(5.0, 10.0, sents, 12.0)
        self.assertAlmostEqual(start, 5.0 - local_analyze.CLIP_LEAD)
        self.assertAlmostEqual(end, 10.0 + local_analyze.CLIP_TAIL)

    def test_snap_extends_end_to_sentence_end(self):
        sents = [{"start": 0.0, "end": 40.0, "text": "длинная законченная мысль."}]
        _, end = local_analyze.snap_to_sentences(2.0, 36.0, sents, 45.0)
        self.assertAlmostEqual(end, 40.0 + local_analyze.CLIP_TAIL)

    def test_snap_clamps_to_video(self):
        sents = [{"start": 0.0, "end": 5.0, "text": "а."},
                 {"start": 6.0, "end": 29.9, "text": "б."}]
        start, end = local_analyze.snap_to_sentences(0.0, 30.0, sents, 30.0)
        self.assertAlmostEqual(start, 0.0)
        self.assertAlmostEqual(end, 30.0)

    def test_find_local_bounds_on_sentence_edges(self):
        sents = ["почему ты всегда теряешь деньги на старте?",
                 "я расскажу про ошибку которую совершил каждый новичок.",
                 "секрет успеха оказался проще чем казалось раньше.",
                 "никто не говорил что будет легко и быстро.",
                 "правда про миллион рублей которую скрывают банки.",
                 "представь что твой доход вырос в три раза."]
        words, end = TestLocalAnalyze._mk_words(sents)
        curve = [-20.0] * (int(end / 0.25) + 1)
        cands = local_analyze.find_local(words, end, count=3, energy=(curve, -20.0))
        self.assertTrue(cands)
        built = local_analyze.build_sentences(words)
        edges_start = {round(s["start"], 3) for s in built}
        edges_end = {round(s["end"], 3) for s in built}
        for c in cands:
            self.assertIn(round(c.start, 3), edges_start)
            self.assertIn(round(c.end, 3), edges_end)

    def test_long_sentence_included_whole(self):
        long_sent = " ".join(["и"] * 60) + "."
        words, end = TestLocalAnalyze._mk_words([long_sent, long_sent])
        curve = [-20.0] * (int(end / 0.25) + 1)
        cands = local_analyze.find_local(words, end, count=1, min_dur=30.0,
                                         max_dur=35.0, energy=(curve, -20.0))
        self.assertEqual(len(cands), 1)
        self.assertGreater(cands[0].end - cands[0].start, 35.0)
        built = local_analyze.build_sentences(words)
        self.assertAlmostEqual(cands[0].start, built[0]["start"])
        self.assertAlmostEqual(cands[0].end, built[-1]["end"])

    def test_native_ad_markers_detected(self):
        ads = ["а ещё в новой игре вышел новый персонаж.",
               "там дают подарки за регистрацию переходи зацени."]
        words, _ = TestLocalAnalyze._mk_words(ads)
        blocks = local_analyze.detect_ads(local_analyze.build_sentences(words))
        self.assertTrue(blocks)


class TestReframe(unittest.TestCase):
    def test_piecewise_and_clamp(self):
        from core import reframe
        path = {"times": [0.0, 1.0, 2.0], "x": [10.0, 50.0, 50.0],
                "y": [0.0, 0.0, 20.0], "crop_w": 405, "crop_h": 720,
                "source": [1280, 720]}
        x_expr, y_expr = reframe.crop_expressions(path)
        self.assertIn("max(0\\,min(875.0\\,", x_expr)
        self.assertIn("max(0\\,t-0.000)", x_expr)
        self.assertIn("max(0\\,min(0.0\\,", y_expr)

    def test_smooth_deadband_and_speed(self):
        from core import reframe
        out = reframe._smooth([100.0, 100.4, 100.2, 100.0], alpha=0.5,
                              max_speed=1000.0, dt=0.5, deadband=1.0)
        # дребезг в deadband не двигает окно: все значения одинаковые
        self.assertEqual(len(set(out)), 1)
        self.assertLessEqual(abs(out[0] - 100.0), 1.0)
        ramp = reframe._smooth([0.0] * 4 + [500.0] * 4, alpha=1.0, max_speed=100.0, dt=0.5)
        steps = [b - a for a, b in zip(ramp, ramp[1:])]
        self.assertLessEqual(max(steps), 50.0 + 1e-6)  # лимит 100 px/с * 0.5 с на шаг

    def test_simplify_caps_points(self):
        from core import reframe
        times = [i * 0.1 for i in range(300)]
        xs = [100.0 + (i % 7) * 3.0 for i in range(300)]
        ys = [50.0] * 300
        t, x, y = reframe._simplify_path(times, xs, ys, max_points=60)
        self.assertLessEqual(len(t), 60)
        self.assertEqual(t[0], times[0])
        self.assertEqual(t[-1], times[-1])

    def test_resolve_crop_mode(self):
        from core.processor import resolve_crop_mode
        good = {"coverage": 0.8}
        self.assertEqual(resolve_crop_mode("auto", good), ("auto", good))
        self.assertEqual(resolve_crop_mode("auto", {"coverage": 0.1}), ("center", None))
        self.assertEqual(resolve_crop_mode("auto", None), ("blur", None))
        self.assertEqual(resolve_crop_mode("center", good), ("center", None))

    def test_auto_filter_uses_expressions(self):
        path = {"times": [0.0, 3.0], "x": [100.0, 100.0], "y": [0.0, 0.0],
                "crop_w": 405, "crop_h": 720, "source": [1280, 720], "coverage": 1.0}
        graph = build_filter_complex("auto", None, crop_path=path)
        self.assertIn("crop=405:720:x='", graph)
        self.assertIn("scale=1080:1920:flags=bicubic", graph)


class TestDownloader(unittest.TestCase):
    def _fake_module(self, calls, fail_first):
        import types

        class FakeYDL:
            def __init__(self, opts):
                calls.append(opts)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def extract_info(self, url, download=True):
                if fail_first and len(calls) == 1:
                    raise RuntimeError("ERROR: [youtube] x: Unable to download API page: "
                                       "[SSL: UNEXPECTED_EOF_WHILE_READING]")
                if not fail_first:
                    raise RuntimeError("ERROR: [youtube] x: Video unavailable")
                return {"requested_downloads": [{"filepath": "C:/tmp/x.mp4"}]}

            def prepare_filename(self, info):
                return "C:/tmp/x.mp4"

        return types.SimpleNamespace(YoutubeDL=FakeYDL)

    def test_network_fallback_clients(self):
        from core import downloader
        calls = []
        with mock.patch.dict(sys.modules, {"yt_dlp": self._fake_module(calls, True)}):
            with tempfile.TemporaryDirectory() as tmp:
                path = downloader.download_video("https://youtu.be/x", Path(tmp), Path(tmp))
        self.assertEqual(path, Path("C:/tmp/x.mp4"))
        self.assertEqual(len(calls), 2)
        self.assertIn("extractor_args", calls[1])

    def test_system_proxy_env_and_registry(self):
        import types
        from core import downloader

        class FakeKey:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        backup = {k: os.environ.pop(k, None) for k in
                  ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")}
        try:
            os.environ["HTTPS_PROXY"] = "http://127.0.0.1:7890"
            self.assertEqual(downloader._system_proxy(), "http://127.0.0.1:7890")
            del os.environ["HTTPS_PROXY"]
            fake = types.SimpleNamespace(
                HKEY_CURRENT_USER=1,
                OpenKey=lambda *a: FakeKey(),
                QueryValueEx=lambda k, n: {
                    "ProxyEnable": (1, 1),
                    "ProxyServer": ("http=127.0.0.1:7890;https=127.0.0.1:7890", 1),
                }[n],
            )
            with mock.patch.dict(sys.modules, {"winreg": fake}):
                with mock.patch.object(downloader.sys, "platform", "win32"):
                    self.assertEqual(downloader._system_proxy(), "http://127.0.0.1:7890")
        finally:
            for k, v in backup.items():
                if v is not None:
                    os.environ[k] = v

    def test_non_network_error_raises_immediately(self):
        from core import downloader
        calls = []
        with mock.patch.dict(sys.modules, {"yt_dlp": self._fake_module(calls, False)}):
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(RuntimeError):
                    downloader.download_video("https://youtu.be/x", Path(tmp), Path(tmp))
        self.assertEqual(len(calls), 1)


class TestSplitFilter(unittest.TestCase):
    CFG = SplitSettings(region=(0.7, 0.65, 0.3, 0.35), cam_top=True, cam_pct=35)

    def test_split_heights_even_and_sum(self):
        for pct in range(25, 51):
            h_cam, h_scr = split_heights(pct)
            self.assertEqual(h_cam + h_scr, 1920)
            self.assertEqual(h_cam % 2, 0)
            self.assertEqual(h_scr % 2, 0)
        self.assertEqual(split_heights(35), (672, 1248))

    def test_split_cam_top_filter(self):
        graph = build_filter_complex("split", None, split=self.CFG)
        self.assertIn("split=2[v_cam][v_scr]", graph)
        self.assertIn("crop=iw*0.3:ih*0.35:iw*0.7:ih*0.65", graph)
        self.assertIn("scale=1080:672:force_original_aspect_ratio=increase:flags=bicubic", graph)
        self.assertIn("scale=1080:1248:force_original_aspect_ratio=increase:flags=bicubic", graph)
        self.assertIn("[cam][scr]vstack=inputs=2:shortest=1[base]", graph)
        self.assertNotIn("drawbox", graph)

    def test_split_cam_bottom_filter(self):
        cfg = SplitSettings(region=(0.01, 0.66, 0.3, 0.33), cam_top=False, cam_pct=40)
        graph = build_filter_complex("split", None, split=cfg)
        h_cam, h_scr = split_heights(40)
        self.assertIn("[scr][cam]vstack=inputs=2:shortest=1[base]", graph)
        self.assertIn(f"scale=1080:{h_cam}:force_original_aspect_ratio=increase", graph)
        self.assertIn(f"scale=1080:{h_scr}:force_original_aspect_ratio=increase", graph)

    def test_split_separator_at_junction(self):
        top = build_filter_complex("split", None, split=SplitSettings(
            cam_top=True, cam_pct=35, separator=True, sep_color="yellow"))
        self.assertIn("drawbox=x=0:y=669:w=1080:h=6:color=yellow:t=fill", top)
        bottom = build_filter_complex("split", None, split=SplitSettings(
            cam_top=False, cam_pct=35, separator=True, sep_color="white"))
        self.assertIn("drawbox=x=0:y=1245:w=1080:h=6:color=white:t=fill", bottom)

    def test_split_banner_and_subs_layer_order(self):
        banner = BannerSettings(path="C:/tmp/b.png", position="top", offset_y=20)
        graph = build_filter_complex("split", banner, subtitles="C:/tmp/s.ass",
                                     split=self.CFG)
        i_stack = graph.index("vstack=inputs=2")
        i_banner = graph.index("[base][bn]overlay")
        i_ass = graph.index("ass=")
        self.assertLess(i_stack, i_banner)
        self.assertLess(i_banner, i_ass)
        self.assertTrue(graph.endswith("[vout]"))

    def test_split_in_build_command(self):
        cmd = build_command("ffmpeg", "in.mp4", splitter.Segment(0, 3), "out.mp4",
                            "split", "libx264", split=self.CFG)
        graph = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("[cam][scr]vstack=inputs=2:shortest=1[base]", graph)
        self.assertIn("-map", cmd)


class TestEconomyDownloader(unittest.TestCase):
    def _fake_module(self, calls, stall_first=False):
        import types

        from yt_dlp.utils import download_range_func as real_range_func

        from core import downloader

        class FakeYDL:
            def __init__(self, opts):
                self.opts = opts
                calls.append(opts)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def extract_info(self, url, download=True):
                if stall_first and len(calls) == 1:
                    raise downloader.StalledDownload("скорость ниже 45 КБ/с")
                out = Path(self.opts["outtmpl"].replace("%(ext)s", "m4a"))
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(b"0" * 20000)
                return {}

        return types.SimpleNamespace(
            YoutubeDL=FakeYDL,
            utils=types.SimpleNamespace(download_range_func=real_range_func))

    def _patched_ytdlp(self, fake):
        return mock.patch.dict(sys.modules, {"yt_dlp": fake, "yt_dlp.utils": fake.utils})

    def test_download_audio_bestaudio(self):
        from core import downloader
        calls = []
        with self._patched_ytdlp(self._fake_module(calls)):
            with tempfile.TemporaryDirectory() as tmp:
                path = downloader.download_audio("https://youtu.be/x", Path(tmp), Path(tmp))
        self.assertTrue(path.name.startswith("audio."))
        self.assertTrue(calls[0]["format"].startswith("ba"))
        self.assertTrue(calls[0]["progress_hooks"])

    def test_download_sections_ranges_and_keyframes(self):
        from core import downloader
        calls = []
        with self._patched_ytdlp(self._fake_module(calls)):
            with tempfile.TemporaryDirectory() as tmp:
                with mock.patch.object(downloader, "_probe_section_valid", return_value=True):
                    paths = downloader.download_sections(
                        "https://youtu.be/x", Path(tmp), Path(tmp), [(10.0, 20.0), (50.0, 60.0)])
        self.assertEqual(len(paths), 2)
        self.assertEqual(len(calls), 2)
        for opts, (start, end) in zip(calls, [(10.0, 20.0), (50.0, 60.0)]):
            self.assertTrue(opts["force_keyframes_at_cuts"])
            ranges = list(opts["download_ranges"]({}, None))
            self.assertEqual(ranges[0]["start_time"], start)
            self.assertEqual(ranges[0]["end_time"], end)

    def test_stall_watchdog_reconnects(self):
        from core import downloader
        calls = []
        with self._patched_ytdlp(self._fake_module(calls, stall_first=True)):
            with tempfile.TemporaryDirectory() as tmp:
                path = downloader.download_audio("https://youtu.be/x", Path(tmp), Path(tmp))
                self.assertTrue(path.exists())
        self.assertEqual(len(calls), 2)

    def test_stall_hook_raises_on_slow_speed(self):
        import time

        from core import downloader
        timings = {"slow_since": time.monotonic() - downloader.STALL_SECONDS - 1}
        hook = downloader._make_hook(None, None, timings)
        with self.assertRaises(downloader.StalledDownload):
            hook({"status": "downloading", "total_bytes": 10**6,
                  "downloaded_bytes": 100, "speed": 1024})
        timings = {"slow_since": None}
        hook = downloader._make_hook(None, None, timings)
        hook({"status": "downloading", "total_bytes": 10**6,
              "downloaded_bytes": 100, "speed": 5 * 1024 * 1024})
        self.assertIsNone(timings["slow_since"])


class TestWebcamDetect(unittest.TestCase):
    def _png(self, tmp: Path, width: int = 64, height: int = 64) -> Path:
        import cv2
        import numpy as np
        path = tmp / "frame.png"
        cv2.imwrite(str(path), np.zeros((height, width, 3), dtype=np.uint8))
        return path

    def _detect(self, payload, tmp: Path):
        import json

        with mock.patch.object(ai, "_vl_chat", return_value=json.dumps(payload)):
            return ai.detect_webcam_bbox(self._png(tmp), {"api_key": "sk-test", "base_url": ai.DEFAULT_BASE_URL})

    def test_framed_bbox_conversion(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = self._detect({"found": True, "bbox_1000": [700, 650, 990, 980],
                                "type": "framed"}, Path(tmp))
        self.assertTrue(res["found"])
        self.assertEqual(res["region"], (0.7, 0.65, 0.29, 0.33))
        self.assertEqual(res["type"], "framed")

    def test_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = self._detect({"found": False}, Path(tmp))
        self.assertFalse(res["found"])
        self.assertIn("не найдена", res["message"])

    def test_invalid_and_out_of_range_boxes(self):
        cases = [
            {"found": True, "bbox_1000": [500, 500, 400, 900]},   # x1 >= x2
            {"found": True, "bbox_1000": [0, 0, 1000, 1000]},     # 100% кадра
            {"found": True, "bbox_1000": [0, 0, 100, 100]},       # 1% кадра
            {"found": True, "bbox_1000": [10, 10, 100]},          # не 4 числа
            {"found": True, "bbox_1000": [-5, 0, 500, 500]},      # за пределами 0..1000
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for payload in cases:
                res = self._detect(payload, Path(tmp))
                self.assertFalse(res["found"], payload)

    def test_chromakey_expansion_and_clamp(self):
        with tempfile.TemporaryDirectory() as tmp:
            inner = self._detect({"found": True, "bbox_1000": [600, 600, 900, 900],
                                  "type": "chromakey"}, Path(tmp))
            corner = self._detect({"found": True, "bbox_1000": [0, 0, 300, 300],
                                   "type": "chromakey"}, Path(tmp))
        self.assertEqual(inner["region"], (0.575, 0.575, 0.35, 0.35))
        self.assertEqual(corner["region"], (0.0, 0.0, 0.325, 0.325))

    def test_api_error_is_soft(self):
        with tempfile.TemporaryDirectory() as tmp:
            png = self._png(Path(tmp))
            with mock.patch.object(ai, "_vl_chat", side_effect=RuntimeError("401 Incorrect API key")):
                res = ai.detect_webcam_bbox(png, {"api_key": "sk-test", "base_url": ai.DEFAULT_BASE_URL})
        self.assertFalse(res["found"])
        self.assertIn("ИИ не ответил", res["message"])

    def test_image_downscaled_to_1280(self):
        import base64

        import cv2
        import numpy as np
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wide.png"
            cv2.imwrite(str(path), np.zeros((1000, 2000, 3), dtype=np.uint8))
            uri = ai._image_data_uri(path)
        self.assertTrue(uri.startswith("data:image/jpeg;base64,"))
        raw = base64.b64decode(uri.split(",", 1)[1])
        img = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(img.shape[1], 1280)
        self.assertEqual(img.shape[0], 640)

    def test_vl_model_config_priority(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.local.json"
            cfg_path.write_text("{}", encoding="utf-8")
            with mock.patch.object(ai, "CONFIG_PATH", cfg_path):
                with mock.patch.dict(os.environ, {"DASHSCOPE_VL_MODEL": "qwen3-vl-plus"}):
                    self.assertEqual(ai.load_config()["vl_model"], "qwen3-vl-plus")
                cfg_path.write_text('{"vl_model": "qwen3-vl-plus"}', encoding="utf-8")
                with mock.patch.dict(os.environ, {"DASHSCOPE_VL_MODEL": "qwen3-vl-flash"}):
                    self.assertEqual(ai.load_config()["vl_model"], "qwen3-vl-plus")


@unittest.skipUnless(system_check._find_binary("ffmpeg"), "FFmpeg не найден")
class TestEndToEnd(unittest.TestCase):
    """Реальный рендер сгенерированного тестового видео (без заглушек)."""

    @classmethod
    def setUpClass(cls):
        cls.info = system_check.check_system()
        cls.tmp = Path(tempfile.mkdtemp(prefix="bocut_test_"))
        cls.src = cls.tmp / "src.mp4"
        cls.png = cls.tmp / "banner.png"
        cls.gif = cls.tmp / "banner.gif"
        cls._run([cls.info.ffmpeg, "-y",
                  "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=30:d=8",
                  "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:d=8",
                  "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                  "-c:a", "aac", "-shortest", str(cls.src)])
        cls._run([cls.info.ffmpeg, "-y", "-f", "lavfi",
                  "-i", "color=red:s=300x120:d=0.1", "-frames:v", "1", str(cls.png)])
        cls._run([cls.info.ffmpeg, "-y", "-f", "lavfi",
                  "-i", "testsrc=s=160x90:r=10:d=1", str(cls.gif)])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def _run(cls, cmd):
        result = system_check.run_hidden(cmd, capture_output=True, text=True, timeout=120)
        if result.returncode != 0:
            raise RuntimeError(f"команда не удалась: {result.stderr[-800:]}")

    def _probe_video(self, path: Path) -> tuple[int, int, float]:
        result = system_check.run_hidden(
            [self.info.ffprobe, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=60)
        width, height = (int(v) for v in result.stdout.strip().split(","))
        duration = splitter.probe_duration(self.info.ffprobe, path)
        return width, height, duration

    def test_center_crop_png_nvenc(self):
        out_dir = self.tmp / "out_center"
        banner = BannerSettings(path=str(self.png), position="bottom",
                                offset_y=40, scale_pct=80)
        results = render_clips(self.info.ffmpeg, self.src, [splitter.Segment(0, 4)],
                               out_dir, "center", self.info.encoder, banner=banner)
        width, height, duration = self._probe_video(results[0])
        self.assertEqual((width, height), (1080, 1920))
        self.assertAlmostEqual(duration, 4.0, delta=0.35)

    def test_blur_gif_chromakey_x264(self):
        out_dir = self.tmp / "out_blur"
        banner = BannerSettings(path=str(self.gif), position="top",
                                offset_y=60, scale_pct=50, key_mode="green")
        results = render_clips(self.info.ffmpeg, self.src, [splitter.Segment(1, 4)],
                               out_dir, "blur", "libx264", banner=banner)
        width, height, duration = self._probe_video(results[0])
        self.assertEqual((width, height), (1080, 1920))
        self.assertAlmostEqual(duration, 3.0, delta=0.35)

    def test_subtitles_burn_in(self):
        out_dir = self.tmp / "out_subs"
        words = [transcriber.Word(0.2, 0.8, "тестовая"), transcriber.Word(0.9, 1.5, "фраза")]
        ass = transcriber.write_ass(words, 0.0, 3.0, self.tmp / "sub.ass")
        segment = splitter.Segment(0, 3)
        with_subs = render_clips(self.info.ffmpeg, self.src, [segment],
                                 out_dir / "with", "center", "libx264",
                                 subtitle_paths=[ass])[0]
        without = render_clips(self.info.ffmpeg, self.src, [segment],
                               out_dir / "without", "center", "libx264")[0]
        width, height, duration = self._probe_video(with_subs)
        self.assertEqual((width, height), (1080, 1920))
        self.assertAlmostEqual(duration, 3.0, delta=0.35)

        # Пиксельная проверка: кадр с субтитрами должен отличаться от кадра без
        # них в нижней трети (где рисуется текст), иначе ASS молча не рендерится.
        frame_with = self._gray_frame(with_subs)
        frame_without = self._gray_frame(without)
        self.assertEqual(len(frame_with), 1080 * 1920)
        self.assertEqual(len(frame_with), len(frame_without))
        bottom = slice(1080 * 1200, 1080 * 1920)
        diff = sum(1 for a, b in zip(frame_with[bottom], frame_without[bottom]) if a != b)
        self.assertGreater(diff, 500, "субтитры не отрисовались в кадре")

    def _gray_frame(self, path):
        result = system_check.run_hidden(
            [self.info.ffmpeg, "-v", "error", "-ss", "1.0", "-i", str(path),
             "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
            capture_output=True, timeout=60)
        return result.stdout

    def test_parallel_render_and_callbacks(self):
        out_dir = self.tmp / "out_parallel"
        done = []
        results = render_clips(self.info.ffmpeg, self.src,
                               [splitter.Segment(0, 3), splitter.Segment(4, 7)],
                               out_dir, "center", self.info.encoder,
                               on_clip_done=lambda i, p: done.append((i, p)))
        self.assertEqual(len(results), 2)
        self.assertEqual(sorted(i for i, _ in done), [0, 1])
        self.assertEqual(results[0].name, "clip_001.mp4")
        self.assertEqual(results[1].name, "clip_002.mp4")
        for path in results:
            width, height, _ = self._probe_video(path)
            self.assertEqual((width, height), (1080, 1920))

    def test_clip_error_isolation(self):
        out_dir = self.tmp / "out_isolation"
        results = render_clips(self.info.ffmpeg, self.src,
                               [splitter.Segment(0, 3), splitter.Segment(100, 104)],
                               out_dir, "center", "libx264")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].name, "clip_001.mp4")

    def test_auto_crop_synthetic_path(self):
        out_dir = self.tmp / "out_auto"
        path = {"times": [0.0, 3.0], "x": [100.0, 300.0], "y": [0.0, 0.0],
                "crop_w": 405, "crop_h": 720, "source": [1280, 720], "coverage": 1.0}
        results = render_clips(self.info.ffmpeg, self.src, [splitter.Segment(0, 3)],
                               out_dir, "auto", "libx264", crop_paths=[path])
        width, height, duration = self._probe_video(results[0])
        self.assertEqual((width, height), (1080, 1920))
        self.assertAlmostEqual(duration, 3.0, delta=0.35)

    def test_auto_crop_no_faces_fallback(self):
        from core import reframe
        from core.processor import resolve_crop_mode
        path = reframe.build_crop_path(self.src, 0.0, 4.0)
        self.assertIsNotNone(path)
        self.assertEqual(path["coverage"], 0.0)  # testsrc2 без лиц
        self.assertEqual(resolve_crop_mode("auto", path), ("center", None))
        out_dir = self.tmp / "out_auto_fb"
        results = render_clips(self.info.ffmpeg, self.src, [splitter.Segment(0, 3)],
                               out_dir, "auto", "libx264")
        width, height, _ = self._probe_video(results[0])
        self.assertEqual((width, height), (1080, 1920))

    def test_karaoke_burn_in(self):
        out_dir = self.tmp / "out_karaoke"
        words = [transcriber.Word(0.2, 0.8, "караоке"), transcriber.Word(0.9, 1.5, "тест")]
        cues = transcriber.build_karaoke_cues(words, 0.0, 3.0)
        ass = transcriber.write_ass_karaoke(cues, self.tmp / "k.ass")
        segment = splitter.Segment(0, 3)
        fonts = Path(__file__).resolve().parent.parent / "assets" / "fonts"
        with_subs = render_clips(self.info.ffmpeg, self.src, [segment],
                                 out_dir / "with", "center", "libx264",
                                 subtitle_paths=[ass], fonts_dir=fonts)[0]
        without = render_clips(self.info.ffmpeg, self.src, [segment],
                               out_dir / "without", "center", "libx264")[0]
        frame_with = self._gray_frame(with_subs)
        frame_without = self._gray_frame(without)
        self.assertEqual(len(frame_with), len(frame_without))
        bottom = slice(1080 * 1200, 1080 * 1920)
        diff = sum(1 for a, b in zip(frame_with[bottom], frame_without[bottom]) if a != b)
        self.assertGreater(diff, 500, "караоке-субтитры не отрисовались в кадре")

    def test_split_cam_top_with_banner(self):
        out_dir = self.tmp / "out_split_top"
        banner = BannerSettings(path=str(self.png), position="top",
                                offset_y=20, scale_pct=80)
        cfg = SplitSettings(region=(0.7, 0.65, 0.3, 0.35), cam_top=True, cam_pct=35)
        with_banner = render_clips(self.info.ffmpeg, self.src, [splitter.Segment(0, 3)],
                                   out_dir / "with", "split", "libx264",
                                   banner=banner, split=cfg)[0]
        without = render_clips(self.info.ffmpeg, self.src, [splitter.Segment(0, 3)],
                               out_dir / "without", "split", "libx264", split=cfg)[0]
        width, height, duration = self._probe_video(with_banner)
        self.assertEqual((width, height), (1080, 1920))
        self.assertAlmostEqual(duration, 3.0, delta=0.35)
        frame_with = self._gray_frame(with_banner)
        frame_without = self._gray_frame(without)
        top = slice(0, 1080 * 400)
        diff = sum(1 for a, b in zip(frame_with[top], frame_without[top]) if a != b)
        self.assertGreater(diff, 500, "баннер не отрисовался поверх сплита")

    def test_split_cam_bottom_separator_line(self):
        out_dir = self.tmp / "out_split_bottom"
        cfg = SplitSettings(region=(0.01, 0.66, 0.3, 0.33), cam_top=False,
                            cam_pct=35, separator=True, sep_color="white")
        result = render_clips(self.info.ffmpeg, self.src, [splitter.Segment(0, 3)],
                              out_dir, "split", "libx264", split=cfg)[0]
        width, height, _ = self._probe_video(result)
        self.assertEqual((width, height), (1080, 1920))
        frame = self._gray_frame(result)
        line = frame[1247 * 1080 + 100:1247 * 1080 + 900]
        self.assertTrue(all(v > 240 for v in line), "линия-разделитель не на стыке зон")

    def test_split_per_clip_sources(self):
        out_dir = self.tmp / "out_split_sources"
        cfg = SplitSettings(cam_top=True, cam_pct=35)
        results = render_clips(self.info.ffmpeg, self.src, [splitter.Segment(0, 2)],
                               out_dir, "split", "libx264", split=cfg,
                               clip_sources=[self.src])
        width, height, duration = self._probe_video(results[0])
        self.assertEqual((width, height), (1080, 1920))
        self.assertAlmostEqual(duration, 2.0, delta=0.35)

    def test_grab_frame_local(self):
        from core import downloader
        png = downloader.grab_frame(self.src, 4.0, self.tmp / "frame.png",
                                    Path(self.info.ffmpeg).parent)
        self.assertTrue(png.exists())
        self.assertGreater(png.stat().st_size, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
