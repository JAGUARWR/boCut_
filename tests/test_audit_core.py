"""Регрессии аудита. Только локальные файлы и синтетические данные."""
from __future__ import annotations

import io
import json
import subprocess
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from core import downloader, paths, processor, retention_generator, runtime, transcriber, uniquifier
from core.processor import BannerSettings, Segment

TOOLS = Path(__file__).resolve().parents[1] / "tools"


class TimelineTests(unittest.TestCase):
    def test_hidden_token_never_returns_in_phrases_or_karaoke(self):
        words = [
            transcriber.Word(0, .2, "это"),
            transcriber.Word(.2, .4, "тайна", hidden=True),
            transcriber.Word(.4, .6, "-то"),
            transcriber.Word(.6, .8, ".секрет", hidden=True),
        ]
        phrases = transcriber.phrases_to_events(transcriber.group_words(words))
        self.assertEqual(phrases, [(0, .6, "это -то")])
        cues = transcriber.build_karaoke_cues(words, 0, 1)
        self.assertEqual([w["word"] for w in cues[0]["words"]], ["это", "-то"])

    def test_karaoke_trim_and_speed(self):
        plan = replace(uniquifier.make_plan("light", 4), speed=2, trim_start=.2, trim_end=.2)
        ass = "[Events]\nDialogue: 0,0:00:00.00,0:00:04.00,Karaoke,,0,0,0,,{\\k100}A {\\k300}B\n"
        adjusted = uniquifier.adjust_ass_text(ass, plan)
        self.assertIn("0:00:00.00,0:00:01.80", adjusted)
        self.assertIn(r"{\k40}A {\k140}B", adjusted)

    def test_mute_and_banner_are_mixed_before_speed_change(self):
        for pause in (False, True):
            with self.subTest(pause=pause):
                cmd = processor.build_command(
                    "ffmpeg", "a.mp4", Segment(10, 20), "out.mp4", "center", "libx264",
                    banner=BannerSettings(path="b.mp4", pause_video=pause),
                    banner_has_audio=True, timed_plan=(4, 6), banner_audio_volume=.25,
                    censor_intervals=[(2.0, 2.5)], uniquify_mode="light",
                )
                graph = cmd[cmd.index("-filter_complex") + 1]
                self.assertEqual(graph.count("asetrate="), 1)
                self.assertLess(graph.index("[a_muted]"), graph.index("asetrate="))
                marker = "concat=n=3:v=0:a=1" if pause else "alimiter=limit=0.95"
                self.assertLess(graph.index(marker), graph.index("asetrate="))
                if not pause:
                    self.assertIn("atrim=0:2.000,asetpts=PTS-STARTPTS,loudnorm=I=-14:TP=-1.5:LRA=11,volume=0.250", graph)

    @unittest.skipUnless((TOOLS / "ffmpeg.exe").is_file() and (TOOLS / "ffprobe.exe").is_file(), "Нет FFmpeg")
    def test_pause_keeps_tail_of_video_and_audio_after_uniquify(self):
        def run(*cmd):
            result = subprocess.run(
                cmd, capture_output=True, timeout=60, **runtime.subprocess_hidden_kwargs()
            )
            self.assertEqual(result.returncode, 0, result.stderr[-1000:])
            return result.stdout

        with tempfile.TemporaryDirectory() as td:
            src, out = Path(td) / "src.mp4", Path(td) / "out.mp4"
            ff = str(TOOLS / "ffmpeg.exe")
            run(ff, "-v", "error", "-f", "lavfi", "-i", "color=s=128x72:r=30:d=1",
                "-f", "lavfi", "-i", "sine=d=1", "-c:v", "libx264", "-c:a", "aac", src)
            plan = replace(uniquifier.make_plan("light_no_zoom", 1), trim_start=.05, trim_end=.05, speed=.97)
            cmd = processor.build_command(
                ff, src, Segment(0, 1), out, "center", "libx264", ffmpeg_preset="ultrafast",
                banner=BannerSettings(path=str(src), pause_video=True), timed_plan=(.3, .9),
                banner_has_audio=True, uniquify_plan=plan, censor_intervals=[(.1, .2)],
            )
            run(*cmd)
            result = json.loads(run(TOOLS / "ffprobe.exe", "-v", "error", "-of", "json",
                                    "-show_entries", "stream=duration", out))
            self.assertEqual(len(result["streams"]), 2)
            for stream in result["streams"]:
                self.assertAlmostEqual(float(stream["duration"]), 1.5 / .97, delta=.09)

    def test_one_probe_per_source_and_no_loudness_scan_if_silent(self):
        def render(cmd, *args, **kwargs):
            Path(cmd[-1]).write_bytes(b"x" * 11000)

        with (
            tempfile.TemporaryDirectory() as td,
            mock.patch.object(processor, "has_audio_stream", return_value=False) as audio,
            mock.patch.object(processor, "has_video_stream", return_value=True) as video,
            mock.patch.object(processor, "measure_loudness") as measure,
            mock.patch.object(processor.Renderer, "render_clip", side_effect=render),
        ):
            processor.render_clips(
                "ffmpeg", "in.mp4", [Segment(0, 1), Segment(1, 2)], Path(td), "center", "libx264",
            )
            audio.assert_called_once()
            video.assert_called_once()
            measure.assert_not_called()

    def test_ass_tail_survives_pause_and_cleanup_covers_command_failure(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "титры.ass"
            src.write_text("[Events]\nDialogue: 0,0:00:05.30,0:00:05.80,Default,,0,0,0,,tail\n", encoding="utf8")
            captured = []

            def fail(*args, **kwargs):
                captured.append(Path(kwargs["subtitles"]).read_text(encoding="utf8"))
                raise ValueError("invalid overlay")

            with (
                mock.patch.object(processor, "probe_banner_media", return_value=(2, True)),
                mock.patch.object(runtime, "ascii_cache_dir", return_value=root),
                mock.patch.object(processor, "build_command", side_effect=fail),
                self.assertRaisesRegex(RuntimeError, "invalid overlay"),
            ):
                processor.render_clips(
                    "ffmpeg", "in.mp4", [Segment(0, 4)], root / "клипы", "center", "libx264",
                    renderer=mock.Mock(), subtitle_paths=[src], uniquify_mode="light", has_audio=False,
                    banner=BannerSettings(path="b.mp4", pause_video=True), banner_mode="timed", timed_plans=[(1, 3)],
                )
            self.assertIn("tail", captured[0])
            self.assertEqual(list(root.rglob("*.ass")), [src])


class ProcessTests(unittest.TestCase):
    def test_pre_cancel_does_not_launch_ytdlp(self):
        cancel = threading.Event()
        cancel.set()
        with mock.patch.object(subprocess, "Popen") as start, self.assertRaises(downloader.DownloadCancelled):
            downloader._run_ytdlp_cli("yt-dlp", [], cancel_event=cancel)
        start.assert_not_called()

    def test_stalled_ytdlp_merger_is_terminated(self):
        proc = mock.Mock(stdout=io.BytesIO())
        output = mock.Mock()
        output.get.side_effect = [b"[Merger] Merging formats", downloader.queue.Empty()]
        with (
            mock.patch.object(subprocess, "Popen", return_value=proc),
            mock.patch.object(runtime, "kill_process_tree") as kill,
            mock.patch.object(downloader.queue, "Queue", return_value=output),
            mock.patch.object(downloader, "time") as clock,
        ):
            clock.monotonic.side_effect = [0, 5, 2000]
            with self.assertRaises(downloader.StalledDownload):
                downloader._run_ytdlp_cli("yt-dlp", [])
        kill.assert_called_with(proc)

    def test_downloader_callback_failure_terminates_process(self):
        proc = mock.Mock(stdout=io.BytesIO(b"[download] 10% of 10MiB at 1MiB/s ETA 00:09\n"))
        unregister = mock.Mock()
        with (
            mock.patch.object(subprocess, "Popen", return_value=proc),
            mock.patch.object(runtime, "kill_process_tree") as kill,
            self.assertRaisesRegex(ValueError, "callback"),
        ):
            downloader._run_ytdlp_cli(
                "yt-dlp", [], progress=mock.Mock(side_effect=ValueError("callback")),
                unregister_process=unregister,
            )
        kill.assert_called_once_with(proc)
        unregister.assert_called_once_with(proc)
        self.assertTrue(proc.stdout.closed)

    def test_cancel_during_twitch_audio_copy_cleans_up(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cancel = threading.Event()
            register = mock.Mock()
            unregister = mock.Mock()

            def fake_extract(*args, **kwargs):
                if fake_extract.first:
                    fake_extract.first = False
                    raise RuntimeError("no audio only")
                (root / "audio_src.mp4").write_bytes(b"mp4")

            fake_extract.first = True

            def fake_ffmpeg(cmd, **kwargs):
                Path(cmd[-1]).write_bytes(b"partial")
                raise downloader.DownloadCancelled()

            with (
                mock.patch.object(downloader, "_extract_with_retries", side_effect=fake_extract),
                mock.patch.object(downloader, "_run_ffmpeg_cancellable", side_effect=fake_ffmpeg) as ffmpeg,
                self.assertRaises(downloader.DownloadCancelled),
            ):
                downloader.download_audio(
                    "https://www.twitch.tv/videos/12345", root, root,
                    cancel_event=cancel, register_process=register, unregister_process=unregister,
                )
            self.assertIs(ffmpeg.call_args.kwargs["cancel_event"], cancel)
            self.assertIs(ffmpeg.call_args.kwargs["register_process"], register)
            self.assertIs(ffmpeg.call_args.kwargs["unregister_process"], unregister)
            self.assertEqual(list(root.iterdir()), [])

    def test_only_generator_parts_removed(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "[abc].mp4"
            keep = root / "a.mp4.other.part"
            keep.touch()
            part = retention_generator.part_path_for(target)
            part.touch()
            paths.cleanup_retention_parts(target)
            self.assertTrue(keep.exists())
            self.assertFalse(part.exists())

    def test_retention_step_failure_kills_ffmpeg_and_closes_pipes(self):
        proc = mock.Mock(stdin=io.BytesIO(), stderr=io.BytesIO())
        proc.poll.return_value = None
        sim = mock.Mock()
        sim.step.side_effect = ValueError("bad frame")
        with (
            tempfile.TemporaryDirectory() as td,
            mock.patch.object(subprocess, "Popen", return_value=proc),
            mock.patch.object(runtime, "kill_process_tree") as kill,
            mock.patch.object(retention_generator, "create_scene_sim", return_value=sim),
            mock.patch.object(retention_generator, "_resolve_ffmpeg", return_value="ffmpeg"),
            self.assertRaisesRegex(ValueError, "bad frame"),
        ):
            retention_generator.render_scene_video("marble_cascade", "ice", Path(td) / "scene.mp4")
        kill.assert_called_once_with(proc)
        self.assertTrue(proc.stdin.closed and proc.stderr.closed)

    def test_cancel_interrupts_blocked_mux(self):
        proc = mock.Mock(stdin=None, stderr=io.BytesIO())
        stopped = threading.Event()
        cancel = threading.Event()
        proc.poll.side_effect = lambda: -1 if stopped.is_set() else None
        with (
            mock.patch.object(subprocess, "Popen", return_value=proc),
            mock.patch.object(runtime, "kill_process_tree", side_effect=lambda p: stopped.set()),
            self.assertRaises(retention_generator.RetentionGenerationCancelled),
            retention_generator._scene_ffmpeg(["ffmpeg"], cancel, frames=False),
        ):
            cancel.set()
            self.assertTrue(stopped.wait(2))
        self.assertTrue(proc.stderr.closed)

    def test_failed_replace_does_not_report_old_retention_as_success(self):
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "movie.mp4"
            target.write_bytes(b"old" * 1000)
            proc = mock.Mock(stdin=io.BytesIO(), stderr=io.BytesIO())
            proc.wait.return_value = 0
            proc.poll.return_value = 0

            def fake_process(cmd, **kwargs):
                Path(cmd[-1]).write_bytes(b"new" * 1000)
                return proc

            with (
                mock.patch.object(subprocess, "Popen", side_effect=fake_process),
                mock.patch.object(retention_generator, "_resolve_ffmpeg", return_value="ffmpeg"),
                mock.patch.object(retention_generator, "safe_replace_file", side_effect=PermissionError()),
                self.assertRaises(PermissionError),
            ):
                retention_generator.render_scene_video(
                    "marble_cascade", "ice", target, duration_sec=.02, width=128, height=128, sound_enabled=False,
                )
            self.assertEqual(target.read_bytes(), b"old" * 1000)
            self.assertEqual(list(Path(td).iterdir()), [target])

    def test_downloader_logs_hide_proxy_and_signed_url(self):
        proxy = "https://login:password@proxy.invalid:8080"
        url = "https://media.invalid/secret?token=abcdef"
        logs = []
        with (
            tempfile.TemporaryDirectory() as td,
            mock.patch.object(downloader, "build_ytdlp_opts", return_value={"proxy": proxy}),
            mock.patch.object(downloader, "_extract_with_retries", side_effect=downloader.DownloadCancelled()),
            self.assertRaises(downloader.DownloadCancelled),
        ):
            downloader.download_audio(url, Path(td), Path(td), log=logs.append)
        logs.append(downloader._clean_ytdlp_error(f"Error: {url} via {proxy}"))
        self.assertIn("media.invalid", "\n".join(logs))
        for secret in ("login", "password", "secret", "abcdef"):
            self.assertNotIn(secret, "\n".join(logs))

    def test_retries_get_separate_staging_paths(self):
        staged = []

        def render(cmd, *args, **kwargs):
            staged.append(Path(cmd[-1]))
            staged[-1].write_bytes(b"x" * 11000)

        with tempfile.TemporaryDirectory() as td:
            for _ in range(2):
                processor.render_clips(
                    "ffmpeg", "in.mp4", [Segment(0, 1)], Path(td), "center", "libx264",
                    has_audio=False, renderer=mock.Mock(render_clip=render),
                )
        self.assertNotEqual(staged[0], staged[1])
