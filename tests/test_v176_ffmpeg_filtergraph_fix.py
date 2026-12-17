"""Офлайн-тесты v1.7.6: валидность filter_complex + -map, has_audio и разбор ошибок FFmpeg."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

from PIL import Image

from core import processor, runtime, uniquifier
from core.processor import BannerSettings, Segment, SplitSettings


def _find_ffmpeg() -> str | None:
    root = Path(__file__).resolve().parent.parent
    for cand in (root / "tools" / "ffmpeg.exe", root / "tools" / "ffmpeg"):
        if cand.is_file():
            return str(cand)
    try:
        found = runtime.find_ffmpeg()
    except Exception:
        found = None
    return str(found) if found else shutil.which("ffmpeg")


def _find_ffprobe(ffmpeg: str) -> str:
    cand = Path(ffmpeg).with_name("ffprobe.exe")
    if cand.is_file():
        return str(cand)
    cand2 = Path(ffmpeg).with_name("ffprobe")
    if cand2.is_file():
        return str(cand2)
    return shutil.which("ffprobe") or "ffprobe"


def validate_command_graph(cmd: list[str], *, has_audio: bool) -> list[str]:
    """Статически проверяет filter_complex и -map: метки, пады, ссылки на входы."""
    problems: list[str] = []
    if "-filter_complex" not in cmd:
        return ["нет -filter_complex"]
    graph = cmd[cmd.index("-filter_complex") + 1]
    maps: list[str] = []
    for i, tok in enumerate(cmd):
        if tok == "-map" and i + 1 < len(cmd):
            maps.append(cmd[i + 1])
    input_count = sum(1 for tok in cmd if tok == "-i")
    if input_count < 1:
        problems.append("нет входов -i")

    if has_audio:
        if not any(m == "0:a?" or m.startswith("0:a") or m == "[a_out]" for m in maps):
            problems.append(f"нет аудио в -map: {maps}")
    else:
        if any(m.startswith("0:a") for m in maps):
            problems.append(f"аудио замаплено при has_audio=False: {maps}")
        if "[0:a" in graph:
            problems.append("filter_complex ссылается на [0:a] при has_audio=False")
        if "-af" in cmd:
            problems.append("-af задан при has_audio=False")

    chains = [c.strip() for c in graph.split(";") if c.strip()]
    defined: list[str] = []
    consumed: Counter[str] = Counter()
    mapped_labels = {m.strip("[]") for m in maps if m.startswith("[")}
    chain_info: list[tuple[list[str], list[str], str]] = []
    for idx, chain in enumerate(chains):
        rest = chain
        ins: list[str] = []
        while rest.startswith("["):
            end = rest.find("]")
            if end == -1:
                problems.append(f"chain {idx}: незакрытая входная метка")
                break
            ins.append(rest[1:end])
            rest = rest[end + 1 :]
        outs = re.findall(r"\[([^\]]+)\]", rest)
        filt = re.sub(r"\[[^\]]+\]", "", rest).strip()
        if not filt:
            problems.append(f"chain {idx}: пустая цепочка фильтров")
        if not outs:
            problems.append(f"chain {idx}: нет выходной метки")
        for raw in ins:
            if re.match(r"^\d+:", raw):
                num = int(raw.split(":", 1)[0])
                if num >= input_count:
                    problems.append(f"chain {idx}: вход [{raw}] вне списка -i ({input_count})")
                if not has_audio and raw.startswith("0:a"):
                    problems.append(f"chain {idx}: [0:a] при has_audio=False")
            else:
                consumed[raw] += 1
                if raw not in defined and raw not in {o for _, os_, _ in chain_info for o in os_}:
                    problems.append(f"chain {idx}: неизвестный вход [{raw}]")
        for out in outs:
            if out in defined:
                problems.append(f"chain {idx}: дублирующаяся выходная метка [{out}]")
            defined.append(out)
        chain_info.append((ins, outs, chain))

    for out in defined:
        count = consumed[out]
        if out in mapped_labels:
            if count != 0:
                problems.append(f"метка [{out}] одновременно в -map и внутри графа")
        elif count != 1:
            problems.append(f"выходная метка [{out}] использована {count} раз(а)")

    for m in maps:
        if m.startswith("["):
            label = m.strip("[]")
            if label not in defined:
                problems.append(f"-map {m}: метка не определена")
    for m in maps:
        if not m.startswith("["):
            if m.startswith("0:a") and not has_audio:
                problems.append(f"-map {m}: нет аудиопотока")
            elif not (m.startswith("0:") or re.match(r"^\d+:", m)):
                problems.append(f"-map {m}: неизвестный поток")

    # Все цепочки должны быть достижимы из -map (нет висячих фильтров/падов).
    by_out: dict[str, int] = {}
    for idx, (_ins, outs, _chain) in enumerate(chain_info):
        for out in outs:
            by_out.setdefault(out, idx)
    reachable: set[int] = set()
    stack = [m.strip("[]") for m in maps if m.startswith("[")]
    while stack:
        label = stack.pop()
        ci = by_out.get(label)
        if ci is None or ci in reachable:
            continue
        reachable.add(ci)
        for raw in chain_info[ci][0]:
            if not re.match(r"^\d+:", raw):
                stack.append(raw)
    for idx, (_ins, _outs, chain) in enumerate(chain_info):
        if idx not in reachable:
            problems.append(f"недостижимая цепочка {idx}: {chain[:80]}")
    return problems


class TestFiltergraphMatrix(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        root = Path(cls._tmp.name)
        cls.overlay = root / "overlay.png"
        Image.new("RGBA", (64, 32), (255, 0, 0, 128)).save(cls.overlay)
        cls.banner_png = root / "banner.png"
        Image.new("RGBA", (320, 96), (0, 255, 0, 200)).save(cls.banner_png)
        cls.banner_mp4 = root / "banner.mp4"
        cls.retention = root / "retention.mp4"
        cls.subtitles = root / "sub.ass"
        cls.subtitles.write_text(
            "[Script Info]\nScriptType: v4.00+\n\n[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:00.00,0:00:04.00,Default,,0,0,0,,Test\n",
            encoding="utf-8",
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def _command(
        self,
        *,
        crop_mode: str,
        uniquify_mode: str,
        retention: bool,
        banner_kind: str,
        overlay: bool,
        subtitles: bool,
        has_audio: bool,
        censor: bool = False,
    ) -> list[str]:
        segment = Segment(0.0, 4.0)
        plan = (
            uniquifier.make_plan(uniquify_mode, segment.duration, seed=42)
            if uniquify_mode in ("light", "light_no_zoom")
            else None
        )
        banner = None
        timed_plan = None
        banner_has_audio = False
        if banner_kind == "png":
            banner = BannerSettings(path=str(self.banner_png))
        elif banner_kind == "timed_audio":
            banner = BannerSettings(path=str(self.banner_mp4))
            timed_plan = (0.5, 1.5)
            banner_has_audio = True
        elif banner_kind == "pause_audio":
            banner = BannerSettings(path=str(self.banner_mp4), pause_video=True)
            timed_plan = (0.5, 1.5)
            banner_has_audio = True
        elif banner_kind == "pause_silent":
            banner = BannerSettings(path=str(self.banner_mp4), pause_video=True)
            timed_plan = (0.5, 1.5)
            banner_has_audio = False
        split = (
            SplitSettings(region=(0.69, 0.66, 0.30, 0.33), cam_pct=35, region_locked=True)
            if crop_mode in ("split", "webcam_retention", "webcam_blur")
            else None
        )
        return processor.build_command(
            "ffmpeg",
            "input.mp4",
            segment,
            "out.mp4",
            crop_mode,
            "libx264",
            banner=banner,
            subtitles=str(self.subtitles) if subtitles else None,
            audio_filter=processor.build_audio_filter(None, segment.duration),
            split=split,
            timed_plan=timed_plan,
            banner_has_audio=banner_has_audio,
            censor_intervals=[(0.4, 0.6)] if censor else None,
            retention_video=str(self.retention) if retention else None,
            uniquify_mode=uniquify_mode,
            uniquify_plan=plan,
            overlay_image_path=str(self.overlay) if overlay else None,
            overlay_x=0.3,
            overlay_y=0.7,
            overlay_scale=0.5,
            overlay_start=0.2,
            overlay_end=1.2,
            has_audio=has_audio,
        )

    def test_filtergraph_and_maps_are_valid_for_full_matrix(self) -> None:
        crops = ["split", "webcam_retention", "webcam_blur", "center", "blur", "full_retention"]
        banners = ["none", "png", "timed_audio", "pause_audio", "pause_silent"]
        checked = 0
        failures: list[str] = []
        with mock.patch.object(processor, "probe_video_frame_size", return_value=(1920, 1080)), \
             mock.patch.object(processor, "_probe_banner_codec", return_value=None):
            for mode in ("off", "light", "light_no_zoom"):
                for crop in crops:
                    for retention in (False, True):
                        for banner in banners:
                            for overlay in (False, True):
                                for subs in (False, True):
                                    for has_audio in (True, False):
                                        cmd = self._command(
                                            crop_mode=crop,
                                            uniquify_mode=mode,
                                            retention=retention,
                                            banner_kind=banner,
                                            overlay=overlay,
                                            subtitles=subs,
                                            has_audio=has_audio,
                                        )
                                        checked += 1
                                        problems = validate_command_graph(cmd, has_audio=has_audio)
                                        if problems:
                                            failures.append(
                                                f"mode={mode} crop={crop} ret={retention} "
                                                f"banner={banner} overlay={overlay} subs={subs} "
                                                f"audio={has_audio}: {problems[:3]}"
                                            )
        self.assertEqual(checked, 3 * 6 * 2 * 5 * 2 * 2 * 2)
        self.assertEqual(failures, [], "\n".join(failures[:10]))

    def test_censor_and_legacy_aliases_keep_graph_valid(self) -> None:
        failures: list[str] = []
        with mock.patch.object(processor, "probe_video_frame_size", return_value=(1920, 1080)), \
             mock.patch.object(processor, "_probe_banner_codec", return_value=None):
            for mode in ("off", "light", "medium", "strong"):
                for banner in ("none", "timed_audio", "pause_audio", "pause_silent"):
                    for has_audio in (True, False):
                        cmd = self._command(
                            crop_mode="webcam_blur",
                            uniquify_mode=mode,
                            retention=True,
                            banner_kind=banner,
                            overlay=False,
                            subtitles=True,
                            has_audio=has_audio,
                            censor=True,
                        )
                        problems = validate_command_graph(cmd, has_audio=has_audio)
                        if problems:
                            failures.append(
                                f"mode={mode} banner={banner} audio={has_audio}: {problems[:3]}"
                            )
        self.assertEqual(failures, [], "\n".join(failures[:10]))

    def test_webcam_blur_split_has_unique_labels(self) -> None:
        with mock.patch.object(processor, "probe_video_frame_size", return_value=(1920, 1080)):
            cmd = self._command(
                crop_mode="webcam_blur",
                uniquify_mode="light",
                retention=False,
                banner_kind="none",
                overlay=False,
                subtitles=False,
                has_audio=True,
            )
        graph = cmd[cmd.index("-filter_complex") + 1]
        self.assertNotIn("[wb_fg]scale=", graph)
        self.assertIn("split=2[wb_bg][wb_fg_src]", graph)
        self.assertIn("[wb_fg_src]scale=", graph)
        self.assertEqual(validate_command_graph(cmd, has_audio=True), [])


class TestRealFfmpegUniquify(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.ffmpeg = _find_ffmpeg()
        if not cls.ffmpeg:
            raise unittest.SkipTest("FFmpeg не найден")
        cls.ffprobe = _find_ffprobe(cls.ffmpeg)
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        cls.src_audio = cls.root / "src_audio.mp4"
        cls.src_noaudio = cls.root / "src_noaudio.mp4"
        cls._make_media()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    @classmethod
    def _make_media(cls) -> None:
        made = subprocess.run(
            [
                cls.ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc=size=640x360:rate=30:duration=1.2",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=1.2",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", str(cls.src_audio),
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )
        assert made.returncode == 0, made.stderr[-800:]
        noaudio = subprocess.run(
            [
                cls.ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(cls.src_audio), "-an", "-c:v", "copy", str(cls.src_noaudio),
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )
        assert noaudio.returncode == 0, noaudio.stderr[-800:]

    def _plan(self) -> uniquifier.UniquifyPlan:
        return uniquifier.UniquifyPlan(
            mode="light", trim_start=0.05, trim_end=0.05, fps=uniquifier.FPS_EXPR,
            speed=1.03, zoom=1.027, dx=12, dy=-14,
            contrast=1.03, brightness=0.01, saturation=1.08, gamma=1.01,
            grid=56, sample_rate=44100, audio_bitrate="160k",
            bass=1.5, treble=1.0,
            make="Apple", model="iPhone 15 Pro", software="18.1.1",
            quicktime_model="iPhone15,2", creation_time="2026-12-01T10:00:00Z",
            source_duration=1.0, extra_metadata={"com.apple.quicktime.make": "Apple"},
        )

    def _probe(self, path: Path) -> dict:
        proc = subprocess.run(
            [
                self.ffprobe, "-v", "error", "-show_entries",
                "stream=codec_type,codec_name,width,height,sample_rate:format=duration",
                "-of", "json", str(path),
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
        return json.loads(proc.stdout or "{}")

    def test_has_audio_stream_probe_detects_audio_and_silent_video(self) -> None:
        self.assertTrue(processor.has_audio_stream(self.ffprobe, self.src_audio))
        self.assertFalse(processor.has_audio_stream(self.ffprobe, self.src_noaudio))
        self.assertFalse(processor.has_audio_stream(self.ffprobe, self.src_noaudio, 0))

    def test_uniquify_light_with_and_without_audio_renders_valid_mp4(self) -> None:
        plan = self._plan()
        for has_audio, src in ((True, self.src_audio), (False, self.src_noaudio)):
            out = self.root / f"center_audio_{has_audio}.mp4"
            cmd = processor.build_command(
                self.ffmpeg, src, Segment(0.0, 1.0), out, "center", "libx264",
                uniquify_plan=plan, has_audio=has_audio,
            )
            self.assertEqual(validate_command_graph(cmd, has_audio=has_audio), [])
            run = subprocess.run(
                cmd, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=180,
            )
            self.assertEqual(run.returncode, 0, run.stderr[-1500:])
            self.assertTrue(out.is_file() and out.stat().st_size > 10000)
            meta = self._probe(out)
            streams = meta.get("streams", [])
            video = [s for s in streams if s.get("codec_type") == "video"]
            audio = [s for s in streams if s.get("codec_type") == "audio"]
            self.assertEqual(len(video), 1)
            self.assertEqual(video[0].get("codec_name"), "h264")
            self.assertEqual((int(video[0]["width"]), int(video[0]["height"])), (1080, 1920))
            if has_audio:
                self.assertEqual(len(audio), 1)
                self.assertEqual(audio[0].get("codec_name"), "aac")
                self.assertEqual(int(audio[0].get("sample_rate", 0)), plan.sample_rate)
            else:
                self.assertEqual(audio, [])
            self.assertGreater(float(meta["format"]["duration"]), 0.5)

    def test_no_audio_pause_banner_with_voiceover_renders(self) -> None:
        plan = self._plan()
        out = self.root / "pause_noaudio.mp4"
        cmd = processor.build_command(
            self.ffmpeg, self.src_noaudio, Segment(0.0, 1.0), out, "blur", "libx264",
            banner=BannerSettings(path=str(self.src_audio), pause_video=True),
            timed_plan=(0.2, 0.6), banner_has_audio=True,
            uniquify_plan=plan, has_audio=False,
        )
        self.assertEqual(validate_command_graph(cmd, has_audio=False), [])
        run = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=180,
        )
        self.assertEqual(run.returncode, 0, run.stderr[-1500:])
        self.assertTrue(out.is_file() and out.stat().st_size > 10000)
        meta = self._probe(out)
        types = {s.get("codec_type") for s in meta.get("streams", [])}
        self.assertIn("video", types)
        self.assertIn("audio", types)


class TestFfmpegErrorFormatting(unittest.TestCase):
    def test_keeps_meaningful_lines_above_generic_binding_error(self) -> None:
        stderr = "\n".join(
            [
                "ffmpeg version 6.1.1 Copyright (c) 2000-2023 the FFmpeg developers",
                "  built with gcc 12.2.0 (Rev6, Built by MSYS2 project)",
                "  configuration: --enable-gpl --enable-libx264",
                "Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'in.mp4':",
                "  Metadata:",
                "    major_brand     : isom",
                "  Duration: 00:00:10.00, start: 0.000000, bitrate: 800 kb/s",
                "  Stream #0:0[0x1](und): Video: h264 (High), yuv420p(progressive), 1280x720",
                "frame=   12 fps=0.0 q=0.0 size=0kB time=00:00:00.40 bitrate=N/A speed=2.1x",
                "[AVFilterGraph @ 000001] Stream specifier ':a' in filtergraph description "
                "[0:v]scale=1080:1920[vout];[0:a]loudnorm[a_out] matches no streams.",
                "Error binding filtergraph inputs/outputs: Invalid argument",
            ]
        )
        text = processor.extract_ffmpeg_error(stderr, returncode=4294967274)
        self.assertIn("FFmpeg завершился с кодом 4294967274", text)
        self.assertIn("Stream specifier ':a'", text)
        self.assertIn("matches no streams", text)
        self.assertIn("Error binding filtergraph inputs/outputs: Invalid argument", text)
        self.assertLess(text.index("matches no streams"), text.index("Error binding"))
        for noise in ("ffmpeg version", "built with", "configuration:", "Stream #0", "frame=", "Metadata:"):
            self.assertNotIn(noise, text)

    def test_keeps_last_five_meaningful_lines(self) -> None:
        stderr = "\n".join(
            [f"problem line {i}: failed to process stage {i}" for i in range(1, 9)]
            + [
                "frame=  100 fps=30 q=28.0 size=1024kB time=00:00:03.00",
                "Stream #0:0: Video: h264",
            ]
        )
        text = processor.extract_ffmpeg_error(stderr, returncode=1)
        for i in range(4, 9):
            self.assertIn(f"problem line {i}", text)
        for i in range(1, 4):
            self.assertNotIn(f"problem line {i}:", text)
        self.assertNotIn("frame=", text)
        self.assertNotIn("Stream #", text)


if __name__ == "__main__":
    unittest.main()
