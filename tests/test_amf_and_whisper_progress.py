import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import hardware, processor, splitter, transcriber
from studio.server import config_bridge
from utils.system_check import SystemInfo


class TestHardwareAndProcessorStability(unittest.TestCase):
    def test_resolve_execution_plan_amf_always_single_worker(self):
        hw = hardware.HardwareProfile(
            cpu_name="AMD Ryzen 7",
            cpu_physical_cores=8,
            cpu_logical_cores=16,
            ram_total_gb=32.0,
            ram_available_gb=20.0,
            gpu_name="Radeon RX 6700 XT",
            encoders=["h264_amf", "libx264"],
        )
        for mode in ("auto", "balanced", "quiet", "max"):
            plan = hardware.resolve_execution_plan(hw, mode)
            self.assertEqual(plan.encoder, "h264_amf")
            self.assertEqual(plan.workers, 1, f"mode={mode} must keep h264_amf workers=1")

    def test_preflight_hardware_encoder_detects_failure(self):
        self.assertTrue(processor.preflight_hardware_encoder("ffmpeg", "libx264"))
        with mock.patch("core.processor.subprocess.run") as m_run:
            m_run.return_value = mock.Mock(returncode=1, stderr="amf init failed")
            self.assertFalse(processor.preflight_hardware_encoder("ffmpeg", "h264_amf"))
            m_run.side_effect = subprocess.TimeoutExpired(cmd="ffmpeg", timeout=12)
            self.assertFalse(processor.preflight_hardware_encoder("ffmpeg", "h264_amf"))
            m_run.side_effect = None
            m_run.return_value = mock.Mock(returncode=0, stderr="")
            self.assertTrue(processor.preflight_hardware_encoder("ffmpeg", "h264_amf"))

    def test_render_clips_preflight_fallback_and_circuit_breaker(self):
        segs = [splitter.Segment(0.0, 10.0), splitter.Segment(10.0, 20.0), splitter.Segment(20.0, 30.0)]
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            in_vid = out_dir / "in.mp4"
            in_vid.write_bytes(b"0" * 1024)
            seen_encoders = []

            def fake_render_clip(self, cmd, duration, progress=None, cancel_event=None, below_normal=False):
                enc = cmd[cmd.index("-c:v") + 1]
                seen_encoders.append(enc)
                out = Path(cmd[-1])
                out.write_bytes(b"x" * 20000)
                return out

            with mock.patch("core.processor.measure_loudness", return_value=None), \
                 mock.patch("core.processor.preflight_hardware_encoder", return_value=False) as m_pre, \
                 mock.patch.object(processor.Renderer, "render_clip", autospec=True, side_effect=fake_render_clip):
                paths = processor.render_clips(
                    "ffmpeg", str(in_vid), segs, out_dir,
                    crop_mode="blur", encoder="h264_amf", workers=2,
                )
            m_pre.assert_called_once()
            self.assertEqual(len(paths), 3)
            self.assertEqual(seen_encoders, ["libx264", "libx264", "libx264"])

            # Circuit breaker: preflight passes, clip 1 fails on h264_amf -> remaining clips use libx264
            seen_encoders2 = []
            out_dir2 = Path(td) / "out2"

            def fake_render_clip_cb(self, cmd, duration, progress=None, cancel_event=None, below_normal=False):
                enc = cmd[cmd.index("-c:v") + 1]
                seen_encoders2.append(enc)
                if enc == "h264_amf":
                    raise RuntimeError("amf hung on first frame")
                out = Path(cmd[-1])
                out.write_bytes(b"x" * 20000)
                return out

            with mock.patch("core.processor.measure_loudness", return_value=None), \
                 mock.patch("core.processor.preflight_hardware_encoder", return_value=True), \
                 mock.patch.object(processor.Renderer, "render_clip", autospec=True, side_effect=fake_render_clip_cb):
                paths2 = processor.render_clips(
                    "ffmpeg", str(in_vid), segs, out_dir2,
                    crop_mode="blur", encoder="h264_amf", workers=2,
                )
            self.assertEqual(len(paths2), 3)
            self.assertEqual(seen_encoders2[0], "h264_amf")
            self.assertEqual(seen_encoders2[1:], ["libx264", "libx264", "libx264"])


