"""Регрессионные тесты для v1.2.2: фикс 3221225477 (0xC0000005) и встроенные офлайн-модели."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import models_manager, processor, splitter, transcriber


class TestV122OfflineBundle(unittest.TestCase):
    def test_ffmpeg_3221225477_triggers_immediate_libx264_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src = tmp_path / "input.mp4"
            src.write_bytes(b"video")
            out_dir = tmp_path / "out"
            out_dir.mkdir()

            calls: list[list[str]] = []

            class _FakeRenderer:
                def render_clip(self, cmd: list[str], _dur: float, **_kw) -> None:
                    calls.append(cmd)
                    enc = cmd[cmd.index("-c:v") + 1]
                    if enc == "h264_nvenc":
                        raise RuntimeError("FFmpeg завершился с кодом 3221225477:\nAccess violation")
                    out_file = Path(cmd[-1])
                    out_file.write_bytes(b"0" * 20_000)

                def cancel(self) -> None:
                    return None

            logs: list[str] = []
            with (
                mock.patch("core.processor.has_video_stream", return_value=True),
                mock.patch("core.processor.preflight_hardware_encoder", return_value=(True, "ok")),
            ):
                res = processor.render_clips(
                    "ffmpeg",
                    src,
                    [splitter.Segment(0.0, 5.0)],
                    out_dir,
                    crop_mode="blur",
                    encoder="h264_nvenc",
                    renderer=_FakeRenderer(),
                    log=logs.append,
                )

            self.assertEqual(len(res), 1)
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[0][calls[0].index("-c:v") + 1], "h264_nvenc")
            self.assertEqual(calls[1][calls[1].index("-c:v") + 1], "libx264")
            self.assertNotIn("-hwaccel", calls[1])
            self.assertTrue(any("0xC0000005" in m and "libx264" in m for m in logs))

    def test_bundled_models_used_without_network(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "_internal"
            e5_dir = bundle / "models" / "e5_small_onnx"
            e5_dir.mkdir(parents=True)
            (e5_dir / "model_quantized.onnx").write_bytes(b"0" * 11_000_000)
            (e5_dir / "tokenizer.json").write_bytes(b"{}" * 1000)

            ws_dir = bundle / "models" / "whisper_small"
            ws_dir.mkdir(parents=True)
            (ws_dir / "model.bin").write_bytes(b"0" * 11_000_000)
            (ws_dir / "config.json").write_text("{}", encoding="utf-8")
            (ws_dir / "tokenizer.json").write_text("{}", encoding="utf-8")

            with (
                mock.patch("core.models_manager.runtime.bundle_dir", return_value=bundle),
                mock.patch("core.models_manager.runtime.ascii_cache_dir", return_value=Path(tmp) / "empty_cache"),
                mock.patch("core.models_manager._hf_download_file", side_effect=AssertionError("network should not be called")),
            ):
                onnx_p, tok_p = models_manager.ensure_e5_model()
                self.assertEqual(onnx_p, e5_dir / "model_quantized.onnx")
                self.assertEqual(tok_p, e5_dir / "tokenizer.json")
                self.assertTrue(models_manager.get_model_status("e5_small_onnx")["bundled"])
                self.assertTrue(models_manager.get_model_status("whisper_small")["bundled"])

                fake_wm = mock.MagicMock()
                with mock.patch("core.transcriber.paths.MODELS_CACHE_DIR", Path(tmp) / "empty_cache"):
                    loaded = transcriber._load_whisper_model(
                        fake_wm, "small", "cpu", "int8", 2, lambda _m: None
                    )
                self.assertIs(loaded, fake_wm.return_value)
                fake_wm.assert_called_once()
                self.assertEqual(fake_wm.call_args.args[0], str(ws_dir))
                self.assertTrue(fake_wm.call_args.kwargs.get("local_files_only"))


if __name__ == "__main__":
    unittest.main()
