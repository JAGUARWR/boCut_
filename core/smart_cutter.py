"""Умная нарезка по смыслу и хукам (Multilingual-E5 ONNX + аудио-арка)."""
from __future__ import annotations

import logging
import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

import numpy as np

from core import local_analyze, moment_quality
from core.e5_worker import E5TimeoutError, E5WorkerClient
from core.processor import MAX_MUSIC_CLIP_DURATION
from core.runtime import CancelledError

_logger = logging.getLogger("core.smart_cutter")

# Ограничения, чтобы E5 не уходил в минуты на длинных VOD.
MAX_E5_CANDIDATES = 400
E5_TIMEOUT_SEC = 180.0
E5_BATCH_SIZE = 32

_FILLER_START_RE = re.compile(
    r"^(?:ну|ээ+|мм+|аа+|типа|короче|блин|вот|значит|слушай|это\s+самое)\b",
    re.IGNORECASE,
)
_CONTINUATION_START_RE = re.compile(
    r"^(?:и\s+поэтому|а\s+вот\s+это|так\s+что|потому\s+что|но\s+всё\s+равно|и\s+тут|и\s+тогда)\b",
    re.IGNORECASE,
)
HOOK_QUERIES = [
    "интригующее начало, неожиданный факт, провокационный вопрос, начало смешной истории, шок, важный секрет",
    "unexpected confession, shocking twist, funny story setup, intriguing question, dramatic reveal",
]

POSITIVE_STREAM_QUERIES = [
    "смешная история, прикол, яркая реакция, конфликт, спор, драма, жёсткий провал или победа",
    "hilarious reaction, heated argument, epic fail, clutch moment, funny story",
]

POSITIVE_VIDEO_QUERIES = [
    "сильная мысль, полезный совет, интересная история, спор, неожиданный вывод, ключевой инсайт",
    "key insight, compelling story, sharp debate, practical advice, surprising conclusion",
]

WATER_NEGATIVE_QUERIES = [
    "приветствие зрителей и чата, чтение донатов, подписки, проверка микрофона, техническая пауза, молчание, прощание",
    "stream intro, reading donations, mic check, technical pause, silence, goodbye everyone",
]


class EmbedderProto(Protocol):
    def encode(
        self,
        texts: list[str],
        *,
        prefix: str = "passage: ",
        batch_size: int = 32,
        cancel_event=None,
        on_batch: Callable[[int, int], None] | None = None,
    ) -> np.ndarray:
        ...

    def close(self) -> None:
        ...


@dataclass
class Utterance:
    start: float
    end: float
    text: str
    ends_sentence: bool


def build_utterances(words: list) -> list[Utterance]:
    """Собирает слова Whisper в чистые законченные реплики по пунктуации и паузам."""
    if not words:
        return []

    utterances: list[Utterance] = []
    cur_words: list = []

    def _flush(ends_sent: bool) -> None:
        if not cur_words:
            return
        text = " ".join(str(getattr(w, "text", "")).strip() for w in cur_words).strip()
        if text:
            utterances.append(
                Utterance(
                    start=float(cur_words[0].start),
                    end=float(cur_words[-1].end),
                    text=text,
                    ends_sentence=ends_sent,
                )
            )
        cur_words.clear()

    for idx, w in enumerate(words):
        txt = str(getattr(w, "text", "")).strip()
        if not txt:
            continue
        if cur_words:
            gap = float(w.start) - float(cur_words[-1].end)
            dur = float(w.end) - float(cur_words[0].start)
            if gap >= 0.7 or dur > 14.0 or len(cur_words) >= 30:
                prev_txt = str(getattr(cur_words[-1], "text", "")).strip()
                _flush(prev_txt.endswith((".", "!", "?")))
        cur_words.append(w)
        if local_analyze._SENT_END.search(txt):
            _flush(True)
        elif idx == len(words) - 1:
            _flush(txt.endswith((".", "!", "?")))

    if cur_words:
        last_txt = str(getattr(cur_words[-1], "text", "")).strip()
        _flush(last_txt.endswith((".", "!", "?")))
    return utterances


