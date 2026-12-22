"""Локальный поиск вирусных моментов: эвристики по тексту, паузам и громкости.

Локальный скоринг сегментов речи и громкости (Word/Segment).
Без внешних API: каждый кандидат получает score и объяснение (parts).
Кривая громкости считается через ffmpeg + numpy; без numpy скоринг
продолжает работать по тексту (звуковые факторы обнуляются).
"""
from __future__ import annotations

import re
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from core import moment_quality, runtime
from core.processor import MAX_MUSIC_CLIP_DURATION, CancelledError
from core.splitter import Segment
from core.transcriber import Word

# --- Лексиконы (RU + EN) -----------------------------------------------------

HOOK_PATTERNS_RU = [
    r"\bпочему\b", r"\bкак\b", r"\bчто если\b", r"\bникогда\b", r"\bвсегда\b",
    r"\bсекрет", r"\bошибк", r"\bникто не\b", r"\bкаждый\b", r"\bглавн",
    r"\bпредставь", r"\bзнаешь", r"\bвыяснил", r"\bоказалось", r"\bправда\b",
    r"\bзапрещ", r"\bбесплатн", r"\bденьг", r"\bмиллион", r"\bтысяч",
    r"\bшок", r"\bсрочно", r"\bвнимание", r"\bстоп\b", r"\bхватит\b",
]
HOOK_PATTERNS_EN = [
    r"\bwhy\b", r"\bhow\b", r"\bwhat if\b", r"\bnever\b", r"\bsecret", r"\bmistake",
    r"\bnobody\b", r"\btruth\b", r"\bwarning\b", r"\binsane", r"\bcrazy\b",
    r"\bactually\b", r"\bhere'?s\b", r"\bstop\b", r"\bmoney\b", r"\bmillion",
]
EMOTION_RU = [
    "страшн", "шок", "безумн", "невероятн", "ужасн", "провал", "провалил", "катастроф",
    "паник", "злил", "ненавиж", "любл", "мечт", "боял", "стыдн", "смешн", "туп",
    "гениальн", "лёгк", "легк", "сложн", "больн", "обидн", "радост", "счастлив",
    "ошибк", "проблем", "кризис", "долг", "банкрот", "богат", "бедн", "потерял",
    "заработал", "вырос", "упал", "провал", "секрет", "обман", "правд", "жесток",
]
EMOTION_EN = [
    "shock", "crazy", "insane", "terrible", "amazing", "incredible", "fail", "failed",
    "disaster", "panic", "hate", "love", "dream", "afraid", "embarrass", "funny",
    "stupid", "genius", "easy", "hard", "painful", "rich", "poor", "lost", "earned",
    "grew", "dropped", "secret", "lie", "truth", "brutal", "mistake",
]
FILLER_START = [
    "и вот", "ну", "вот", "так", "короче", "значит", "эм", "ээ", "как бы", "типа",
    "в общем", "ладно", "окей", "so", "well", "um", "uh", "like", "okay", "yeah",
]
CONTEXT_STARTERS = [
    "потому что", "поэтому", "в итоге", "так вот", "и вот", "вот почему", "вот что",
    "значит", "короче", "это", "этот", "эта", "эти", "такой", "такая", "такое",
    "тогда", "но", "однако", "а", "и", "он", "она", "они", "его", "ее", "ему", "ей",
    "им", "их", "там", "тут", "тоже", "также",
    "because", "so", "this", "that", "these", "those", "it", "they", "them", "he",
    "she", "his", "her", "but", "and", "then", "which", "there",
]
CONTINUATION_END = [
    "потому что", "потому", "так что", "и", "а", "но", "или", "либо", "которые",
    "который", "которая", "которое", "что", "чтобы", "если", "когда", "пока",
    "because", "so", "and", "but", "or", "which", "that", "if", "when", "while",
]
HOOK_STARTERS = ["почему", "как", "что если", "а что", "знаешь", "смотри",
                 "представь", "внимание", "главное", "секрет", "ошибка",
                 "why", "how", "what if", "watch", "imagine", "secret", "mistake"]
