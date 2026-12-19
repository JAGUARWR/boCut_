"""Offline editorial regressions: no remote models, no downloads or UI."""

import tempfile
import threading
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np

from core import ai_assistant, local_analyze, moment_quality, pipeline, smart_cutter
from core.runtime import CancelledError
from core.transcriber import Word


def transcript(lines):
    words = []
    for start, end, sentence in lines:
        tokens = sentence.split()
        step = (end - start) / len(tokens)
        for k, token in enumerate(tokens):
            words.append(Word(start + step * k, start + step * (k + 1), token))
    return words


SETUP = [
    (0, 5, "Почему меня не слышно в чате, проверка микрофона один два три?"),
    (5.1, 11, "Поставьте плюс в чат если звук нормально работает у вас сейчас."),
    (11.2, 17, "Я сейчас перезапущу настройки и ещё раз посмотрю что со звуком."),
    (17.1, 22, "Пока просто ждём когда все зрители подключатся к трансляции."),
]
STORY = [
    (25, 30, "Знаете зачем мой кот каждый вечер будил весь подъезд?"),
    (30.1, 36, "Я неделю караулил его у двери и даже поставил там камеру."),
    (36.2, 41, "Оказалось, он научился звонить в соседскую дверь за ужином."),
    (41.1, 46, "В итоге сосед кормил моего кота чаще чем я!"),
]
SPONSOR = [
    (49, 54, "Почему именно сейчас выгодно купить 100 подписок за полцены?"),
    (54.1, 59, "Наш спонсор дарит скидку по промокоду до конца недели!"),
    (59.1, 66, "Переходи по ссылке в описании и забирай бесплатный пробный месяц!"),
    (66.1, 71, "Успей купить прямо сейчас пока действует эта невероятная акция!"),
]


class FlatEncoder:
    """No semantic preference. Isolate the behaviour of the local editorial signals."""

    def encode(self, texts, **kwargs):
        return np.ones((len(texts), 1), dtype=np.float32)


def results(lines, *, count=1, target=20, minimum=15, maximum=24):
    words = transcript(lines)
    duration = lines[-1][1]
    return [
        local_analyze.find_local(
            words, duration, count=count, min_dur=minimum, max_dur=maximum, target_dur=target
        ),
        smart_cutter.find_smart_clips(
            words,
            duration,
            count=count,
            min_len=minimum,
            max_len=maximum,
            target_len=target,
            embedder=FlatEncoder(),
            smart_fill_mode="fill",
        ),
    ]


