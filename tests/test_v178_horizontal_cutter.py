"""Offline checks for the 16:9 cutter, its local API and real FFmpeg output."""
from __future__ import annotations

import json
import subprocess
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
from fastapi.testclient import TestClient

from core import horizontal_cutter as cutter
from core import horizontal_speech as speech
from core import paths, runtime, transcriber
from studio.server.app import create_app
from studio.server.db import StudioDB

SEGMENTS = [
    {"start": 1.1, "end": 1.8, "title": "../Финал?"},
    {"start": 0.1, "end": 0.7, "title": "Начало"},
]
URL = "https://www.twitch.tv/videos/1234567"


def _blocked_whisper(wav, duration, cancel_event, progress):
    # Simulate a native decoder that does not yield to the cancellation hook.
    progress("Whisper", 0.5)
    time.sleep(30)
    return []


class TestHorizontalCommands(unittest.TestCase):
    def test_existing_dictionary_clamping_and_no_long_gap_muting(self):
        words = [transcriber.Word(-0.2, 0.1, "Сука!"), transcriber.Word(0.1, 0.3, "блять"),
                 transcriber.Word(0.4, 1, "хулиган"), transcriber.Word(1.7, 3.2, "бля")]
        self.assertEqual(speech.intervals(words, 2), [(0, 0.3), (1.7, 2)])
        many = [transcriber.Word(i, i + 0.2, "сука") for i in range(50)]
        self.assertEqual(len(speech.intervals(many, 50)), 50)

    def test_overlap_allowed_parent_traversal_rejected(self):
        items = [{"start": 0.2, "end": 1.5}, {"start": 1, "end": 2}]
        self.assertEqual(len(cutter.validate_segments(items, 2)), 2)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            (path / "dir").mkdir()
            (path / "movie.mp4").touch()
            with self.assertRaises(ValueError):
                cutter.validate_source(str(path / "dir" / ".." / "movie.mp4"))

    def test_copy_censor_command_has_aac_and_no_video_filter(self):
        cmd = cutter.cut_command("ffmpeg", Path("src.mp4"), cutter.Segment(60, 62, "test"),
                                 Path("out.mp4"), copy=True, censor_intervals=[(.1, .4)])
        self.assertEqual(cmd[cmd.index("-c:v") + 1], "copy")
        self.assertEqual(cmd[cmd.index("-c:a") + 1], "aac")
        self.assertNotIn("-vf", cmd)
        self.assertIn("sine=frequency=1000", cmd[cmd.index("-filter_complex") + 1])

    def test_validate_order_titles_and_boundaries(self):
        items = cutter.validate_segments(SEGMENTS, 2)
        self.assertEqual([s.start for s in items], [1.1, 0.1])
        self.assertEqual(cutter.validate_segments([{"start": 0, "end": 2}], 2)[0].title, "Отрезок 1")
        for bad in ([], SEGMENTS * 101, [{}], [{"start": 0, "end": 1, "title": 1}]):
            with self.assertRaises(ValueError):
                cutter.validate_segments(bad, 2)
        for start, end in ((-1, 2), (1, 1), (2, 1), (0, 3), (0, float("inf")), (float("nan"), 1),
                           ("1", 2), (True, 2), (0, None)):
            with self.subTest(start=start, end=end), self.assertRaises(ValueError):
                cutter.validate_segments([{"start": start, "end": end}], 2)

    def test_validate_source(self):
        for url in (URL, "https://youtu.be/abcd?t=0", "https://www.youtube.com/watch?v=abc"):
            self.assertEqual(cutter.validate_source(url), url)
        for value in ("", "file:///test.mp4", "../secret.mp4", "https://twitch.tv/user",
                      "https://youtube.com.invalid/watch?v=123", "https://user@youtube.com/watch?v=123",
                      "http://localhost/watch?v=123", "//host/share/test.mp4", str(Path(__file__).resolve())):
            with self.subTest(value=value), self.assertRaises(ValueError):
                cutter.validate_source(value)

    def test_commands(self):
        segment = cutter.Segment(4.5, 6, "Пример")
        src, dst = Path("a b.mp4"), Path("test.mp4")
        cmd = cutter.cut_command("ffmpeg", src, segment, dst, copy=False)
        self.assertIn("libx264", cmd)
        self.assertIn("aac", cmd)
        self.assertIn("0:a:0?", cmd)
        self.assertIn("pad=1920:1080", cmd[cmd.index("-vf") + 1])
        self.assertEqual(cmd[cmd.index("-t") + 1], "1.500000")
        self.assertEqual(cmd[-2:], ["+faststart", str(dst)])
        quick = cutter.cut_command("ffmpeg", src, segment, dst, copy=True)
        self.assertNotIn("-vf", quick)
        self.assertEqual(quick[quick.index("-c") + 1], "copy")
        concat = cutter.concat_command("ffmpeg", Path("parts.txt"), dst)
        self.assertIn("concat", concat)
        self.assertEqual(concat[concat.index("-safe") + 1], "1")
        self.assertIn("copy", concat)
        self.assertIn("+faststart", concat)

    def test_export_progress_does_not_regress_when_stream_timestamps_do(self):
        def encode(cmd, length, progress):
            for value in (0.8, 0.65, 1.0):
                progress(value)

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            op = cutter.Operation()
            source = Mock(has_audio=False)
            values = []
            with patch.object(cutter, "_ffmpeg", return_value="ffmpeg"), patch.object(
                op, "encode", side_effect=encode
            ), patch.object(op, "probe", return_value={"streams": [{"codec_type": "video"}]}):
                op.export(source, cutter.validate_segments(SEGMENTS, 2), work, merge=True, copy=False,
                          update=lambda _, value: values.append(value))
            self.assertEqual(values, sorted(values))
            self.assertEqual(values[-1], 99)

    def test_started_and_late_processes_are_cancelled(self):
        op = cutter.Operation()
        first, late, complete = Mock(), Mock(), Mock()
        op.register(first)
        op.register(complete)
        op.unregister(complete)
        with patch.object(runtime, "kill_process_tree") as kill:
            op.cancel()
            op.register(late)
            self.assertEqual([call.args[0] for call in kill.call_args_list], [first, late])