AD_STRONG = [
    "промо код", "скидк", "купон",
    "ссылка в описании", "в описании", "по ссылке", "спонсор", "реклама",
    "рекламодател", "наш партнер", "при поддержке",
    "спонсируется", "наш партн", "промо",
    "sponsored", "promo code", "discount", "use code", "link in the description",
    "in the description", "our sponsor", "thanks to our", "our partner",
]
AD_WEAK = [
    "подпишись", "подписывайтесь", "подписывайся", "бесплатн", "попробуй",
    "заказать", "магазин", "сервис", "доставка", "тариф", "бесплатный период",
    "первый месяц", "процент", "экономия", "выгодн", "акция",
    "subscribe", "free trial", "our partners", "check out", "sign up",
    # Нативные интеграции без слов "промокод"/"ссылка": резкий переход
    # ("а ещё", "новинка") плюс чужой продукт, обновление, персонаж, подарки.
    r"\bа еще\b", r"\bновинк", r"\bперсонаж", r"\bподарк", r"\bобновлени",
    r"\bапдейт", r"\bновой игре\b", r"\bдругой игре\b", r"\bновом сервисе\b",
    r"\bдругом сервисе\b", r"\bзацени\b", r"\bupdate\b", r"\bgiveaway\b",
    r"\bnew character\b", r"\bnew game\b",
]
# Запас до первого слова и хвост после последнего: стык клипа не режет речь.
CLIP_LEAD = 0.15
CLIP_TAIL = 0.35
STOPWORDS = set(["и", "в", "во", "не", "что", "он", "на", "я", "с", "со", "как", "а", "то", "все", "она", "так", "его", "но", "да", "ты", "к", "у", "же", "вы", "за", "бы", "по", "только", "ее", "мне", "было", "вот", "от", "меня", "еще", "нет", "о", "из", "ему", "теперь", "когда", "даже", "ну", "вдруг", "ли", "если", "уже", "или", "ни", "быть", "был", "него", "до", "вас", "нибудь", "опять", "уж", "вам", "ведь", "там", "потом", "себя", "ничего", "ей", "может", "они", "тут", "где", "есть", "надо", "ней", "для", "мы", "тебя", "их", "чем", "была", "сам", "чтоб", "без", "будто", "чего", "раз", "тоже", "себе", "под", "будет", "ж", "тогда", "кто", "этот", "того", "потому", "этого", "какой", "совсем", "ним", "здесь", "эту", "сказать", "всех", "никогда", "сегодня", "можно", "при", "наконец", "два", "об", "другой", "хоть", "после", "над", "больше", "тот", "через", "эти", "нас", "про", "всего", "них", "какая", "много", "разве", "три", "эту", "моя", "впрочем", "хорошо", "свою", "этой", "перед", "иногда", "лучше", "чуть", "том", "нельзя", "такой", "им", "более", "всегда", "конечно", "всю", "между", "это", "очень", "мой", "твой", "ваш", "наш", "весь", "это", "как-то", "что-то", "the", "a", "an", "and", "or", "but", "if", "then", "than", "that", "this", "these", "those", "i", "you", "he", "she", "it", "we", "they", "me", "my", "your", "is", "are", "was", "were", "be", "been", "being", "do", "does", "did", "have", "has", "had", "not", "no", "yes", "just", "very", "really", "so", "well", "to", "of", "in", "on", "at", "for", "with", "from", "by", "about", "as", "into", "over", "after", "before", "under", "again", "more", "most", "some"])

_NUM_RE = re.compile(r"\d+[.,]?\d*|%|₽|\$|€|руб|тысяч|миллион|миллиард|процент", re.I)
_SENT_END = re.compile(r"[.!?…]+[\"'»)]*\s*$")
_WORD_RE = re.compile(r"[\w\-']+", re.U)


@dataclass
class Candidate:
    start: float
    end: float
    score: float
    parts: dict
    title: str
    text: str
    hook_text: str = ""

    @property
    def segment(self) -> Segment:
        return Segment(self.start, self.end)


def _norm(text: str) -> str:
    return text.lower().replace("ё", "е")


def _count_patterns(text: str, patterns: list[str]) -> int:
    low = _norm(text)
    return sum(1 for p in patterns if re.search(p, low))