class TestWhisperProgressAndConfig(unittest.TestCase):
    def test_hf_tqdm_class_reports_progress_and_speed(self):
        events = []
        cls = transcriber._make_hf_tqdm_class(
            progress=lambda m, f: events.append((m, f)),
            log=None,
            model_size="small",
        )
        bar = cls(total=10 * 1024 * 1024, desc="model.bin")
        bar.update(5 * 1024 * 1024)
        bar.close()
        self.assertTrue(any("Скачивание модели small" in m for m, _ in events), f"events={events}")
        self.assertTrue(any(f is not None and 0.0 <= f <= 1.0 for _, f in events))

    def test_transcribe_words_extracts_wav_and_reports_realtime(self):
        fake_word = mock.Mock(word="Привет", start=0.1, end=0.6)
        fake_seg = mock.Mock(words=[fake_word], end=10.0)
        fake_info = mock.Mock(duration=20.0, language="ru", language_probability=0.98)
        fake_model = mock.Mock()
        fake_model.transcribe.return_value = ([fake_seg], fake_info)
        progress_msgs = []
        extracted_wav_used = []

        def fake_transcribe(media_arg, **kwargs):
            extracted_wav_used.append(media_arg)
            return ([fake_seg], fake_info)

        fake_model.transcribe.side_effect = fake_transcribe

        def fake_run_hidden(cmd, **kwargs):
            Path(cmd[-1]).write_bytes(b"0" * 2048)
            return mock.Mock(returncode=0)

        with tempfile.TemporaryDirectory() as td:
            vid = Path(td) / "video.mp4"
            vid.write_bytes(b"0" * 1024)
            fake_sys = SystemInfo(ffmpeg="ffmpeg", ffprobe="ffprobe", nvenc=False)
            with mock.patch("core.transcriber._load_whisper_model", return_value=fake_model), \
                 mock.patch("utils.system_check.check_system", return_value=fake_sys), \
                 mock.patch("utils.system_check.run_hidden", side_effect=fake_run_hidden):
                words = transcriber.transcribe_words(
                    str(vid),
                    model_size="small",
                    language="ru",
                    duration=20.0,
                    progress=lambda m, f: progress_msgs.append((m, f)),
                    device="cpu",
                )

        self.assertEqual(len(words), 1)
        self.assertEqual(words[0].text, "Привет")
        self.assertTrue(extracted_wav_used and extracted_wav_used[0].endswith(".wav"))
        _, call_kwargs = fake_model.transcribe.call_args
        self.assertTrue(call_kwargs["vad_filter"])
        self.assertEqual(call_kwargs["vad_parameters"], {"min_silence_duration_ms": 500})
        self.assertEqual(call_kwargs["beam_size"], 1)
        self.assertTrue(any("realtime" in m and "ETA" in m for m, _ in progress_msgs))

    def test_config_bridge_defaults_and_max_clips(self):
        hw = hardware.HardwareProfile(
            cpu_name="AMD",
            cpu_physical_cores=8,
            cpu_logical_cores=16,
            ram_total_gb=32.0,
            ram_available_gb=20.0,
            gpu_name="RX 6700",
            encoders=["h264_amf", "libx264"],
        )
        sysinfo = SystemInfo(
            ffmpeg="ffmpeg",
            ffprobe="ffprobe",
            nvenc=False,
            hardware=hw,
        )
        cfg = config_bridge.default_studio_config()
        self.assertEqual(cfg["render_workers"], 1)
        self.assertIsNone(cfg["max_clips"])

        cfg["render_workers"] = 2
        cfg["max_clips"] = 15
        job_cfg = config_bridge.build_job_config("in.mp4", cfg, sysinfo, Path("out"))
        # h264_amf forces render_workers=1 even if user selects 2
        self.assertEqual(job_cfg.render_workers, 1)
        self.assertEqual(job_cfg.max_clips, 15)


if __name__ == "__main__":
    unittest.main()