class TestHorizontalAPI(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        # On Windows TEMP may contain an 8.3 alias. The API publishes canonical paths.
        self.root = Path(temp.name).resolve()
        self.src = self.root / "запись.mp4"
        self.src.write_bytes(b"0123456789")
        self.enterContext(patch.object(paths, "projects_root_dir", return_value=self.root / "projects"))
        self.enterContext(patch.object(paths, "horizontal_cache_dir", return_value=self.root / "horizontal_cache"))
        # No lifespan hooks, polling, update checks, hardware detection or network.
        self.app = create_app(db=StudioDB(self.root / "studio.db"), job_manager=Mock(is_busy=lambda: False),
                              web_dist=self.root, api_token="local-test")
        self.manager = self.app.state.horizontal
        self.addCleanup(self.manager.shutdown)
        self.client = TestClient(self.app, headers={"X-API-Token": "local-test"})
        self.addCleanup(self.client.close)
        self.probe = self.enterContext(patch.object(cutter.Operation, "probe", return_value={
            "streams": [{"codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p",
                         "width": 1280, "height": 720}], "format": {"duration": "2", "format_name": "mov,mp4,m4a,3gp,3g2,mj2"}
        }))
        self.enterContext(patch.object(cutter, "_ffmpeg", return_value="ffmpeg"))

    def wait(self, job_id, status="done"):
        for _ in range(250):
            response = self.client.get(f"/api/horizontal/jobs/{job_id}")
            self.assertEqual(response.status_code, 200)
            state = response.json()
            if state["job"]["status"] not in ("running", "cancelling"):
                self.assertEqual(state["job"]["status"], status, state)
                return state
            time.sleep(0.01)
        self.fail("job did not finish")

    def source(self):
        result = self.client.post("/api/horizontal/source", json={"source": str(self.src)})
        self.assertEqual(result.status_code, 202, result.text)
        state = self.wait(result.json()["job"]["job_id"])
        self.assertEqual(state["job"]["progress"], 100)
        return state["source"]

    def test_range_cookie_invalid_id_and_file_change(self):
        src = self.source()
        url = src["url"]
        self.assertTrue(src["copy_ok"])
        self.assertEqual(self.client.get("/api/horizontal/state").json()["source"], src)
        self.assertEqual(self.client.get("/api/media/horizontal/bad").status_code, 404)
        self.assertEqual(self.client.head(url).headers["content-length"], "10")
        self.assertEqual(self.client.get(url).content, b"0123456789")
        self.client.post("/api/auth/session")
        del self.client.headers["X-API-Token"]
        self.assertEqual(self.client.get("/api/horizontal/state").status_code, 401)
        for value, expected in (("2-5", b"2345"), ("-3", b"789"), ("8-", b"89")):
            response = self.client.get(url, headers={"Range": f"bytes={value}"})
            self.assertEqual(response.status_code, 206)
            self.assertEqual(response.content, expected)
            self.assertTrue(response.headers["content-range"].endswith("/10"))
        self.assertEqual(self.client.get(url, headers={"Range": "bytes=10-"}).status_code, 416)
        self.src.write_bytes(b"changed")
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.cookies.clear()
        self.assertEqual(self.client.get(url).status_code, 401)

    def test_webm_range_and_video_stream_reuse_for_preview(self):
        data = self.probe.return_value
        data["format"]["format_name"] = "matroska,webm"
        video = data["streams"][0]
        video["codec_name"] = "vp9"
        data["streams"].append({"codec_type": "audio", "codec_name": "opus"})
        self.src = self.src.with_suffix(".webm")
        self.src.write_bytes(b"webm")
        with patch.object(cutter.Operation, "encode") as encode:
            source = self.source()
            encode.assert_not_called()
            self.assertFalse(source["copy_ok"])
            response = self.client.get(source["url"], headers={"Range": "bytes=0-1"})
            self.assertEqual(response.headers["content-type"], "video/webm")
            self.assertEqual(response.content, b"we")
            video["codec_name"] = "h264"
            self.src = self.src.with_suffix(".mkv")
            self.src.write_bytes(b"mkv")
            encode.side_effect = lambda cmd, *_: Path(cmd[-1]).write_bytes(b"preview")
            source = self.source()
            cmd = encode.call_args.args[0]
            self.assertEqual(cmd[cmd.index("-c:v") + 1], "copy")
            self.assertEqual(cmd[cmd.index("-c:a") + 1], "aac")
            self.assertEqual(self.client.get(source["url"]).content, b"preview")

    def test_background_download_progress_cancel_and_old_source(self):
        old = self.source()
        started = threading.Event()

        def download(url, work, binary, **kwargs):
            (work / "test.part").write_bytes(b"part")
            kwargs["progress"](0.5)
            started.set()
            kwargs["cancel_event"].wait(5)
            raise cutter.downloader.DownloadCancelled()

        with patch.object(cutter.downloader, "download_video", side_effect=download):
            job = self.client.post("/api/horizontal/source", json={"source": URL}).json()["job"]
            self.assertTrue(started.wait(2))
            self.assertTrue(self.app.state.jobs_busy())
            path = "/api/horizontal/jobs/" + job["job_id"]
            self.assertEqual(self.client.get(path).json()["job"]["progress"], 40)
            self.assertEqual(self.client.post("/api/horizontal/source", json={"source": URL}).status_code, 409)
            self.assertEqual(self.client.post(path + "/cancel").status_code, 200)
            self.assertEqual(self.wait(job["job_id"], "cancelled")["source"], old)
        self.assertFalse(self.app.state.jobs_busy())
        self.assertEqual(self.client.get(old["url"]).content, b"0123456789")
        self.manager.shutdown()
        self.assertFalse(list(self.root.rglob("*.part")))
        self.assertTrue(self.src.is_file())

    def test_download_retries_audio_only_and_owns_only_its_workspace(self):
        def fake_download(url, work, binary, **kwargs):
            self.assertFalse(kwargs["use_cache"])
            path = work / "vod.mp4"
            path.write_bytes(b"mp4")
            return path

        self.probe.side_effect = [
            {"streams": [{"codec_type": "audio"}]}, self.probe.return_value,
        ]
        with patch.object(cutter.downloader, "download_video", side_effect=fake_download) as download:
            result = self.client.post("/api/horizontal/source", json={"source": URL})
            src = self.wait(result.json()["job"]["job_id"])["source"]
            self.assertEqual(self.client.get(src["url"]).content, b"mp4")
            self.assertEqual([c.kwargs["force_video_selector"] for c in download.call_args_list], [False, True])
        self.manager.shutdown()
        self.assertFalse(list(self.root.rglob("vod.mp4")))
        self.assertTrue(self.src.exists())

    def test_export_api_validation_and_publication(self):
        src = self.source()
        payload = {"segments": SEGMENTS, "source_id": src["id"]}
        url = "/api/horizontal/export"
        self.assertEqual(self.client.post(url, json={**payload, "source_id": "bad"}).status_code, 404)
        self.assertEqual(self.client.post(url, json={**payload, "segments": []}).status_code, 400)
        self.assertEqual(self.client.post(url, json={**payload, "merge": "no"}).status_code, 422)
        self.assertEqual(self.client.get("/api/horizontal/jobs/bad").status_code, 404)
        self.assertEqual(self.client.post("/api/horizontal/jobs/bad/cancel").status_code, 404)
        self.assertEqual(self.client.post("/api/horizontal/jobs/bad/open-folder").status_code, 404)

        def encode(cmd, length, progress):
            Path(cmd[-1]).write_bytes(b"output")
            progress(1)

        with patch.object(cutter.Operation, "encode", side_effect=encode):
            result = self.client.post(url, json=payload)
            self.assertEqual(result.status_code, 202)
            jid = result.json()["job"]["job_id"]
            job = self.wait(jid)["job"]
        self.assertEqual(job["progress"], 100)
        self.assertEqual(len(job["files"]), 2)
        folder = self.root / "projects" / ("horizontal_" + jid)
        self.assertEqual(Path(job["folder"]), folder)
        self.assertIn("Финал", job["files"][0])
        self.assertTrue(all((folder / f).is_file() and Path(f).name == f for f in job["files"]))
        with patch.object(runtime, "open_folder_native", return_value=str(folder)) as open_folder:
            self.assertEqual(self.client.post(f"/api/horizontal/jobs/{jid}/open-folder").status_code, 200)
            open_folder.assert_called_once_with(folder)
        self.manager.shutdown()
        self.assertTrue(folder.is_dir())

    def test_export_shutdown_never_publishes_partial_files(self):
        source = self.source()
        started = threading.Event()

        def export(operation, src, segments, work, **kwargs):
            (work / "output").mkdir()
            (work / "output/partial.mp4").write_bytes(b"partial")
            started.set()
            operation.cancelled.wait(5)
            return ["partial.mp4"]

        with patch.object(cutter.Operation, "export", export):
            state = self.client.post("/api/horizontal/export", json={
                "segments": SEGMENTS, "source_id": source["id"], "merge": True,
            }).json()
            self.assertTrue(started.wait(2))
            self.assertTrue(self.app.state.jobs_busy())
            self.app.state.shutdown_services()
            self.wait(state["job"]["job_id"], "cancelled")
            self.assertFalse(self.app.state.jobs_busy())
            self.assertFalse(list(self.root.rglob("partial.mp4")))

    def _audio_source(self):
        self.probe.return_value["streams"].append({"codec_type": "audio", "codec_name": "aac"})
        source = self.source()
        self.assertTrue(source["has_audio"])
        return source

    def test_censor_export_contract_and_duplicate_intervals(self):
        src = self._audio_source()
        api = "/api/horizontal/export"
        payload = {"segments": [*SEGMENTS, SEGMENTS[0]], "source_id": src["id"], "censor_profanity": True}
        for data in ({"censor_profanity": "false"}, {"censor_mode": "unknown"}):
            self.assertEqual(self.client.post(api, json={**payload, **data}).status_code, 422)
        self.client.post("/api/auth/session")
        del self.client.headers["X-API-Token"]
        self.assertEqual(self.client.post(api, json=payload).status_code, 401)
        self.client.headers["X-API-Token"] = "local-test"
        cmds = []

        def encode(cmd, length, progress):
            cmds.append(cmd)
            Path(cmd[-1]).write_bytes(b"output")
            progress(1)

        with patch.object(cutter.Operation, "encode", side_effect=encode), patch.object(speech, "SpeechSession") as asr:
            asr.return_value.analyze.side_effect = [[(0.1, 0.3)], []]
            jid = self.client.post(api, json={**payload, "censor_mode": "mute"}).json()["job"]["job_id"]
            job = self.wait(jid)["job"]
            self.assertEqual(job["censored_count"], 2)
            self.assertEqual(job["censor_mode"], "mute")
            self.assertTrue(job["censor_profanity"])
            self.assertEqual(len(job["files"]), 3)
            self.assertEqual(asr.return_value.analyze.call_count, 2)
            asr.return_value.close.assert_called_once()
        self.assertEqual([cmd[cmd.index("-ss") + 1] for cmd in cmds[:2]], ["1.100000", "0.100000"])
        self.assertEqual([cmd[cmd.index("-t") + 1] for cmd in cmds[:2]], ["0.700000", "0.600000"])
        self.assertTrue(all("-vn" in cmd and "16000" in cmd for cmd in cmds[:2]))
        self.assertIn("volume=enable", " ".join(cmds[2]))
        self.assertNotIn("sine=", " ".join(cmds[2]))
        self.assertNotIn("-filter_complex", cmds[3])

    def test_cancel_waiting_for_studio_render_lock(self):
        source = self._audio_source()
        payload = {"segments": SEGMENTS, "source_id": source["id"], "censor_profanity": True}
        with runtime.render_lock(lock_dir=self.root), patch.object(speech, "SpeechSession") as asr:
            jid = self.client.post("/api/horizontal/export", json=payload).json()["job"]["job_id"]
            for _ in range(100):
                stage = self.manager.status(jid)["job"]["stage"]
                if "Ожидание" in stage:
                    break
                time.sleep(0.02)
            self.assertIn("Ожидание", stage)
            self.client.post(f"/api/horizontal/jobs/{jid}/cancel")
            self.wait(jid, "cancelled")
            asr.assert_not_called()

    def test_cancel_during_blocking_speech_process(self):
        source = self._audio_source()
        payload = {"segments": SEGMENTS, "source_id": source["id"], "censor_profanity": True}

        def write_wav(cmd, *_):
            Path(cmd[-1]).write_bytes(b"stub")

        with patch.object(cutter.Operation, "encode", side_effect=write_wav), patch.object(
            speech, "recognize", _blocked_whisper
        ):
            job = self.client.post("/api/horizontal/export", json=payload).json()["job"]
            jid = job["job_id"]
            url = "/api/horizontal/jobs/" + jid
            until = time.monotonic() + 20
            while time.monotonic() < until:
                job = self.manager.status(jid)["job"]
                if job["progress"] > 10 or job["status"] != "running":
                    break
                time.sleep(0.05)
            self.assertEqual(job["status"], "running", job)
            self.assertGreater(job["progress"], 10)
            self.assertIn("Поиск мата", job["stage"])
            self.assertEqual(self.client.post("/api/horizontal/source", json={"source": str(self.src)}).status_code, 409)
            start = time.monotonic()
            self.client.post(url + "/cancel")
            self.assertEqual(self.wait(jid, "cancelled")["job"]["censored_count"], 0)
            self.assertLess(time.monotonic() - start, 5)
        self.assertEqual(self.manager.status()["source"], source)
        self.manager.shutdown()
        self.assertFalse(list(self.root.rglob("speech.wav")))
        self.assertFalse(list((self.root / "projects").iterdir()))

    def test_recognition_error_never_publishes_uncensored_output(self):
        source = self._audio_source()
        payload = {"segments": SEGMENTS, "source_id": source["id"], "censor_profanity": True}
        with patch.object(cutter.Operation, "encode"), patch.object(speech, "SpeechSession") as asr:
            asr.return_value.analyze.side_effect = RuntimeError("Whisper unavailable")
            job = self.client.post("/api/horizontal/export", json=payload).json()["job"]
            result = self.wait(job["job_id"], "error")["job"]
            self.assertIn("Whisper", result["error"])
            self.assertFalse(result["files"])
            self.assertFalse(result["folder"])
            asr.return_value.close.assert_called_once()

    def test_invalid_source_and_incompatible_copy(self):
        self.assertEqual(self.client.post("/api/horizontal/source", json={"source": "a.txt"}).status_code, 400)
        self.probe.return_value["streams"][0]["height"] = 960
        src = self.source()
        self.assertFalse(src["copy_ok"])
        res = self.client.post("/api/horizontal/export", json={
            "source_id": src["id"], "segments": SEGMENTS, "stream_copy": True,
        })
        self.assertEqual(res.status_code, 400)
        self.probe.return_value = {"streams": [{"codec_type": "audio"}]}
        job = self.client.post("/api/horizontal/source", json={"source": str(self.src)}).json()["job"]
        error = self.wait(job["job_id"], "error")
        self.assertIn("видеодорожки", error["job"]["error"])
        self.assertEqual(error["source"], src)


@unittest.skipUnless(runtime.find_ffmpeg() and runtime.find_ffprobe(), "local FFmpeg and ffprobe required")
class TestRealHorizontal(unittest.TestCase):
    def test_selected_wavs_and_actual_tone_timing(self):
        def fake_whisper(wav, duration, stop, progress):
            with wave.open(str(wav), "rb") as audio:
                self.assertEqual((audio.getframerate(), audio.getnchannels()), (16000, 1))
                self.assertAlmostEqual(audio.getnframes() / 16000, duration, delta=0.002)
            self.assertFalse(stop.is_set())
            progress("Речь", 0.5)
            return [transcriber.Word(.02, .10, "привет"), transcriber.Word(.20, .40, "сука!")]

        def spectrum(path, start, duration=0.1):
            audio = subprocess.check_output([
                runtime.find_ffmpeg(), "-v", "error", "-i", str(path), "-vn", "-ar", "8000",
                "-ac", "1", "-f", "f32le", "-",
            ], timeout=15, **runtime.subprocess_hidden_kwargs())
            samples = np.frombuffer(audio, dtype="<f4")
            window = samples[round(start * 8000):round((start + duration) * 8000)]
            self.assertEqual(len(window), round(duration * 8000))
            levels = np.abs(np.fft.rfft(window)) * 2 / len(window)
            return levels[round(440 * duration)], levels[round(1000 * duration)]

        def assert_audio(path, start, mode):
            voice, beep = spectrum(path, start)
            if mode == "clean":
                self.assertGreater(voice, .05)
            else:
                self.assertLess(voice, .004)
            if mode == "beep":
                self.assertGreater(beep, .012)
            else:
                self.assertLess(beep, .004)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            src = root / "source.mp4"
            subprocess.run([
                runtime.find_ffmpeg(), "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30",
                "-f", "lavfi", "-i", "sine=frequency=440", "-t", "2", "-c:v", "libx264",
                "-g", "60", "-sc_threshold", "0", "-c:a", "aac", str(src)
            ], check=True, timeout=30, **runtime.subprocess_hidden_kwargs())
            op = cutter.Operation()
            source = op.prepare(src, root, lambda *_: None)
            segments = cutter.validate_segments(SEGMENTS, source.duration)
            for copy, merge, mode in ((False, False, "beep"), (False, True, "beep"),
                                      (True, False, "beep"), (True, True, "beep"), (True, False, "mute")):
                work = root / f"{copy}_{merge}_{mode}"
                work.mkdir()
                progress = []
                with self.subTest(copy=copy, merge=merge, mode=mode), patch.object(speech, "SpeechSession") as asr:
                    def analyze(wav, duration, report):
                        words = fake_whisper(wav, duration, op.cancelled, lambda _, f: report(f))
                        return speech.intervals(words, duration)

                    asr.return_value.analyze.side_effect = analyze
                    files = op.export(source, segments, work, merge=merge, copy=copy,
                                      update=lambda label, f, events=progress: events.append((label, f)),
                                      censor_profanity=True, censor_mode=mode)
                    self.assertEqual(op.censored_count, 2)
                    self.assertEqual(asr.return_value.analyze.call_count, 2)
                    self.assertFalse((work / "speech.wav").exists())
                    self.assertTrue(any("Поиск мата в отрезке 2/2" in label for label, _ in progress))
                    values = [value for _, value in progress]
                    self.assertEqual(values, sorted(values))
                    self.assertEqual(len(files), 1 if merge else 2)
                    for name in files:
                        dest = work / "output" / name
                        info = op.probe(dest)
                        self.assertEqual([x["codec_name"] for x in info["streams"]], ["h264", "aac"])
                        self.assertEqual(info["streams"][0]["width"], 320 if copy else 1920)
                        # Fast concatenation includes video back to the preceding keyframe.
                        offset = segments[0].start if copy and merge else 0
                        assert_audio(dest, offset + .05, "clean")
                        assert_audio(dest, offset + .25, mode)
                        assert_audio(dest, offset + .46, "clean")
                        if merge:
                            second = .7
                            if copy:
                                first = op.probe(work / "part_001.mov")
                                second = float(first["format"]["duration"]) + segments[1].start
                            assert_audio(dest, second + .25, mode)
                            assert_audio(dest, second + .45, "clean")

    def test_long_filter_script_keeps_clean_gaps(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            src, dst = work / "in.mp4", work / "out.mp4"
            subprocess.run([
                runtime.find_ffmpeg(), "-v", "error", "-f", "lavfi", "-i", "color=s=160x90:r=5",
                "-f", "lavfi", "-i", "sine=frequency=440", "-t", "30", "-c:v", "libx264",
                "-c:a", "aac", str(src)
            ], check=True, timeout=30, **runtime.subprocess_hidden_kwargs())
            intervals = [(i / 5, i / 5 + .1) for i in range(150)]
            cmd = cutter.cut_command(runtime.find_ffmpeg(), src, cutter.Segment(0, 30, "Long"), dst,
                                     copy=True, censor_intervals=intervals)
            self.assertIn("-/filter_complex", cmd)
            cutter.Operation().encode(cmd, 30, lambda _: None)
            samples = np.frombuffer(subprocess.check_output([
                runtime.find_ffmpeg(), "-v", "error", "-i", str(dst), "-vn", "-ar", "8000",
                "-ac", "1", "-f", "f32le", "-",
            ], timeout=20, **runtime.subprocess_hidden_kwargs()), dtype="<f4")
            for i in (0, 60, 149):
                for shift, freq in ((0, 1000), (800, 440)):
                    start = i * 1600 + 200 + shift
                    self.assertEqual(np.abs(np.fft.rfft(samples[start:start + 400])).argmax() * 20, freq)

    def test_end_to_end_api_reverses_two_scenes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            src = root / "Две сцены.mp4"
            # One long GOP so both seeks require decoding from an earlier keyframe.
            subprocess.run([
                runtime.find_ffmpeg(), "-loglevel", "error", "-f", "lavfi", "-i",
                "color=red:s=320x180:r=20:d=1[r];color=blue:s=320x180:r=20:d=1[b];[r][b]concat=n=2:v=1:a=0",
                "-c:v", "libx264", "-g", "100", "-sc_threshold", "0", str(src),
            ], check=True, timeout=30, **runtime.subprocess_hidden_kwargs())
            with patch.object(paths, "projects_root_dir", return_value=root / "projects"):
                app = create_app(db=StudioDB(root / "studio.db"), job_manager=Mock(), web_dist=root, api_token="test")
                client = TestClient(app, headers={"X-API-Token": "test"})

                def finish(response):
                    self.assertEqual(response.status_code, 202, response.text)
                    url = "/api/horizontal/jobs/" + response.json()["job"]["job_id"]
                    deadline = time.monotonic() + 30
                    while time.monotonic() < deadline:
                        state = client.get(url).json()
                        if state["job"]["status"] != "running":
                            self.assertEqual(state["job"]["status"], "done", state)
                            self.assertEqual(state["job"]["progress"], 100)
                            return state
                        time.sleep(0.05)
                    self.fail("FFmpeg timeout")

                try:
                    source = finish(client.post("/api/horizontal/source", json={"source": str(src)}))["source"]
                    header = client.get(source["url"], headers={"Range": "bytes=0-31"})
                    self.assertEqual(header.status_code, 206)
                    self.assertEqual(header.content, src.read_bytes()[:32])
                    job = finish(client.post("/api/horizontal/export", json={
                        "segments": SEGMENTS, "source_id": source["id"], "merge": True,
                    }))["job"]
                finally:
                    app.state.horizontal.shutdown()
                    client.close()
            movie = Path(job["folder"]) / job["files"][0]
            self.assertTrue(src.exists())
            for sec, channel in ((0.2, 2), (1.0, 0)):
                rgb = subprocess.check_output([
                    runtime.find_ffmpeg(), "-loglevel", "error", "-ss", str(sec), "-i", str(movie),
                    "-frames:v", "1", "-vf", "scale=2:2", "-pix_fmt", "rgb24", "-f", "rawvideo", "-",
                ], timeout=15, **runtime.subprocess_hidden_kwargs())
                self.assertGreater(rgb[channel], 200)
                self.assertLess(rgb[2 - channel], 20)

    def test_proxy_for_non_mp4_and_letterbox_for_vertical(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            src = work / "vertical.mkv"
            subprocess.run([
                runtime.find_ffmpeg(), "-loglevel", "error", "-f", "lavfi", "-i", "color=red:s=180x320:r=10",
                "-t", "1", "-c:v", "ffv1", str(src)
            ], check=True, timeout=30, **runtime.subprocess_hidden_kwargs())
            op = cutter.Operation()
            source = op.prepare(src, work, lambda *_: None)
            self.assertFalse(source.copy_ok)
            self.assertNotEqual(source.playback, src)
            self.assertEqual(op.probe(source.playback)["streams"][0]["codec_name"], "h264")
            files = op.export(source, [cutter.Segment(0, 0.6, "Портрет")], work, merge=False, copy=False,
                              update=lambda *_: None)
            clip = work / "output" / files[0]
            rgb = subprocess.check_output([
                runtime.find_ffmpeg(), "-loglevel", "error", "-i", str(clip), "-frames:v", "1",
                "-vf", "scale=16:9", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"
            ], timeout=15, **runtime.subprocess_hidden_kwargs())
            self.assertLess(rgb[0], 10)
            self.assertGreater(rgb[(4 * 16 + 8) * 3], 200)

    def test_two_second_cut_concat_copy_and_no_audio(self):
        op = cutter.Operation()
        exe = runtime.find_ffmpeg()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for audio in (True, False):
                src = root / f"Видео {audio}.mp4"
                cmd = [exe, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30"]
                if audio:
                    cmd += ["-f", "lavfi", "-i", "sine=frequency=440", "-c:a", "aac"]
                subprocess.run([*cmd, "-t", "2", "-c:v", "libx264", "-g", "3", str(src)],
                               check=True, timeout=30, **runtime.subprocess_hidden_kwargs())
                source = op.prepare(src, root, lambda *_: None)
                self.assertTrue(source.copy_ok)
                segments = cutter.validate_segments(SEGMENTS, source.duration)
                for merge, copy in [(False, False), (True, False), (True, True)]:
                    work = root / f"{audio}_{merge}_{copy}"
                    work.mkdir()
                    values = []
                    with patch.object(speech, "SpeechSession") as asr:
                        files = op.export(source, segments, work, merge=merge, copy=copy,
                                          censor_profanity=not audio,
                                          update=lambda _, p, values=values: values.append(p))
                        asr.assert_not_called()
                        self.assertEqual(op.censored_count, 0)
                    self.assertEqual(len(files), 1 if merge else 2)
                    self.assertEqual(values, sorted(values))
                    for index, name in enumerate(files):
                        path = work / "output" / name
                        info = json.loads(subprocess.check_output([
                            runtime.find_ffprobe(), "-v", "error", "-show_streams", "-show_format", "-of", "json",
                            str(path),
                        ], timeout=15, **runtime.subprocess_hidden_kwargs()))
                        video = info["streams"][0]
                        self.assertEqual((video["width"], video["height"]), (320, 180) if copy else (1920, 1080))
                        self.assertEqual([s["codec_name"] for s in info["streams"]],
                                         ["h264", "aac"] if audio else ["h264"])
                        expected = 1.3 if merge else segments[index].duration
                        self.assertAlmostEqual(float(info["format"]["duration"]), expected, delta=0.5 if copy else 0.1)
                        data = path.read_bytes()
                        self.assertLess(data.index(b"moov"), data.index(b"mdat"))