class TestMomentQuality(unittest.TestCase):
    def test_story_beats_clickbait_setup_and_sponsor(self):
        for clips in results(SETUP + STORY + SPONSOR):
            (clip,) = clips
            self.assertAlmostEqual(clip.start, 25, delta=0.2)
            self.assertAlmostEqual(clip.end, 46, delta=0.36)
            self.assertIn("Вопрос и ответ", clip.parts["reason"])
            self.assertIn("Развязка", clip.parts["reason"])
            self.assertGreater(clip.score, 55)
            self.assertLessEqual(clip.score, 100)

    def test_fill_does_not_reintroduce_service_or_ad_only(self):
        for lines in (SETUP, SPONSOR):
            for clips in results(lines, count=5, minimum=10):
                self.assertEqual(clips, [])

    def test_no_padding_into_adjacent_speech(self):
        lines = [
            (0, 5, "Мы просто настраиваем микрофон до эфира."),
            *[(s - 20, e - 20, text) for s, e, text in STORY],
            (26, 31, "А теперь переходим к следующему большому вопросу."),
        ]
        for clips in results(lines):
            (clip,) = clips
            self.assertEqual(clip.parts.get("render_bounds", (clip.start, clip.end)), (5, 26))
            self.assertNotIn("теперь", clip.text)

    def test_short_complete_reaction_survives_without_filling_dead_air(self):
        lines = [
            (0, 3, "Остался один против троих!"),
            (3, 7, "Не может быть, я выиграл!"),
            (19, 23, "И сейчас я сделаю паузу в игре."),
        ]
        for clips in results(lines):
            (clip,) = clips
            self.assertEqual(clip.start, 0)
            self.assertLess(clip.end, 7.5)

    def test_product_mentions_inside_a_story_are_not_automatically_ads(self):
        lines = [
            (0, 6, "Почему мой персонаж исчез после обновления игры?"),
            (6, 12, "Мы с партнером побежали в магазин и нашли старую коробку."),
            (12, 19, "Оказалось, я случайно зашел на сервер брата!"),
        ]
        for clips in results(lines):
            self.assertIn("персонаж", clips[0].text)
            self.assertIn("брата", clips[0].text)

    def test_ordinary_discussion_of_pricing_is_not_a_promo(self):
        lines = [
            (0, 6, "Почему магазин вчера отменил скидку на все продукты?"),
            (6, 12, "Мы посмотрели документы и нашли одну важную ошибку."),
            (12, 19, "Оказалось, касса продавала товар за половину себестоимости!"),
        ]
        for clips in results(lines):
            self.assertTrue(clips[0].text.startswith("Почему магазин"))
            self.assertIn("себестоимости", clips[0].text)

    def test_questions_without_answer_and_loops_lose_to_resolution(self):
        loop = [(i * 5, i * 5 + 5, "Почему почему почему миллион почему миллион?") for i in range(4)]
        for clips in results(loop + STORY):
            self.assertIn("сосед", clips[0].text)
            self.assertNotIn("миллион", clips[0].text)

    def test_whisper_outro_and_unmarked_transcription_loop_are_not_clips(self):
        for phrase in ("Спасибо за просмотр!", "Thanks for watching!", "Фраза снова зациклилась."):
            lines = [(5 * i, 5 * i + 5, phrase) for i in range(5)]
            for clips in results(lines, count=3):
                self.assertEqual(clips, [])

    def test_english_payoff_stays_with_setup_before_a_change_of_topic(self):
        text = [
            "So I just want to get through the agenda.",
            "Let's see if we have any messages in here.",
            "Why did my startup lose a million dollars in ten minutes?",
            "We shipped a change to the currency converter on a Friday.",
            "A developer had mixed up cents and dollars.",
            "Turns out we were really selling new laptops for ten bucks!",
            "Anyway we have another caller on the phone.",
        ]
        for clips in results(
            [(5 * i, 5 * i + 4.9, t) for i, t in enumerate(text)], minimum=13.5, maximum=43.5, target=30
        ):
            self.assertTrue(clips[0].text.startswith("Why"))
            self.assertTrue(clips[0].text.endswith("ten bucks!"))

    def test_fill_suppresses_verbatim_replay_even_far_away(self):
        replay = [(s + 80, e + 80, text) for s, e, text in STORY]
        for clips in results(STORY + replay, count=4):
            self.assertEqual(len(clips), 1)

    def test_target_changes_selected_ending_without_cutting_words(self):
        lines = [
            (5 * i, 5 * i + 5, f"Сегодня команда номер {i} начинает новый этап большого турнира.")
            for i in range(10)
        ]
        for target in (15, 35):
            for clips in results(lines, target=target, minimum=10, maximum=45):
                self.assertAlmostEqual(clips[0].end - clips[0].start, target, delta=0.01)

    def test_no_punctuation_use_pauses_and_dont_join_across_silence(self):
        lines = [
            (0, 6, "сегодня я случайно разбил любимую вазу мамы"),
            (7, 14, "оказалось она и сама хотела ее давно выбросить"),
            (20, 32, "дальше мы посмотрим несколько фотографий"),
        ]
        for clips in results(lines, minimum=10, maximum=40, target=32):
            self.assertIn("вазу", clips[0].text)
            self.assertLess(clips[0].end, 15)

    def test_small_semantic_budget_keeps_highlight_between_uniform_samples(self):
        lines = [
            (i * 30, i * 30 + 10, f"Команда номер {i} идет по коридору и смотрит на дверь.")
            for i in range(60)
        ]
        lines[37] = (1110, 1120, "Представьте, я остался один против пятерых и выиграл клатч!")
        with patch.object(smart_cutter, "MAX_E5_CANDIDATES", 4):
            clips = smart_cutter.find_smart_clips(
                transcript(lines), 1800, min_len=9, max_len=15, count=1, embedder=FlatEncoder()
            )
        self.assertIn("клатч", clips[0].text)

    def test_audio_rise_beats_constant_noise_and_single_click(self):
        for curve in ([0.95] * 20, [0.1] * 10 + [1] + [0.1] * 9):
            self.assertEqual(moment_quality._arc(curve, 0, 20, 1), 0)
        self.assertGreater(moment_quality._arc([0.1] * 12 + [0.8] * 8, 0, 20, 1), 0.8)

    @unittest.skipUnless(Path("tools/ffmpeg.exe").is_file(), "local FFmpeg unavailable")
    def test_ffmpeg_stream_multiple_blocks_and_partial_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "levels.wav"
            with wave.open(str(src), "wb") as stream:
                stream.setparams((1, 2, 16000, 0, "NONE", ""))
                stream.writeframes(np.repeat(np.array([100, 10000], dtype="<i2"), 16000 * 10).tobytes())
            curve, _ = local_analyze.energy_curve(src, ffmpeg="tools/ffmpeg.exe")
            self.assertEqual(len(curve), 80)
            self.assertAlmostEqual(curve[40] - curve[39], 40, delta=0.1)

    def test_cancel_during_search(self):
        event = threading.Event()
        event.set()
        with self.assertRaises(CancelledError):
            local_analyze.find_local(transcript(STORY), 46, cancel_event=event)
        with self.assertRaises(CancelledError):
            smart_cutter.find_smart_clips(transcript(STORY), 46, embedder=FlatEncoder(), cancel_event=event)