def _has_filler_start(text: str) -> bool:
    low = _norm(text).strip(" «\"'—-")
    return any(low == f or (low.startswith(f) and not low[len(f)].isalpha()) for f in FILLER_START)


def _ad_score(text: str) -> int:
    low = _norm(text)
    return (sum(1 for p in AD_STRONG if re.search(p, low)) * 2
            + sum(1 for p in AD_WEAK if re.search(p, low)))


def detect_ads(sents: list[dict]) -> list[dict]:
    """Спонсорские блоки: подряд идущие фразы с рекламными маркерами."""
    blocks: list[dict] = []
    current: list[int] = []

    def flush() -> None:
        if current and sum(_ad_score(sents[i]["text"]) for i in current) >= 2:
            blocks.append({"start": sents[current[0]]["start"],
                           "end": sents[current[-1]]["end"]})
        current.clear()

    for i, sent in enumerate(sents):
        score = _ad_score(sent["text"])
        if score >= 2 or current and score == 1:
            current.append(i)
        else:
            flush()
    flush()
    return blocks


def _ad_overlap(start: float, end: float, blocks: list[dict]) -> float:
    return sum(max(0.0, min(end, b["end"]) - max(start, b["start"])) for b in blocks)


def _starts_with_context(sent: dict) -> bool:
    words = _norm(sent.get("text") or "").strip(" «\"'—-").split()
    if not words:
        return False
    head = " ".join(words[:2])
    for marker in CONTEXT_STARTERS:
        if " " in marker:
            if head.startswith(marker):
                return True
        elif words[0] == marker:
            return True
    return False


def _ends_with_continuation(sent: dict) -> bool:
    text = _norm(sent.get("text") or "").strip()
    if not text:
        return True
    if text.endswith(("?", "!", "…")):
        return False
    if text.endswith((",", "—", "-", ":", ";", "–")):
        return True
    words = text.rstrip(".,;:").split()
    if not words:
        return True
    if " ".join(words[-2:]) in ("потому что", "так что", "в том что"):
        return True
    return words[-1] in CONTINUATION_END


def build_sentences(words: list[Word]) -> list[dict]:
    """Склеивает слова в предложения по пунктуации и паузам (>0.7 с)."""
    tokens = [{"word": w.text.strip(), "start": w.start, "end": w.end}
              for w in words if w.text.strip()]
    if not tokens:
        return []
    sentences: list[dict] = []
    cur: list[dict] = []

    def flush() -> None:
        if not cur:
            return
        text = " ".join(w["word"] for w in cur)
        text = re.sub(r"\s+([,.!?…:;])", r"\1", text).strip()
        sentences.append({"start": cur[0]["start"], "end": cur[-1]["end"],
                          "text": text, "words": list(cur)})
        cur.clear()

    for w in tokens:
        if cur and w["start"] - cur[-1]["end"] >= 0.7:
            flush()
        cur.append(w)
        if _SENT_END.search(w["word"]) or w["word"].endswith(("?", "!", "…")) or len(" ".join(x["word"] for x in cur)) > 220:
            flush()
    flush()
    return sentences


def snap_to_sentences(start: float, end: float, sents: list[dict],
                      duration: float) -> tuple[float, float]:
    """Границы клипа - только по целым предложениям, с запасом и хвостом.

    Старт - начало предложения, в которое попала граница (или следующего,
    если граница стоит в паузе); конец - конец предложения, в которое попала
    граница (или предыдущего). Лимит длительности сюда не передаётся:
    законченная мысль важнее точной длины клипа.
    """
    if not sents:
        return max(0.0, start), min(duration, end)
    # Нестрогие/строгие неравенства разведены: у смежных предложений конец
    # предыдущего равен началу следующего, и граница не должна тянуть соседа.
    new_start = sents[-1]["start"]
    for s in sents:
        if s["start"] <= start < s["end"]:
            new_start = s["start"]
            break
        if s["start"] > start:
            new_start = s["start"]
            break
    new_end = sents[0]["end"]
    for s in reversed(sents):
        if s["start"] < end <= s["end"]:
            new_end = s["end"]
            break
        if s["end"] < end:
            new_end = s["end"]
            break
    if new_end <= new_start:
        new_end = next(s["end"] for s in sents if s["start"] == new_start)
    return (max(0.0, round(new_start - CLIP_LEAD, 3)),
            min(duration, round(new_end + CLIP_TAIL, 3)))