def detect_topic_boundaries(
    utterances: list[Utterance],
    embeddings: np.ndarray,
) -> set[int]:
    """Определяет индексы реплик, на которых начинается новая тема/история."""
    n = len(utterances)
    boundaries: set[int] = {0}
    if n <= 2 or embeddings.shape[0] != n:
        return boundaries

    sims: list[tuple[int, float]] = []
    for i in range(1, n):
        gap = utterances[i].start - utterances[i - 1].end
        if gap >= 1.2:
            boundaries.add(i)
        w_left = embeddings[max(0, i - 3) : i].mean(axis=0)
        w_right = embeddings[i : min(n, i + 3)].mean(axis=0)
        nl = float(np.linalg.norm(w_left))
        nr = float(np.linalg.norm(w_right))
        sim = float(np.dot(w_left, w_right) / max(1e-9, nl * nr))
        sims.append((i, sim))

    if sims:
        vals = np.array([s for _, s in sims], dtype=np.float32)
        thresh = min(0.76, float(vals.mean() - 0.5 * vals.std()))
        for idx, (pos, sim) in enumerate(sims):
            gap = utterances[pos].start - utterances[pos - 1].end
            is_local_min = (
                (idx == 0 or sim <= sims[idx - 1][1])
                and (idx == len(sims) - 1 or sim <= sims[idx + 1][1])
            )
            if (is_local_min and sim <= thresh) or (gap >= 0.45 and sim <= thresh + 0.04):
                boundaries.add(pos)

    return boundaries


def extract_hook_text(
    clip_text: str,
    embedder: EmbedderProto | None = None,
    *,
    max_words: int = 7,
    max_chars: int = 44,
    cancel_event=None,
) -> str:
    """Извлекает короткий цепляющий заголовок (3-7 слов, до ~44 симв.) из текста клипа."""
    raw = re.sub(r"\s+", " ", str(clip_text or "")).strip()
    if not raw:
        return ""
    sents = [s.strip() for s in re.split(r"(?<=[.!?…])\s+", raw) if s.strip()]
    if not sents:
        return local_analyze.extract_hook_text_heuristic(raw, max_words=max_words, max_chars=max_chars)
    if embedder is not None and len(sents) > 1:
        try:
            s_vecs = embedder.encode(sents, prefix="passage: ", cancel_event=cancel_event)
            h_anc = embedder.encode(HOOK_QUERIES, prefix="query: ", cancel_event=cancel_event)
            best_idx = 0
            best_sc = -1e9
            for idx, s in enumerate(sents):
                sim = _cos_max(s_vecs[idx], h_anc)
                bonus = 0.15 if "?" in s else 0.0
                bonus += 0.08 if "!" in s else 0.0
                bonus += 0.10 if re.search(r"\d+", s) else 0.0
                pen = _hook_penalty_and_bonus(s)
                sc = sim + bonus + pen * 0.4
                if sc > best_sc:
                    best_sc = sc
                    best_idx = idx
            return local_analyze.extract_hook_text_heuristic(
                sents[best_idx], max_words=max_words, max_chars=max_chars
            )
        except CancelledError:
            raise
        except Exception:
            pass
    return local_analyze.extract_hook_text_heuristic(raw, max_words=max_words, max_chars=max_chars)


def _clean_word_tokens(text: str) -> list[str]:
    return [t.strip(".,!?;:\"'«»()[]") for t in text.lower().split() if t.strip(".,!?;:\"'«»()[]")]


def _hook_penalty_and_bonus(hook_text: str) -> float:
    score = 0.0
    low = hook_text.strip().lower()
    if "?" in hook_text:
        score += 0.18
    if "!" in hook_text:
        score += 0.08
    if _CONTINUATION_START_RE.search(low):
        score -= 0.45
    tokens = _clean_word_tokens(low)
    if tokens and _FILLER_START_RE.match(tokens[0]) and len(tokens) <= 4:
        score -= 0.35
    elif len(tokens) >= 2 and _FILLER_START_RE.match(tokens[0]) and _FILLER_START_RE.match(tokens[1]):
        score -= 0.30
    return score


def _cos_max(vec: np.ndarray, anchors: np.ndarray) -> float:
    if anchors.shape[0] == 0:
        return 0.0
    sims = anchors @ vec
    return float(np.max(sims))


