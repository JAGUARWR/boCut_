from __future__ import annotations

import json
import shutil
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import numpy as np

from core import ai, processor, smart_cutter, transcriber
from core.transcriber import Word


class _FakeEmbedder:
    """Детерминированный лёгкий эмбеддер для тестов без ONNX-весов."""

    def encode(self, texts: list[str], prefix: str = "passage: ", **kwargs) -> np.ndarray:
        vecs = np.zeros((len(texts), 16), dtype=np.float32)
        for idx, t in enumerate(texts):
            low = t.lower()
            if any(k in low for k in ("почему", "секрет", "ошибк", "?", "!")):
                vecs[idx, 0] += 1.5
            if any(k in low for k in ("итог", "вывод", "оказалось", "потерял", "миллион")):
                vecs[idx, 1] += 1.4
            if any(k in low for k in ("реклам", "промокод", "погода")):
                vecs[idx, 2] += 1.5
            # Уникальный сдвиг по хэшу слов
            vecs[idx, 3 + (abs(hash(low)) % 12)] += 0.6
            norm = float(np.linalg.norm(vecs[idx]))
            if norm > 1e-9:
                vecs[idx] /= norm
        return vecs


class TestV124ContextAndHooks(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="bocut_v124_ch_"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_smart_cutter_story_bounds_and_extract_hook_text(self) -> None:
        words: list[Word] = []
        # 2 темы: сначала нейтральная, затем сильная история с вопросом и развязкой
        sentences = [
            (0.0, "Сегодня мы просто сидели в офисе и пили чай."),
            (8.0, "Погода за окном была обычная и ничего не происходило."),
            (18.0, "Но почему я потерял миллион рублей на одной ошибке?"),
            (26.0, "Ну короче я не проверил договор перед самой оплатой."),
            (34.0, "А потом оказалось, что подрядчик просто исчез с деньгами."),
            (42.0, "В итоге это стал самый дорогой урок в моей жизни!"),
        ]
        for base_t, sent in sentences:
            toks = sent.split()
            for wi, tok in enumerate(toks):
                t0 = base_t + wi * 0.75
                words.append(Word(text=tok, start=t0, end=t0 + 0.55))

        embedder = _FakeEmbedder()
        cands = smart_cutter.find_smart_clips(
            words,
            duration=55.0,
            count=2,
            min_len=15.0,
            max_len=45.0,
            smart_fill_mode="fill",
            min_score=10.0,
            embedder=embedder,
        )
        self.assertGreaterEqual(len(cands), 1)
        top = cands[0]
        # Граница не обрывается посередине предложения
        self.assertTrue(top.text.endswith((".", "!", "?")))
        # Извлечённый hook_text: 3-7 слов, без мусорных стартовых слов
        hook = smart_cutter.extract_hook_text(
            "Ну короче вот почему я потерял миллион на ошибке?",
            embedder=embedder,
        )
        self.assertTrue(hook)
        self.assertGreaterEqual(len(hook.split()), 3)
        self.assertLessEqual(len(hook.split()), 7)
        first_word = hook.split()[0].lower().strip(".,!?")
        self.assertNotIn(first_word, {"ну", "короче", "типа", "вот", "эээ"})
        self.assertTrue(top.hook_text)

    def test_llm_chunk_overlap_and_hook_text_preserved(self) -> None:
        # Создаём длинный список событий (> 25000 символов)
        events: list[tuple[float, float, str]] = []
        t = 0.0
        for i in range(420):
            txt = f"Событие номер {i}: важный поворот сюжета и неожиданный вывод для зрителя."
            events.append((t, t + 5.0, txt))
            t += 5.0

        chunks = ai.build_transcript_chunks(events, max_chars=25000, overlap_sec=75.0)
        self.assertGreaterEqual(len(chunks), 2)
        # Проверяем, что второй чанк перекрывается с концом первого на >= 70с
        prev_end = chunks[0][-1][1]
        next_start = chunks[1][0][0]
        self.assertGreaterEqual(prev_end - next_start, 70.0)

        fake_resp = json.dumps({
            "highlights": [
                {
                    "start": 10.0,
                    "end": 42.0,
                    "title": "Поворот сюжета",
                    "hook_text": "Почему всё пошло не так?",
                }
            ]
        })
        with unittest.mock.patch("core.ai._chat", return_value=fake_resp):
            segs = ai.find_highlights(events[:20], count=2, duration=200.0, cfg={"model": "test"})
        self.assertEqual(len(segs), 1)
        self.assertEqual(segs[0].hook_text, "Почему всё пошло не так?")

    def test_ass_hook_with_and_without_subtitles(self) -> None:
        hook_cfg = {
            "enabled": True,
            "text": "Почему этот момент все пересматривают по десять раз подряд?",
            "x_pct": 42.0,
            "y_pct": 25.0,
            "font_size": 60,
            "font_name": "Montserrat ExtraBold",
            "text_color": "#FFFFFF",
            "bg_style": "dark_box",
            "bg_color": "#000000",
            "bg_opacity": 0.75,
            "outline_width": 3,
            "duration_sec": 3.5,
            "max_width_pct": 80,
            "uppercase": True,
        }
        # Без обычных субтитров
        ass_only = self.tmp / "hook_only.ass"
        transcriber.write_ass_hook(12.0, ass_only, hook=hook_cfg)
        txt_only = ass_only.read_text(encoding="utf-8")
        self.assertIn("Style: Hook,", txt_only)
        self.assertIn("\\pos(454,480)", txt_only)
        self.assertIn("\\fad(150,250)", txt_only)
        self.assertIn("\\N", txt_only)
        self.assertIn("0:00:03.50", txt_only)

        # Со включёнными обычными субтитрами
        ass_sub = self.tmp / "hook_with_subs.ass"
        transcriber.write_ass_events(
            [(1.0, 3.0, "Обычная реплика")],
            0.0,
            12.0,
            ass_sub,
            hook=hook_cfg,
        )
        txt_sub = ass_sub.read_text(encoding="utf-8")
        self.assertIn("Style: Hook,", txt_sub)
        self.assertIn("Style: Shorts,", txt_sub)
        self.assertIn("Обычная реплика", txt_sub)

    def test_filter_graph_hook_full_retention_and_banner_single_vout(self) -> None:
        ass_only = self.tmp / "hook.ass"
        transcriber.write_ass_hook(
            10.0,
            ass_only,
            hook={"enabled": True, "text": "Смотри до конца!", "x_pct": 50, "y_pct": 18},
        )
        banner = processor.BannerSettings(path="b.mp4", key_mode="green", key_color="0x14C832")
        graph = processor.build_filter_complex(
            "full_retention",
            banner,
            subtitles=ass_only,
            retention_video="ret.mp4",
            retention_input_idx=1,
            banner_input_idx=2,
            banner_key_color="0x14C832",
            retention_height_pct=50,
            layout="full_retention",
        )
        self.assertIn("vstack=inputs=2", graph)
        self.assertIn("chromakey=0x14C832", graph)
        self.assertIn("ass=", graph)
        self.assertEqual(graph.count("[vout]"), 1)