# --- Кривая громкости ---------------------------------------------------------

_ENERGY_CACHE: dict = {}
_ENERGY_LOCK = threading.Lock()


def energy_curve(media: Path, hop: float = 0.25, ffmpeg: str | None = None, *, cancel_event=None) -> tuple[list[float], float]:
    """Bound memory independently of VOD length. Keep one block of PCM at a time."""
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError("Анализ звука отменён")
    try:
        import numpy as np
    except ImportError:
        return [], -30.0

    from utils.system_check import _find_binary

    binary = ffmpeg or _find_binary("ffmpeg")
    if not binary:
        return [], -30.0
    cmd = [binary, "-nostdin", "-hide_banner", "-v", "error", "-i", str(media),
           "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"]
    size = max(1, int(hop * 16000))
    curve = []
    finished = threading.Event()
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          env=runtime.clean_subprocess_env(),
                          **runtime.subprocess_hidden_kwargs()) as proc:
        def watch():
            deadline = time.monotonic() + 600
            while not finished.wait(.2):
                if time.monotonic() > deadline or (cancel_event is not None and cancel_event.is_set()):
                    runtime.kill_process_tree(proc)
                    return

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        try:
            assert proc.stdout is not None
            while data := proc.stdout.read(size * 2 * 64):
                frames = len(data) // (size * 2)
                if frames:
                    pcm = np.frombuffer(data, dtype="<i2", count=frames * size).astype(np.float32) / 32768
                    power = np.mean(pcm.reshape(frames, size) ** 2, axis=1)
                    curve.extend((10 * np.log10(np.maximum(power, 1e-12))).tolist())
            proc.wait()
        finally:
            finished.set()
            if proc.poll() is None:
                runtime.kill_process_tree(proc)
            watcher.join(timeout=1)
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError("Анализ звука отменён")
    if proc.returncode or not curve:
        return [], -30.0
    return curve, sum(curve) / len(curve)


def cached_energy_curve(media: Path, hop: float = 0.25, *, cancel_event=None) -> tuple[list[float], float]:
    try:
        stat = Path(media).stat()
        key = (str(Path(media).resolve()), stat.st_mtime_ns, stat.st_size, hop)
    except OSError:
        return energy_curve(media, hop, cancel_event=cancel_event)
    with _ENERGY_LOCK:
        hit = _ENERGY_CACHE.get(key)
    if hit is not None:
        return hit
    value = energy_curve(media, hop, cancel_event=cancel_event)
    with _ENERGY_LOCK:
        if len(_ENERGY_CACHE) >= 4:
            _ENERGY_CACHE.clear()
        _ENERGY_CACHE[key] = value
    return value


def _audio_energy_curve(
    media: Path | str,
    duration: float = 0.0,
    step_sec: float = 1.0,
    *, cancel_event=None,
) -> list[float]:
    """Возвращает нормализованную [0..1] покадровую кривую энергии аудио для smart_cutter."""
    if not media:
        return []
    media_path = Path(media)
    if not media_path.is_file():
        return []
    hop = max(0.1, float(step_sec))
    db_curve, _ = cached_energy_curve(media_path, hop=hop, cancel_event=cancel_event)
    return _normalize_energy(db_curve)


def _normalize_energy(db_curve: list[float]) -> list[float]:
    return [max(0.0, min(1.0, (float(db) + 50.0) / 48.0)) for db in db_curve]


def _energy_stats(curve: list[float], mean_db: float, start: float, end: float,
                  hop: float) -> tuple[float, float]:
    if not curve:
        return 0.0, 0.0
    a = max(0, min(int(start / hop), len(curve) - 1))
    b = max(a + 1, min(int(end / hop), len(curve)))
    window = curve[a:b]
    if not window:
        return 0.0, 0.0
    mean = sum(window) / len(window)
    loud = max(0.0, min(1.0, (mean - (mean_db - 6)) / 12.0))
    silence = sum(1 for x in window if x < mean_db - 18) / len(window)
    return float(loud), float(silence)


