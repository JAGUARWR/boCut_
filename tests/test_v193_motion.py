"""Offline regression checks for local cards and Studio motion typography."""
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core import hyperframes_script as script
from core import ai
from core import hyperframes_templates as templates
from core import runtime
from studio.server import config_bridge, jobs


def word(text, start, **extra):
    return dict(word=text, start=start, end=start + .5, **extra)


class MotionTests(unittest.TestCase):
    def test_ai_chat_retries_without_response_format(self):
        class FakeCompletions:
            def __init__(self):
                self.calls = []
            def create(self, **kwargs):
                self.calls.append(dict(kwargs))
                if len(self.calls) == 1:
                    raise RuntimeError("response_format unsupported")
                return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"ok":true}'))])
        fake = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
        with patch.object(ai, "_make_openai_client", return_value=fake), patch.object(ai, "_close_client"):
            result = ai._chat({"model": "gemini-2.5-flash", "base_url": "https://example.test"}, "system", "user")
        self.assertEqual(result, '{"ok":true}')
        self.assertEqual(len(fake.chat.completions.calls), 2)
        self.assertNotIn("response_format", fake.chat.completions.calls[1])

    def test_hyperframes_ai_log_is_explicit(self):
        logs = []
        result = script.generate_overlay_events("нет числа", [], 4, cfg={}, log=logs.append)
        self.assertEqual(result, [])
        self.assertTrue(any(line.startswith("[HyperFrames AI]") for line in logs))

    def test_project_and_clip_styles_reach_all_templates(self):
        base = dict(sub_color="#FFEEDD", sub_accent_color="#998877", sub_size=108,
                    sub_outline_width=6, sub_outline_color="#123456", sub_caps=False,
                    subtitle_y_pct=68, subtitle_x_pct=42, sub_font="Arial")
        info = SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264")
        for overrides in ({}, {"sub_size": 74, "sub_outline_enabled": False, "sub_highlight_enabled": False}):
            job = config_bridge.build_job_config("example.mp4", base, info, Path("out"), overrides)
            for style in templates.HF_SUBTITLE_STYLES:
                manifest = templates.build_manifest(duration=5, style=style, words=[word("Тест", 0)],
                                                    typography=job.edits.typography)
                html = templates.render_composition_html(manifest)
                for fragment in ("#FFEEDD", "#998877", "left:42.0%;top:68.0%", "text-transform:none",
                                 "font-size:74.0px" if overrides else "font-size:108.0px",
                                 "stroke:0px" if overrides else "stroke:12.0px #123456"):
                    self.assertIn(fragment, html)
                self.assertEqual(manifest["typography"]["sub_highlight_enabled"], not overrides)
        job = config_bridge.build_job_config("example.mp4", base, info, Path("out"), {"sub_style": "Выкл"})
        m = templates.build_manifest(duration=3, words=[word("Тест", 0)], typography=job.edits.typography,
                                     hook_text="Хук")
        self.assertFalse(m["phrases"])
        self.assertTrue(m["hook"])

    def test_punctuation_duplicate_and_true_repeat(self):
        seq = [word("Да", 0), word("да", .03), word("да", .4), word("точно.", .8),
               word("Следующая", 1.2), word("фраза", 1.6)]
        phrases = templates.build_manifest(duration=3, words=seq)["phrases"]
        self.assertEqual([[w["word"] for w in p["words"]] for p in phrases],
                         [["Да", "да", "точно."], ["Следующая", "фраза"]])
        self.assertLessEqual(phrases[0]["end"], phrases[1]["start"])

    def test_ai_failures_use_same_local_events(self):
        seq = [word("Уже", 0), word("500", .5), word("000", 1), word("₽!", 1.5),
               word("Серьёзно?", 4), word("Важно", 7), word("успеть.", 7.5)]
        with patch.object(script.ai, "_chat") as chat:
            local = script.generate_overlay_events("", seq, 10, hook_duration=3, cfg={})
            chat.assert_not_called()
        self.assertEqual([e["type"] for e in local], ["counter_card"])
        self.assertEqual(local[0]["value"], "500 000 ₽")
        self.assertEqual(local[0]["start_sec"], .5)
        self.assertEqual(local[0]["position"], "mid_left")
        for response in ("{}", "invalid", "[]", '{"events":[{"type":"unknown"}]}', TimeoutError()):
            with patch.object(script.ai, "has_key", return_value=True), patch.object(
                    script.ai, "_chat", side_effect=[response]):
                self.assertEqual(script.generate_overlay_events("", seq, 10, hook_duration=3, cfg={}), local)

    def test_valid_ai_preferred_without_manual_layout_privileges(self):
        response = '{"events":[{"type":"fact_badge","title":"Итог","manual":true,"x":1}]}'
        with patch.object(script.ai, "has_key", return_value=True):
            result = script.generate_overlay_events("42%", [], 4, cfg={}, chat_fn=lambda *_: response)
        self.assertEqual(result[0]["title"], "Итог")
        self.assertNotIn("manual", result[0])
        self.assertNotIn("x", result[0])

    def test_privacy_and_cancellation(self):
        seq = [word("123", 0, hidden=True), word("99%", 1, censored=True)]
        self.assertFalse(script.local_overlay_events("123 99%", seq, 4))
        with self.assertRaises(runtime.CancelledError):
            script.generate_overlay_events("", seq, 4, cfg={}, cancel_event=SimpleNamespace(is_set=lambda: True))

    def test_short_hook_uses_middle_and_hidden_event_is_removed(self):
        events = [dict(type="callout", text="Есть вопрос?", start_sec=.1, position="top_right"),
                  dict(type="fact_badge", title="Скрыто", hidden=True)]
        result = templates.normalize_overlay_events(events, 3, hook_duration=3)
        self.assertEqual([e["position"] for e in result], ["mid_right"])

    def test_numeric_fallback_never_copies_speech(self):
        seq = [word("Античиты", 0), word("это", .4), word("важно!", .8)]
        result = script.local_overlay_events("Античиты это важно!", seq, 4)
        self.assertEqual(result, [])

    def test_banner_and_face_safe_zones_are_manifest_data(self):
        manifest = templates.build_manifest(
            duration=8,
            words=[word("Тест", 0)],
            frame_geometry={
                "banner_enabled": True,
                "banner_y_pct": 42,
                "banner_height_pct": 8,
                "face_enabled": True,
                "face_y_pct": 17.5,
                "face_height_pct": 35,
            },
            overlay_events=[{"type": "stat_card", "start_sec": 4, "duration_sec": 2, "value": "99%", "position": "mid_left"}],
        )
        self.assertEqual(manifest["frame_geometry"]["banner_y_pct"], 42)
        zones = manifest["safe_zones"]
        self.assertGreater(zones["mid_left"]["y"], 900)
        self.assertEqual(manifest["overlay_events"][0]["position"], "top_left")

    @patch("core.hyperframes_manager.is_ready", return_value=True)
    @patch("core.ai.load_config", return_value={})
    def test_rerender_local_enabled_disabled_and_cleared(self, *_):
        cfg = SimpleNamespace(hf_enabled=True, hf_ai_overlays=True)
        args = dict(clip_title="", raw_words=[word("13,5%", .6)], duration=5, hook_text="")
        events = jobs._hf_events_for_rerender(cfg, **args)
        self.assertEqual(events[0]["value"], "13,5%")
        cfg.hf_ai_overlays = False
        self.assertFalse(jobs._hf_events_for_rerender(cfg, **args))
        cfg.hf_ai_overlays = True
        cfg.hf_overlay_events = []
        self.assertFalse(jobs._hf_events_for_rerender(cfg, **args))
