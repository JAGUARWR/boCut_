"""Умная нарезка по смыслу и хукам (Multilingual-E5 ONNX + аудио-арка)."""
from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

import numpy as np

from core import local_analyze, splitter
from core.e5_worker import E5TimeoutError, E5WorkerClient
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
_INCOMPLETE_END_WORDS = frozenset({
    "и", "но", "а", "что", "чтобы", "потому", "который", "которая",
    "которое", "которые", "если", "когда", "или", "либо", "хотя", "ведь",
    "для", "про", "без", "при", "на", "в", "к", "с", "у", "о", "об",
})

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
            if gap >= 0.7 or dur >= 14.0 or len(cur_words) >= 30:
                prev_txt = str(getattr(cur_words[-1], "text", "")).strip()
                _flush(prev_txt.endswith((".", "!", "?")))
        cur_words.append(w)
        if txt.endswith((".", "!", "?")):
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


def _expand_story_bounds(
    utterances: list[Utterance],
    i: int,
    j: int,
    topic_bounds: set[int],
    eff_min: float,
    eff_max: float,
) -> tuple[int, int]:
    """Расширяет окно назад до начала темы/паузы >=0.45с и вперёд до конца предложения."""
    n = len(utterances)
    bi, bj = i, j
    while bi > 0 and bi not in topic_bounds:
        gap = utterances[bi].start - utterances[bi - 1].end
        if gap >= 0.45:
            break
        if utterances[bj].end - utterances[bi - 1].start > eff_max:
            break
        bi -= 1
    while bj < n - 1 and not utterances[bj].ends_sentence:
        if (bj + 1) in topic_bounds:
            break
        if utterances[bj + 1].end - utterances[bi].start > eff_max:
            break
        bj += 1
    if utterances[bj].end - utterances[bi].start < eff_min:
        return i, j
    return bi, bj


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


def _ending_score(last_utt: Utterance, next_gap: float) -> float:
    score = 0.4
    if last_utt.ends_sentence or last_utt.text.rstrip().endswith((".", "!", "?")):
        score += 0.45
    if next_gap >= 0.4:
        score += 0.15
    tokens = _clean_word_tokens(last_utt.text)
    if tokens and tokens[-1] in _INCOMPLETE_END_WORDS and not last_utt.ends_sentence:
        score -= 0.55
    return max(0.0, min(1.0, score))


def _cos_max(vec: np.ndarray, anchors: np.ndarray) -> float:
    if anchors.shape[0] == 0:
        return 0.0
    sims = anchors @ vec
    return float(np.max(sims))


def _make_clip_title(utterances: list[Utterance], i: int, j: int) -> str:
    joined = " ".join(u.text for u in utterances[i : j + 1]).strip()
    if len(joined) <= 58:
        return joined or f"Момент {i + 1}"
    return joined[:55].rstrip() + "…"