class TestSelectionHandoff(unittest.TestCase):
    def test_batch_cap_keeps_strong_late_result_with_e5_and_fallback(self):
        lines = [
            (0, 10, "В начале программы посмотрим что сейчас происходит на улице."),
            (10, 20, "На улице сегодня выпал снег и город засыпало целиком."),
        ] + STORY
        cfg = pipeline.JobConfig(src="test.mp4", clip_len=20, ai_count=4, max_clips=1, smart_fill_mode="fill")
        search = smart_cutter.find_smart_clips
        for fail in (True, False):

            def run(*args, fail=fail, **kwargs):
                if fail:
                    raise RuntimeError("offline")
                return search(*args, embedder=FlatEncoder(), **kwargs)

            with (
                patch.object(smart_cutter, "find_smart_clips", side_effect=run),
                patch.object(pipeline, "_release_gpu_memory"),
                patch.object(local_analyze, "cached_energy_curve", return_value=([], -30)),
            ):
                clips, smart = pipeline._find_moment_candidates(
                    transcript(lines), 46, cfg, Path(cfg.src), on_progress=lambda *_: None, log=lambda _: None
                )
            self.assertEqual(smart, not fail)
            self.assertEqual(len(clips), 1)
            self.assertIn("кот", clips[0].text)

    def test_render_uses_selected_track_and_resumes_with_same_explanation(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "source.mp4"
            src.touch()
            track = Path(tmp) / "second.wav"
            track.touch()
            cp = {}
            cfg = pipeline.JobConfig(
                src=str(src),
                mode="local",
                search_engine="fast",
                audio_stream_index=1,
                ai_count=1,
                clip_len=20,
                out_dir=Path(tmp),
            )
            with (
                patch.object(pipeline.splitter, "probe_duration", return_value=71),
                patch.object(pipeline.splitter, "extract_audio_track_for_whisper", return_value=track),
                patch.object(pipeline, "transcribe_words", return_value=transcript(SETUP + STORY + SPONSOR)),
                patch.object(local_analyze, "cached_energy_curve", return_value=([], -30)) as energy,
                patch.object(pipeline, "render_clips", return_value=[]),
            ):
                first = pipeline.run_job(cfg, on_checkpoint=cp.update, work_dir=Path(tmp))
                self.assertEqual(energy.call_args.args[0], track)
                self.assertEqual(cp["segments_plan"][0]["score_scale"], 100)
                self.assertEqual(first.metas[0]["start"], 24.85)
                self.assertIn("Развязка", first.metas[0]["reason"])
                self.assertTrue(first.metas[0]["hook_text"])
                resumed = pipeline.run_job(cfg, checkpoint=cp, work_dir=Path(tmp))
                for field in ("reason", "hook_text", "score", "start", "end"):
                    self.assertEqual(first.metas[0][field], resumed.metas[0][field])
                energy.assert_called_once()

    def test_ai_prefers_higher_score_and_does_not_expand_into_ad(self):
        segments = [dict(start=s, end=e, text=text) for s, e, text in STORY + SPONSOR]
        moments = [{"start": 25, "end": 35, "score": 40}, {"start": 31, "end": 46, "score": 90}]
        with patch.object(ai_assistant, "_post", return_value={"moments": moments}):
            result = ai_assistant.select_moments_with_ai(segments, num_clips=1, min_duration=30)
        (clip,) = result["moments"]
        self.assertEqual(clip["score"], 90)
        self.assertEqual(clip["end"], 46)
