"""Регрессионные тесты для v1.2.0: smart_cutter (E5), Whisper large-v3-turbo и /api/models."""
from __future__ import annotations

import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path
from unittest import mock

import numpy as np
from fastapi.testclient import TestClient

from core import pipeline, smart_cutter, transcriber
from studio.server.app import create_app
from studio.server.db import StudioDB


@dataclass
class _W:
    text: str
    start: float
    end: float
    hidden: bool = False
    censored: bool = False


class _FakeEmbedder:
    """Детерминированный мок E5Embedder: строит векторы по ключевым словам темы."""

    def encode(self, texts: list[str], *, prefix: str = "passage: ", batch_size: int = 32, cancel_event=None, on_batch=None) -> np.ndarray:
        vecs: list[np.ndarray] = []
        for t in texts:
            low = t.lower()
            v = np.zeros(8, dtype=np.float32)
            # dim 0: hook
            if any(k in low for k in ("интриг", "секрет", "шок", "почему", "?", "вдруг")):
                v[0] += 2.0
            # dim 1: positive story/reaction
            if any(k in low for k in ("истори", "смеш", "прикол", "конфликт", "побед", "драм", "упал", "смеял")):
                v[1] += 2.0
            # dim 2: water/technical
            if any(k in low for k in ("привет", "чат", "микрофон", "донат", "проверка", "подписк")):
                v[2] += 2.5
            # dim 3: topic A (gaming/boss)
            if any(k in low for k in ("босс", "игр", "уровн")):
                v[3] += 2.0
            # dim 4: topic B (travel/taxi)
            if any(k in low for k in ("такси", "город", "поезд")):
                v[4] += 2.0
            if np.linalg.norm(v) < 1e-6:
                v[5] = 1.0
            v /= np.linalg.norm(v)
            vecs.append(v)
        return np.vstack(vecs) if vecs else np.zeros((0, 8), dtype=np.float32)

    def close(self) -> None:
        return None


def _words_from_sentences(items: list[tuple[str, float, float]]) -> list[_W]:
    out: list[_W] = []
    for text, s, e in items:
        toks = text.split()
        dt = (e - s) / max(1, len(toks))
        for i, tok in enumerate(toks):
            out.append(_W(tok, round(s + i * dt, 3), round(s + (i + 1) * dt, 3)))
    return out