# --- Скоринг окна --------------------------------------------------------------

def score_window(sents: list[dict], curve: list[float], mean_db: float,
                 hop: float = 0.25) -> tuple[float, dict]:
    """Legacy 0..1 diagnostics for a fixed span. Search ranks alternatives in moment_quality."""
    text = " ".join(s["text"] for s in sents)
    n_words = max(1, sum(len(s["words"]) for s in sents))
    dur = sents[-1]["end"] - sents[0]["start"]
    first = sents[0]["text"]

    hook = 0.0
    if "?" in first:
        hook += 0.30
    if _NUM_RE.search(first):
        hook += 0.18
    if re.search(r"\b(ты|тебя|твой|вы|ваш|твое)\b", _norm(first)):
        hook += 0.16
    hook += min(0.42, _count_patterns(first, HOOK_PATTERNS_RU + HOOK_PATTERNS_EN) * 0.16)
    if _has_filler_start(first):
        hook -= 0.28
    if len(_WORD_RE.findall(first)) > 28:
        hook -= 0.12
    if re.search(r"[.!?…]", first):
        hook += 0.08
    hook = max(0.0, min(1.0, hook))

    speech_rate = n_words / max(1.0, dur)
    if 2.0 <= speech_rate <= 5.0:
        rate_score = 1.0 - abs(speech_rate - 3.2) / 3.2
    else:
        rate_score = max(0.0, 0.5 - abs(speech_rate - 3.2) * 0.25)
    loud, silence = _energy_stats(curve, mean_db, sents[0]["start"], sents[-1]["end"], hop)
    retention = max(0.0, min(1.0, 0.55 * rate_score + 0.25 * loud + 0.20 * (1.0 - min(1.0, silence * 2.2))))

    emo_hits = _count_patterns(text, EMOTION_RU) + _count_patterns(text, EMOTION_EN)
    emotion = min(1.0, (emo_hits / max(1.0, n_words / 100.0)) / 7.0)
    specificity = min(1.0, len(_NUM_RE.findall(text)) / 3.0)

    last = sents[-1]["text"].strip()
    completeness = 0.6
    if re.search(r"[.!?…]$", last):
        completeness = 0.85
    if _ends_with_continuation(sents[-1]):
        completeness -= 0.35
    if last.endswith("?"):
        completeness = .35
    elif re.search(r"\b(вот и все|итог|вывод|запомни)\b", _norm(last)):
        completeness = 1.0
    if len(_WORD_RE.findall(last)) < 3:
        completeness -= 0.3
    completeness = max(0.0, min(1.0, completeness))

    if 22 <= dur <= 45:
        length_fit = 1.0
    elif dur < 22:
        length_fit = max(0.0, (dur - 10) / 12.0)
    else:
        length_fit = max(0.0, 1.0 - (dur - 45) / 30.0)

    tail = _norm(sents[-1]["text"])
    payoff = 0.1 if "?" in tail else 0.85 if "?" in first else 0.45

    score = (0.28 * hook + 0.18 * retention + 0.16 * emotion + 0.08 * specificity
             + 0.12 * completeness + 0.12 * length_fit + 0.06 * payoff)
    parts = {"hook": round(hook, 3), "retention": round(retention, 3),
             "emotion": round(emotion, 3), "specificity": round(specificity, 3),
             "completeness": round(completeness, 3), "length_fit": round(length_fit, 3),
             "payoff": round(payoff, 3)}
    return round(min(1.0, max(0.0, score)), 4), parts


def _keywords(text: str, limit: int = 6) -> list[str]:
    counts: dict = {}
    for w in _WORD_RE.findall(text):
        low = w.lower()
        if len(low) < 4 or low in STOPWORDS or low.isdigit():
            continue
        counts[low] = counts.get(low, 0) + 1
    return [w for w, _ in sorted(counts.items(), key=lambda kv: (-kv[1], -len(kv[0])))[:limit]]