def find_smart_clips(
    words: list,
    duration: float,
    *,
    count: int = 5,
    min_len: float = 20.0,
    max_len: float = 65.0,
    target_len: float | None = None,
    source_mode: str = "video",
    smart_fill_mode: str = "strict",
    min_score: float = 42.0,
    media=None,
    embedder: EmbedderProto | None = None,
    log: Callable[[str], None] | None = None,
    progress: Callable[[float], None] | None = None,
    cancel_event=None,
    e5_timeout: float = E5_TIMEOUT_SEC,
    music: bool = False,
    music_file: str | None = None,
) -> list[local_analyze.Candidate]:
    """Умный отбор клипов: смысл, хук начала, аудио-арка, чистые границы и центрированная дедупликация."""
    log = log or (lambda _m: None)
    report = progress or (lambda _f: None)
    music_active = bool(music or str(music_file or "").strip())
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError("Умный поиск отменён пользователем")
    utterances = build_utterances(words)
    if not utterances or count <= 0:
        return []
    report(0.0)

    started = time.monotonic()
    deadline = started + max(0.0, float(e5_timeout))

    def _check_deadline() -> None:
        if time.monotonic() > deadline:
            raise E5TimeoutError(f"E5 не уложился в {e5_timeout:.0f} с")

    client: E5WorkerClient | None = None
    if embedder is None:
        from core import models_manager

        # Никаких скрытых скачиваний с HuggingFace на этапе нарезки: если модели
        # нет, честно уходим в быстрый фолбэк (модель ставится в Настройках).
        if not models_manager.is_e5_installed():
            raise RuntimeError("Модель E5 не установлена (скачайте её в Настройках)")
        resolved = models_manager.resolve_e5_paths()
        if resolved is None:
            raise RuntimeError("Файлы модели E5 не найдены")
        onnx_p, tok_p = resolved
        log("[50%] Старт E5-воркера (CPU, 4 потока)…")
        client = E5WorkerClient(
            onnx_p,
            tok_p,
            batch_size=E5_BATCH_SIZE,
            max_length=192,
            log=log,
            cancel_event=cancel_event,
            deadline=deadline,
        )
        try:
            client.start()
        except BaseException:
            client.close()
            client = None
            raise

    def _encode(
        texts: list[str],
        prefix: str,
        phase_start: float,
        phase_end: float,
        *,
        name: str,
        kind: str = "passage",
    ) -> np.ndarray:
        def _on_batch(done: int, total: int) -> None:
            _check_deadline()
            total_safe = max(1, total)
            frac = phase_start + (phase_end - phase_start) * (done / total_safe)
            report(frac)
            if done == 1 or done == total_safe or done % 5 == 0:
                pct = 51 + int(round(8 * max(0.0, min(1.0, frac))))
                log(f"[{pct}%] E5: батч {done}/{total_safe}")

        if client is not None:
            return client.encode(
                texts,
                name=name,
                prefix=prefix,
                batch_size=E5_BATCH_SIZE,
                kind=kind,
                on_batch=_on_batch,
            )
        return embedder.encode(
            texts,
            prefix=prefix,
            batch_size=E5_BATCH_SIZE,
            cancel_event=cancel_event,
            on_batch=_on_batch,
        )

    try:
        utt_texts = [u.text for u in utterances]
        log(f"Анализ моментов E5: {len(utterances)} реплик, батч {E5_BATCH_SIZE}")
        utt_vecs = _encode(utt_texts, "passage: ", 0.0, 0.45, name="utterances")
        topic_bounds = detect_topic_boundaries(utterances, utt_vecs)

        pos_queries = POSITIVE_STREAM_QUERIES if source_mode in ("stream", "stream_vod") else POSITIVE_VIDEO_QUERIES
        hook_anc = _encode(HOOK_QUERIES, "query: ", 0.45, 0.47, name="hook_queries", kind="query")
        pos_anc = _encode(pos_queries, "query: ", 0.47, 0.49, name="positive_queries", kind="query")
        neg_anc = _encode(WATER_NEGATIVE_QUERIES, "query: ", 0.49, 0.50, name="negative_queries", kind="query")

        # Опциональная аудио-энергия для оценки эмоциональной арки
        energy_curve: list[float] | None = None
        if media is not None:
            log("Анализ моментов E5: считаю аудио-энергию…")
            try:
                options = {"cancel_event": cancel_event} if cancel_event is not None else {}
                energy_curve = local_analyze._audio_energy_curve(media, duration, step_sec=1.0, **options)
            except (CancelledError, AttributeError, NameError, TypeError):
                raise
            except Exception as exc:
                _logger.warning("Ошибка расчёта аудио-энергии в умном нарезчике: %s", exc)
                log(f"Предупреждение: не удалось рассчитать аудио-энергию ({exc})")
                energy_curve = None

        if music_active:
            eff_min = min(max(3.0, float(min_len)), MAX_MUSIC_CLIP_DURATION)
            eff_max = min(max(eff_min, float(max_len)), MAX_MUSIC_CLIP_DURATION)
            target = min(eff_max, max(eff_min, target_len or (eff_min + eff_max) / 2))
        else:
            eff_min = max(3.0, float(min_len))
            eff_max = max(eff_min, float(max_len))
            target = min(eff_max, max(eff_min, target_len or (eff_min + eff_max) / 2))
        sents = [{"start": u.start, "end": u.end, "text": u.text} for u in utterances]
        lines = local_analyze.describe_lines(sents)
        # Compare *relative* affinity to positive vs background anchors. E5 raw
        # cosines can all be high, even when no part stands out from this VOD.
        strengths = (utt_vecs @ pos_anc.T).max(axis=1) - (utt_vecs @ neg_anc.T).max(axis=1)
        baseline = float(np.median(strengths))
        for line, margin in zip(lines, strengths):
            line.semantic = moment_quality.unit((float(margin) - baseline) * 9)
        windows, total = moment_quality.shortlist(
            lines, energy_curve, 1.0, eff_min, eff_max, target, MAX_E5_CANDIDATES,
            topics=topic_bounds, cancel_event=cancel_event,
        )
        if total > len(windows):
            log(f"Анализ моментов E5: окон {total} → {len(windows)} (ограничение для длинного видео)")
        if not windows:
            report(1.0)
            return []

        def passage(w: moment_quality.Window) -> str:
            # E5 has a token limit. Include the conclusion even for long talking-head clips.
            text = " ".join(utt_texts[w.i:w.j + 1])
            return text if len(text) <= 460 else text[:230] + " … " + text[-225:]

        texts = [passage(w) for w in windows]
        cand_vecs = _encode(texts, "passage: ", 0.50, 0.86, name="candidates")
        hooks = []
        for w in windows:
            first = utterances[w.i]
            extra = w.i < w.j and first.end - first.start < 2.5
            hooks.append(first.text + " " + utt_texts[w.i + 1] if extra else first.text)
        unique = list(dict.fromkeys(hooks))
        hook_vecs = _encode(unique, "passage: ", .86, .98, name="hooks")
        hook_by_text = dict(zip(unique, hook_vecs))
        _check_deadline()

        for idx, w in enumerate(windows):
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledError("Умный поиск отменён пользователем")
            vec = cand_vecs[idx]
            opening = hook_by_text[hooks[idx]]
            margin = _cos_max(vec, pos_anc) - _cos_max(vec, neg_anc)
            hook_margin = _cos_max(opening, hook_anc) - _cos_max(opening, neg_anc)
            # Saturate large differences, so one semantic match cannot rescue an
            # unfinished clip. Keep textual quality when all embeddings collapse.
            semantic = math.tanh(9 * (.7 * margin + .3 * (margin - baseline)))
            hook = math.tanh(8 * hook_margin)
            w.score = round(min(100.0, max(0.0, .85 * w.score + 6 + 13 * semantic + 7 * hook)), 2)
            w.parts.update(engine="e5_smart", semantic_margin=round(margin, 4), hook_margin=round(hook_margin, 4))
            if semantic > .5 and w.parts["reason"] in ("Связная речь", "Фрагмент речи"):
                w.parts["reason"] = "Смысловой акцент · " + w.parts["reason"].lower()

        # Remove the speaker background; a constant embedding has no dedup information.
        centered = cand_vecs - utt_vecs.mean(axis=0)
        norms = np.linalg.norm(centered, axis=1, keepdims=True)
        centered = np.divide(centered, norms, out=np.zeros_like(centered), where=norms > 1e-6)
        fill = str(smart_fill_mode).strip().lower() == "fill"
        picked = moment_quality.choose(windows, lines, count, vectors=centered, floor=float(min_score),
                                       fill=fill, cancel_event=cancel_event)
        selected = []
        for w in picked:
            i, j = w.i, w.j
            start, end = local_analyze.padded_edges(lines, i, j, duration)
            if music_active and end - start > MAX_MUSIC_CLIP_DURATION + 1e-6:
                end = round(start + MAX_MUSIC_CLIP_DURATION, 3)
            if end <= start:
                continue
            full = " ".join(utt_texts[i:j + 1])
            selected.append(local_analyze.Candidate(
                start=start, end=end, score=w.score, parts=w.parts, title=local_analyze._make_title(sents[i:j + 1]),
                text=full, hook_text=local_analyze.extract_hook_text_heuristic(full),
            ))
        selected.sort(key=lambda c: c.start)
        label = "добор до лимита" if fill else "только сильные"
        log(f"Умный поиск ({label}): отобрано {len(selected)} из {len(windows)} моментов")
        log(f"[60%] E5 завершён: выбрано {len(selected)} моментов за {time.monotonic() - started:.1f} с")
        report(1.0)
        return selected
    finally:
        if client is not None:
            client.close()
