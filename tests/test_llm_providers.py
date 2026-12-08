"""Тесты обратной совместимости режима mode='ai' без внешних LLM-провайдеров и ключей."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import local_analyze, pipeline, splitter
from core.transcriber import Word
from studio.server import config_bridge


class TestLocalFallbackWithoutLlm(unittest.TestCase):
    def test_mode_ai_with_empty_env_uses_local_algorithm_without_http(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            vid = tmp / "sample.mp4"
            vid.write_bytes(b"0" * 2048)
            out_dir = tmp / "out"
            out_dir.mkdir()

            words = [
                Word(float(i), float(i) + 0.8, w)
                for i, w in enumerate(
                    "Привет ребята сегодня разберём важную тему и секретный трюк который реально работает "
                    "потому что люди часто ошибаются здесь и теряют время на ровном месте вот почему нужно знать".split()
                )
            ]
            job_cfg = pipeline.JobConfig(
                src=str(vid),
                mode="ai",
                search_engine="fast",
                ai_count=2,
                hybrid=True,
                subs_enabled=False,
                out_dir=out_dir,
                ffmpeg="ffmpeg",
                ffprobe="ffprobe",
            )

            def fake_render(_ff, _inp, segs, outd, *_a, **_kw):
                res = []
                for idx in range(len(segs)):
                    p = Path(outd) / f"clip_{idx + 1:03d}.mp4"
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_bytes(b"mp4" * 2000)
                    res.append(p)
                return res

            fake_cand = local_analyze.Candidate(
                start=0.0,
                end=20.0,
                score=0.92,
                parts=[],
                title="Секретный трюк",
                text="Привет ребята сегодня разберём важную тему",
            )

            clean_env = {
                k: v for k, v in os.environ.items()
                if k not in ("LLM_PROVIDER", "LLM_API_KEY", "GEMINI_API_KEY", "DASHSCOPE_API_KEY", "OPENAI_API_KEY")
            }
            with mock.patch.dict(os.environ, clean_env, clear=True), \
                 mock.patch.object(splitter, "probe_duration", return_value=60.0), \
                 mock.patch("core.pipeline.transcribe_words", return_value=words), \
                 mock.patch("core.local_analyze.find_local", return_value=[fake_cand]) as m_local, \
                 mock.patch("core.pipeline.render_clips", side_effect=fake_render), \
                 mock.patch("core.ai._chat", side_effect=AssertionError("Внешний LLM HTTP вызов запрещён!")):
                res = pipeline.run_job(job_cfg, work_dir=tmp / "work")

            m_local.assert_called_once()
            self.assertEqual(len(res.paths), 1)
            self.assertEqual(res.metas[0]["title"], "Секретный трюк")

    def test_settings_ignore_legacy_llm_keys_in_env(self):
        with tempfile.TemporaryDirectory() as td:
            env_path = Path(td) / ".env"
            env_path.write_text(
                "GEMINI_API_KEY=AIza-legacy-secret\nLLM_PROVIDER=gemini\nSTORAGE_ROOT=D:/data\n",
                encoding="utf-8",
            )
            masked = config_bridge.get_masked_settings(env_path)
            self.assertEqual(masked["STORAGE_ROOT"], "D:/data")
            self.assertNotIn("LLM_PROVIDER", masked)
            self.assertNotIn("LLM_MODEL", masked)


if __name__ == "__main__":
    unittest.main()