def _title_score(text: str) -> float:
    t = text.strip()
    score = 0.0
    if 25 <= len(t) <= 72:
        score += 2.0
    elif 18 <= len(t) < 25:
        score += 0.8
    elif len(t) < 18:
        score -= 1.5
    if "?" in t:
        score += 1.2
    if _NUM_RE.search(t):
        score += 0.6
    score += min(1.2, 0.4 * _count_patterns(t, HOOK_PATTERNS_RU + HOOK_PATTERNS_EN))
    if _has_filler_start(t):
        score -= 1.0
    if len(_WORD_RE.findall(t)) < 4:
        score -= 1.2
    return score


_HOOK_FILLER_PREFIX_RE = re.compile(
    r"^(?:ну|короче|типа|эээ+|ээ+|эм+|вот|значит|так|в\s+общем|ладно|окей|да|ага|"
    r"и\s+вот\s+поэтому|и\s+вот|а\s+он\s+тогда|а\s+она\s+тогда|короче\s+да|"
    r"а\s+потом|и\s+потом|ну\s+и|так\s+вот|so|well|um+|uh+|like|okay|yeah)\b[\s,.:;-]*",
    re.I,
)


def extract_hook_text_heuristic(text: str, max_words: int = 7, max_chars: int = 44) -> str:
    """Извлекает короткий цепляющий заголовок (3-7 слов) из текста клипа."""
    raw = re.sub(r"\s+", " ", str(text or "")).strip()
    if not raw:
        return ""
    sents = [s.strip() for s in re.split(r"(?<=[.!?…])\s+", raw) if s.strip()]
    if not sents:
        sents = [raw]

    def _score_sent(s: str) -> float:
        sc = 0.0
        if "?" in s:
            sc += 2.0
        if "!" in s:
            sc += 1.0
        if _NUM_RE.search(s):
            sc += 1.2
        sc += _count_patterns(s, HOOK_PATTERNS_RU + HOOK_PATTERNS_EN) * 0.9
        w_cnt = len(s.split())
        if 3 <= w_cnt <= 12:
            sc += 0.6
        if _has_filler_start(s):
            sc -= 0.8
        return sc

    best = max(sents, key=_score_sent)
    cleaned = best
    for _ in range(4):
        nxt = _HOOK_FILLER_PREFIX_RE.sub("", cleaned).strip(" ,.:;—-")
        if nxt == cleaned:
            break
        cleaned = nxt
    if not cleaned:
        cleaned = best
    words = cleaned.split()
    picked: list[str] = []
    for w in words[:max_words]:
        cand = " ".join(picked + [w])
        if len(cand) > max_chars and len(picked) >= 3:
            break
        picked.append(w)
    out = " ".join(picked).strip(" ,;:-")
    if len(out) > max_chars:
        out = out[:max_chars].rsplit(" ", 1)[0].strip(" ,;:-") or out[:max_chars]
    if out:
        out = out[0].upper() + out[1:]
    return out


def _make_title(sents: list[dict]) -> str:
    candidates = [s["text"].strip() for s in sents[:4] if s["text"].strip()]
    best = max(candidates, key=_title_score) if candidates else sents[0]["text"]
    best = re.sub(r"\s+", " ", best).strip(" .,-—")
    if len(best) > 64:
        cut = best[:64]
        if " " in cut:
            cut = cut[:cut.rfind(" ")]
        best = cut + "…"
    return best[:1].upper() + best[1:] if best else "Фрагмент"


# --- Поиск кандидатов -----------------------------------------------------------

_COMMERCIAL = re.compile(
    r"\b(?:спонсор\w*|реклам\w*|купон\w*|промо\w*|получи\w*|купи\w*|новой игре|подпишись|заказать|"
    r"sponsor\w*|promo|buy|subscribe|sign up)\b"
)