class TestV120SmartCutter(unittest.TestCase):
    def test_utterances_and_clean_topic_boundaries(self) -> None:
        words = _words_from_sentences([
            ("Привет чат, проверка микрофона.", 0.0, 12.0),
            ("Спасибо за донат, сейчас начнём.", 12.2, 24.0),
            ("Вы не поверите, что произошло вчера в такси?", 26.0, 38.0),
            ("Водитель рассказал смешную историю про город и поезд!", 38.2, 52.0),
        ])
        utts = smart_cutter.build_utterances(words)
        self.assertEqual(len(utts), 4)
        self.assertTrue(all(u.ends_sentence for u in utts))

        emb = _FakeEmbedder()
        clips = smart_cutter.find_smart_clips(
            words,
            duration=55.0,
            count=1,
            min_len=18.0,
            max_len=35.0,
            embedder=emb,
        )
        self.assertEqual(len(clips), 1)
        # Должен выбрать историю про такси с сильным хуком, а не "привет чат, проверка микрофона"
        self.assertGreaterEqual(clips[0].start, 25.0)

    def test_semantic_deduplication_rejects_near_duplicate_topic(self) -> None:
        words = _words_from_sentences([
            ("Шок! Почему этот босс в игре такой сложный?", 0.0, 12.0),
            ("Я три часа проходил уровень и смеялся до слёз!", 12.2, 24.0),
            ("Шок! Почему этот босс в игре опять победил?", 26.0, 38.0),
            ("Я снова проходил уровень игры и смеялся!", 38.2, 50.0),
            ("А вдруг секрет про такси в городе удивит вас?", 52.0, 64.0),
            ("Это самая смешная история про поезд и такси!", 64.2, 76.0),
        ])
        emb = _FakeEmbedder()
        clips = smart_cutter.find_smart_clips(
            words,
            duration=80.0,
            count=2,
            min_len=18.0,
            max_len=30.0,
            embedder=emb,
        )
        self.assertEqual(len(clips), 2)
        # Второй клип должен быть про такси (52-76), а не дубликат про босса (26-50)
        self.assertGreaterEqual(clips[1].start, 50.0)

    def test_whisper_auto_model_selection_by_vram(self) -> None:
        self.assertEqual(
            transcriber.resolve_whisper_model("auto", cuda_available=True, vram_mb=8192),
            "large-v3-turbo",
        )
        self.assertEqual(
            transcriber.resolve_whisper_model("auto", cuda_available=True, vram_mb=4096),
            "small",
        )
        self.assertEqual(
            transcriber.resolve_whisper_model("auto", cuda_available=False, vram_mb=0),
            "small",
        )
        self.assertEqual(
            transcriber.resolve_whisper_model("medium", cuda_available=False, vram_mb=0),
            "medium",
        )

    def test_pipeline_falls_back_to_fast_when_e5_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            vid = tmp_path / "video.mp4"
            vid.write_bytes(b"fake")
            out_dir = tmp_path / "out"
            out_dir.mkdir()
            words = _words_from_sentences([
                ("Первая фраза для теста.", 0.0, 10.0),
                ("Вторая фраза для теста.", 10.5, 22.0),
            ])
            cfg = pipeline.JobConfig(
                src=str(vid),
                mode="local",
                search_engine="smart",
                clip_len=20.0,
                out_dir=out_dir,
                ffmpeg="ffmpeg",
                ffprobe="ffprobe",
            )
            fake_cand = mock.MagicMock(
                segment=mock.MagicMock(start=0.0, end=20.0, duration=20.0),
                title="Fast clip",
                score=50.0,
            )
            logs: list[str] = []
            with (
                mock.patch("core.pipeline.splitter.probe_duration", return_value=30.0),
                mock.patch("core.pipeline.transcribe_words", return_value=words),
                mock.patch("core.smart_cutter.find_smart_clips", side_effect=RuntimeError("offline E5")),
                mock.patch("core.pipeline.local_analyze.find_local", return_value=[fake_cand]) as fast_mock,
                mock.patch("core.pipeline.render_clips", return_value=[]),
            ):
                pipeline.run_job(cfg, log=logs.append)
            fast_mock.assert_called_once()
            self.assertTrue(any("переключаюсь на быстрый поиск" in m for m in logs))

    def test_models_endpoints_require_api_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = StudioDB(Path(tmp) / "studio.db")
            app = create_app(db=db, api_token="secret-tok-120")
            client = TestClient(app)

            self.assertEqual(client.get("/api/models").status_code, 401)
            self.assertEqual(client.post("/api/models/e5_small_onnx/download").status_code, 401)
            self.assertEqual(client.delete("/api/models/e5_small_onnx").status_code, 401)

            with (
                mock.patch("studio.server.app.check_system", return_value=mock.MagicMock(hardware=None)),
                mock.patch("studio.server.app.runtime.get_nvidia_vram_mb", return_value=0),
                mock.patch("studio.server.app.models_manager.list_models_status", return_value=[]),
            ):
                ok_resp = client.get("/api/models", headers={"X-API-Token": "secret-tok-120"})
            self.assertEqual(ok_resp.status_code, 200)
            self.assertIn("whisper", ok_resp.json())

    def test_strict_vs_fill_mode_on_15_min_transcript(self) -> None:
        # 3 сильных момента + 10 спокойных/средних эпизодов (~17 минут)
        sentences: list[tuple[str, float, float]] = []
        t = 0.0
        for idx in range(13):
            if idx == 1:
                sentences.append(("Шок! Почему этот босс в игре взорвал весь зал?!", t, t + 12.0))
                sentences.append(("Неожиданная история и победа на уровне!", t + 12.2, t + 26.0))
            elif idx == 5:
                sentences.append(("Шок! Почему такси в городе так опоздало?!", t, t + 12.0))
                sentences.append(("Неожиданная история про поезд и смешной финал!", t + 12.2, t + 26.0))
            elif idx == 9:
                sentences.append(("Шок! Какой секрет конфликта вскрылся в финале?!", t, t + 12.0))
                sentences.append(("Смешная драма и победа, я смеялся до слёз!", t + 12.2, t + 26.0))
            else:
                sentences.append((f"Обычный спокойный рассказ про день номер {idx}.", t, t + 12.0))
                sentences.append((f"Продолжение спокойной мысли номер {idx}.", t + 12.2, t + 26.0))
            t += 30.0

        words = _words_from_sentences(sentences)
        emb = _FakeEmbedder()
        logs_strict: list[str] = []
        strict_clips = smart_cutter.find_smart_clips(
            words,
            duration=t + 5.0,
            count=10,
            min_len=18.0,
            max_len=32.0,
            smart_fill_mode="strict",
            min_score=55.0,
            embedder=emb,
            log=logs_strict.append,
        )
        self.assertEqual(len(strict_clips), 3)
        self.assertTrue(any("только сильные" in m for m in logs_strict))

        logs_fill: list[str] = []
        fill_clips = smart_cutter.find_smart_clips(
            words,
            duration=t + 5.0,
            count=10,
            min_len=18.0,
            max_len=32.0,
            smart_fill_mode="fill",
            min_score=55.0,
            embedder=emb,
            log=logs_fill.append,
        )
        self.assertEqual(len(fill_clips), 10)
        self.assertTrue(any("добор до лимита" in m for m in logs_fill))
        for a, b in zip(fill_clips, fill_clips[1:]):
            self.assertLessEqual(a.end, b.start)

    def test_centered_dedup_keeps_distinct_episodes_of_same_speaker(self) -> None:
        # Имитируем высокий общий фон одного спикера: cos сырых векторов ~0.85, но после центрирования темы различны
        class _SharedBgEmbedder:
            def encode(self, texts: list[str], *, prefix: str = "passage: ", batch_size: int = 32, cancel_event=None, on_batch=None) -> np.ndarray:
                out: list[np.ndarray] = []
                for txt in texts:
                    low = txt.lower()
                    v = np.array([0.92, 0.0, 0.0, 0.0], dtype=np.float32)  # сильный общий фон спикера
                    if "босс" in low or "игр" in low:
                        v[1] = 0.35
                    elif "такси" in low or "поезд" in low:
                        v[2] = 0.35
                    elif "интриг" in low or "шок" in low or "истори" in low:
                        v[3] = 0.35
                    v /= np.linalg.norm(v)
                    out.append(v)
                return np.vstack(out)

            def close(self) -> None:
                return None

        words = _words_from_sentences([
            ("Шок! Босс в игре оказался сильным.", 0.0, 10.0),
            ("Мы три часа пытались пройти этого босса!", 10.2, 20.0),
            ("Шок! Такси и поезд опоздали в городе.", 40.0, 50.0),
            ("Водитель такси поехал через весь город!", 50.2, 60.0),
        ])
        clips = smart_cutter.find_smart_clips(
            words,
            duration=65.0,
            count=2,
            min_len=18.0,
            max_len=30.0,
            smart_fill_mode="strict",
            min_score=20.0,
            embedder=_SharedBgEmbedder(),
        )
        self.assertEqual(len(clips), 2)


if __name__ == "__main__":
    unittest.main()