def find_smart_clips(
    words: list,
    duration: float,
    *,
    count: int = 5,
    min_len: float = 20.0,
    max_len: float = 65.0,
    source_mode: str = "video",
    smart_fill_mode: str = "strict",
    min_score: float = 42.0,
    media=None,
    embedder: EmbedderProto | None = None,
    log: Callable[[str], None] | None = None,
    progress: Callable[[float], None] | None = None,
    cancel_event=None,
    e5_timeout: float = E5_TIMEOUT_SEC,
) -> list[local_analyze.Candidate]:
    """Умный отбор клипов: смысл, хук начала, аудио-арка, чистые границы и центрированная дедупликация."""
    log = log or (lambda _m: None)
    report = progress or (lambda _f: None)
    utterances = build_utterances(words)
    if not utterances:
        return []
    report(0.0)

    started = time.monotonic()
    deadline = started + max(0.0, float(e5_timeout))

    def _check_deadline() -> None:
        if time.monotonic() > deadline:
            raise E5TimeoutError(f"E5 не уложился в {e5_timeout:.0f} с")

    client: E5WorkerClient | None = None
    owns_embedder = embedder is None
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
                energy_curve = local_analyze._audio_energy_curve(media, duration, step_sec=1.0)
            except (AttributeError, NameError, TypeError):
                raise
            except Exception as exc:
                _logger.warning("Ошибка расчёта аудио-энергии в умном нарезчике: %s", exc)
                log(f"Предупреждение: не удалось рассчитать аудио-энергию ({exc})")
                energy_curve = None

        n = len(utterances)
        raw_spans: list[tuple[int, int]] = []
        eff_min = max(12.0, float(min_len))
        eff_max = max(eff_min + 10.0, float(max_len))

        for i in range(n):
            # Старт стараемся ставить на границе темы или конце предыдущего предложения
            is_clean_start = (i in topic_bounds) or (i == 0) or utterances[i - 1].ends_sentence
            if not is_clean_start:
                continue
            for j in range(i, n):
                span_dur = utterances[j].end - utterances[i].start
                if span_dur < eff_min:
                    continue
                if span_dur > eff_max:
                    break
                if utterances[j].ends_sentence or ((j + 1) in topic_bounds) or (j == n - 1):
                    raw_spans.append((i, j))

        if not raw_spans:
            # Фолбэк: любые окна по репликам внутри [eff_min, eff_max]
            for i in range(n):
                for j in range(i, n):
                    span_dur = utterances[j].end - utterances[i].start
                    if span_dur >= eff_min * 0.7 and span_dur <= eff_max:
                        raw_spans.append((i, j))
                        break

        if not raw_spans:
            return []

        total_spans = len(raw_spans)
        if total_spans > MAX_E5_CANDIDATES:
            step = total_spans / float(MAX_E5_CANDIDATES)
            raw_spans = [raw_spans[int(i * step)] for i in range(MAX_E5_CANDIDATES)]
            log(
                f"Анализ моментов E5: окон {total_spans} → {len(raw_spans)} "
                f"(ограничение для длинного видео)"
            )

        # Оптимизация: батчевое кодирование кандидатов (текст + первые 1-2 реплики как хук)
        cand_texts = [" ".join(u.text for u in utterances[i : j + 1]) for i, j in raw_spans]
        hook_texts = [" ".join(u.text for u in utterances[i : min(j + 1, i + 2)]) for i, j in raw_spans]
        cand_vecs = _encode(cand_texts, "passage: ", 0.50, 0.85, name="candidates")
        hook_vecs = _encode(hook_texts, "passage: ", 0.85, 0.98, name="hooks")
        _check_deadline()
        report(1.0)

        scored: list[tuple[float, int, int, np.ndarray]] = []
        for idx, (i, j) in enumerate(raw_spans):
            if cancel_event is not None and cancel_event.is_set():
                raise CancelledError("Умный поиск отменён пользователем")
            # Если начало слабое (слова-паразиты/обрыв), пробуем сдвинуть старт на 1 реплику
            best_i = i
            h_vec = hook_vecs[idx]
            h_txt = hook_texts[idx]
            h_pen = _hook_penalty_and_bonus(h_txt)
            if h_pen < -0.20 and i + 1 <= j and (utterances[j].end - utterances[i + 1].start) >= eff_min:
                shifted_h_txt = " ".join(u.text for u in utterances[i + 1 : min(j + 1, i + 3)])
                if _hook_penalty_and_bonus(shifted_h_txt) > h_pen:
                    best_i = i + 1
                    h_txt = shifted_h_txt
                    h_pen = _hook_penalty_and_bonus(h_txt)
                    h_vec = utt_vecs[best_i]

            c_vec = cand_vecs[idx]
            # 1. Хук (~30%)
            hook_sim = _cos_max(h_vec, hook_anc)
            hook_water = _cos_max(h_vec, neg_anc)
            hook_score = max(0.0, min(1.0, (hook_sim - 0.55) * 2.2 + h_pen - max(0.0, hook_water - 0.72) * 1.5))

            # 2. Смысл и анти-вода (~35%)
            pos_sim = _cos_max(c_vec, pos_anc)
            neg_sim = _cos_max(c_vec, neg_anc)
            sem_score = max(0.0, min(1.0, (pos_sim - 0.58) * 2.4 - max(0.0, neg_sim - 0.72) * 2.8))

            # 3. Аудио-арка / кульминация (~20%)
            t0, t1 = utterances[best_i].start, utterances[j].end
            if energy_curve:
                s_idx = max(0, min(len(energy_curve) - 1, int(t0)))
                e_idx = max(s_idx + 1, min(len(energy_curve), int(t1) + 1))
                slice_e = energy_curve[s_idx:e_idx]
                peak_e = max(slice_e) if slice_e else 0.0
                mean_e = sum(slice_e) / max(1, len(slice_e))
                mid = max(1, len(slice_e) // 2)
                first_half = sum(slice_e[:mid]) / mid
                second_half = sum(slice_e[mid:]) / max(1, len(slice_e) - mid)
                arc_bonus = 0.25 if second_half > first_half * 1.08 else 0.0
                audio_score = max(0.0, min(1.0, peak_e * 0.65 + (peak_e - mean_e) * 0.5 + arc_bonus))
            else:
                # Текстовый прокси эмоциональной динамики (восклицания/вопросы и плотность речи)
                full_t = cand_texts[idx]
                ex_cnt = full_t.count("!") + full_t.count("?")
                audio_score = min(1.0, 0.35 + ex_cnt * 0.15)

            # 4. Завершённость концовки (~15%)
            next_gap = (utterances[j + 1].start - utterances[j].end) if (j + 1 < n) else 1.5
            end_score = _ending_score(utterances[j], next_gap)

            total_01 = 0.30 * hook_score + 0.35 * sem_score + 0.20 * audio_score + 0.15 * end_score
            # Бонус за законченную арку: завязка/вопрос + кульминация/вывод
            if ("?" in h_txt or hook_score >= 0.50) and sem_score >= 0.45 and (audio_score >= 0.50 or end_score >= 0.65):
                total_01 = min(1.0, total_01 + 0.06)
            # Лёгкий бонус за старт ровно на границе смены темы
            if best_i in topic_bounds:
                total_01 = min(1.0, total_01 + 0.05)

            scored.append((round(total_01 * 100.0, 2), best_i, j, c_vec))

        scored.sort(key=lambda item: item[0], reverse=True)

        # Центрирование эмбеддингов для дедупликации (убирает общий фон одного спикера)
        mean_vec = utt_vecs.mean(axis=0) if utt_vecs.shape[0] > 0 else np.zeros(1, dtype=np.float32)

        def _center_norm(v: np.ndarray) -> np.ndarray:
            if v.shape != mean_vec.shape:
                return v
            c = v - mean_vec
            norm = float(np.linalg.norm(c))
            return (c / norm).astype(np.float32) if norm > 1e-9 else v

        fill_mode = str(smart_fill_mode or "strict").strip().lower()
        if fill_mode not in ("strict", "fill"):
            fill_mode = "strict"

        selected: list[local_analyze.Candidate] = []
        selected_vecs: list[np.ndarray] = []

        def _run_pass(score_floor: float, min_gap: float, dedup_thresh: float) -> None:
            for score_100, i, j, c_vec in scored:
                if len(selected) >= count:
                    break
                if score_100 < score_floor:
                    continue
                ei, ej = _expand_story_bounds(utterances, i, j, topic_bounds, eff_min, eff_max)
                start_sec = max(0.0, utterances[ei].start - 0.15)
                end_sec = min(duration, utterances[ej].end + 0.25)
                if end_sec - start_sec < 8.0:
                    continue

                # Запрет пересечения по времени
                overlaps = any(
                    not (end_sec + min_gap <= c.start or start_sec >= c.end + min_gap)
                    for c in selected
                )
                if overlaps:
                    continue

                # Центрированная семантическая дедупликация (0.86)
                c_centered = _center_norm(c_vec)
                too_similar = any(float(np.dot(c_centered, sv)) > dedup_thresh for sv in selected_vecs)
                if too_similar:
                    continue

                seg = splitter.Segment(round(start_sec, 3), round(end_sec, 3))
                title = _make_clip_title(utterances, ei, ej)
                full_text = " ".join(u.text for u in utterances[ei : ej + 1]).strip()
                hook_txt = extract_hook_text(full_text, embedder=embedder, cancel_event=cancel_event)
                selected.append(
                    local_analyze.Candidate(
                        start=seg.start,
                        end=seg.end,
                        score=score_100,
                        parts={"engine": "e5_smart"},
                        title=title,
                        text=full_text,
                        hook_text=hook_txt,
                    )
                )
                selected_vecs.append(c_centered)

        # Проход 1: строгий отбор только сильных моментов
        _run_pass(score_floor=float(min_score), min_gap=0.0, dedup_thresh=0.86)

        if fill_mode == "strict":
            # Гарантируем хотя бы 1 лучший момент, если ни один не перешёл порог
            if not selected and scored:
                _run_pass(score_floor=0.0, min_gap=0.0, dedup_thresh=0.86)
                del selected[1:]
            log(
                f"Умный поиск (только сильные): отобрано {len(selected)} из {len(scored)} моментов "
                f"(лимит: {count} — остальные отсеяны как слабые)"
            )
        else:
            if len(selected) < count:
                _run_pass(score_floor=0.0, min_gap=0.0, dedup_thresh=0.90)
            if len(selected) < count:
                _run_pass(score_floor=0.0, min_gap=0.0, dedup_thresh=1.01)
            log(f"Умный поиск (добор до лимита): отобрано {len(selected)} из {len(scored)} моментов")

        selected.sort(key=lambda c: c.start)
        log(
            f"[60%] E5 завершён: выбрано {len(selected)} моментов за "
            f"{time.monotonic() - started:.1f} с"
        )
        return selected
    finally:
        if client is not None:
            client.close()
        if owns_embedder and embedder is not None:
            embedder.close()