def describe_lines(sents: list[dict]) -> list[moment_quality.Line]:
    """Reuse the local lexicons once per line, not once per overlapping window."""
    lines = []
    for sent in sents:
        text = sent["text"]
        tokens = _WORD_RE.findall(_norm(text))
        hook = min(.43, .14 * _count_patterns(text, HOOK_PATTERNS_RU + HOOK_PATTERNS_EN))
        if tokens and (tokens[0] in HOOK_STARTERS or " ".join(tokens[:2]) in HOOK_STARTERS):
            hook += .12
        if _NUM_RE.search(text):
            hook += .08
        emotion = min(.7, .23 * _count_patterns(text, EMOTION_RU + EMOTION_EN))
        lines.append(moment_quality.describe(
            sent, tokens, hook=hook, context=_starts_with_context(sent), unfinished=_ends_with_continuation(sent),
            complete=bool(_SENT_END.search(text)), filler=_has_filler_start(text),
            ad=bool(_COMMERCIAL.search(_norm(text))) and _ad_score(text) >= 3, emotion=emotion,
        ))
    return lines


def padded_edges(lines, i: int, j: int, duration: float) -> tuple[float, float]:
    """Only take handles from actual silence. Adjacent clips share a single cut point."""
    start, end = lines[i].start, lines[j].end
    lead = min(CLIP_LEAD, max(0, start - lines[i - 1].end) / 2) if i else CLIP_LEAD
    tail = min(CLIP_TAIL, max(0, lines[j + 1].start - end) / 2) if j + 1 < len(lines) else CLIP_TAIL
    return max(0.0, round(start - lead, 3)), min(duration, round(end + tail, 3))


def find_local(
    words: list[Word],
    duration: float,
    count: int = 10,
    min_dur: float = 15.0,
    max_dur: float = 60.0,
    target_dur: float = 32.0,
    media: Path | None = None,
    energy: tuple[list[float], float] | None = None,
    log: Callable[[str], None] | None = None,
    cancel_event=None,
    *,
    strict: bool = False,
    music: bool = False,
    music_file: str | None = None,
) -> list[Candidate]:
    """Local search returns sentence edges, with non-overlapping handles for rendering."""
    log = log or (lambda _msg: None)
    music_active = bool(music or str(music_file or "").strip())
    if music_active:
        min_dur = min(float(min_dur), MAX_MUSIC_CLIP_DURATION)
        max_dur = max(min_dur, min(float(max_dur), MAX_MUSIC_CLIP_DURATION))
        target_dur = min(max_dur, max(min_dur, min(float(target_dur), MAX_MUSIC_CLIP_DURATION)))
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError("Поиск моментов отменён")
    sents = build_sentences(words)
    if not sents:
        return []
    if energy is None and media is not None:
        try:
            energy = cached_energy_curve(media, cancel_event=cancel_event)
        except OSError as exc:
            log(f"Нет данных о звуке, продолжаю по тексту: {exc}")
    curve = _normalize_energy(energy[0]) if energy else []
    lines = describe_lines(sents)
    limit = count if count > 0 else 999
    windows, total = moment_quality.shortlist(
        lines, curve, .25, min_dur, max_dur, target_dur, max(400, limit * 8), cancel_event=cancel_event,
    )
    picked = moment_quality.choose(windows, lines, limit, floor=42, fill=not strict, cancel_event=cancel_event)
    out = []
    for window in picked:
        i, j = window.i, window.j
        text = " ".join(line.text for line in lines[i:j + 1])
        c_start = round(lines[i].start, 3)
        c_end = round(lines[j].end, 3)
        render_bounds = padded_edges(lines, i, j, duration)
        if music_active:
            music_limit = MAX_MUSIC_CLIP_DURATION
            if c_end - c_start > music_limit + 1e-6:
                c_end = round(c_start + music_limit, 3)
            b_start, b_end = render_bounds
            if b_end - b_start > music_limit + 1e-6:
                render_bounds = (b_start, round(b_start + music_limit, 3))
        parts = {**window.parts, "engine": "fast", "render_bounds": render_bounds}
        # Keep fixed-window diagnostics available to callers of the old API.
        _, legacy = score_window(sents[i:j + 1], *(energy or ([], -30.0)))
        parts = {**legacy, **parts}
        out.append(Candidate(c_start, c_end, round(window.score, 2),
                             parts, _make_title(sents[i:j + 1]), text, extract_hook_text_heuristic(text)))
    log(f"Локальный скоринг: {len(out)} кандидат(ов) из {total} окон")
    return out
