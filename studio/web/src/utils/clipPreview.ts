import type { ClipWord, StudioConfig } from "../types";

export interface PreviewCue {
  start: number;
  end: number;
  words: ClipWord[];
}

// Mirror merge_broken_tokens, group_words and build_karaoke_cues in core/transcriber.py.
// Clip times here are project-relative, including when a cached fragment is playing.
export function subtitleCues(
  source: ClipWord[], start: number, end: number, karaoke: boolean, motion = false
): PreviewCue[] {
  if (motion) {
    const groups: PreviewCue[] = [];
    const tokens = source.filter(w => !w.hidden && w.word.trim() && w.end > start && w.start < end)
      .map(w => ({ ...w, start: Math.max(start,w.start), end: Math.min(end,w.end),
        word: w.censored ? "***" : w.word.trim() })).sort((a,b) => a.start-b.start);
    for (const token of tokens) {
      const group = groups[groups.length-1];
      const prev = group?.words[group.words.length-1];
      if (prev && prev.word.toLowerCase() === token.word.toLowerCase() &&
          token.start-prev.start <= .06 && token.start < prev.end) {
        group.end = prev.end = Math.max(prev.end, token.end);
        continue;
      }
      if (prev) group.end = prev.end = Math.min(prev.end,token.start);
      if (!prev || group.words.length >= 4 || token.start-prev.end > .9 || /[.!?…]$/.test(prev.word) ||
          [...group.words, token].map(w=>w.word).join(" ").length > 26) {
        groups.push({start: token.start, end: token.end, words: [token]});
      } else {
        group.words.push(token);
        group.end = token.end;
      }
    }
    return groups;
  }
  const tokens: ClipWord[] = [];
  for (const token of source) {
    const word = token.word.trim();
    if (!word) continue;
    const prev = tokens[tokens.length - 1];
    if (prev && Boolean(prev.hidden) === Boolean(token.hidden) &&
        (/^[-.]/.test(word) || (/[-.]$/.test(prev.word) && /^\d/.test(word)))) {
      prev.word += word;
      prev.end = token.end;
      prev.censored ||= token.censored;
    } else {
      tokens.push({ ...token, word });
    }
  }
  const visible = tokens.filter(w => !w.hidden && (!karaoke || (w.end > start && w.start < end)));
  for (const token of visible) {
    if (token.censored) token.word = "***";
    if (karaoke) {
      token.start = Math.max(start, token.start);
      token.end = Math.max(token.start + 0.05, Math.min(end, token.end));
    }
  }
  if (karaoke) visible.sort((a, b) => a.start - b.start);
  const groups: ClipWord[][] = [];
  let group: ClipWord[] = [];
  const fits = (words: ClipWord[]) =>
    words.length <= 6 && words.map(w => w.word).join(" ").length <= 32;
  const flush = () => {
    if (!group.length) return;
    const last = groups[groups.length - 1];
    if (karaoke && last && group[0].start - last[0].start < 0.35 && fits([...last, ...group])) {
      last.push(...group);
    } else {
      groups.push(group);
    }
    group = [];
  };
  for (const token of visible) {
    if (group.length) {
      const gap = token.start - group[group.length - 1].end;
      if (karaoke
        ? gap > 0.55 || !fits([...group, token])
        : gap > 0.6 || group.length >= 4 || token.end - group[0].start > 2.8) {
        flush();
      }
    }
    group.push(token);
    if (karaoke && /[.!?…]$/.test(token.word)) flush();
  }
  flush();
  return groups.map((words, index) => {
    const first = Math.max(start, words[0].start);
    const spoken = Math.max(...words.map(w => w.end));
    const next = groups[index + 1]?.[0].start ?? end;
    const until = karaoke
      ? Math.max(first + 0.1, Math.min(next, end, Math.max(first + 1.8, spoken + 0.6)))
      : Math.min(end, words[words.length - 1].end);
    return { start: first, end: until, words };
  }).filter(cue => cue.end > cue.start);
}

// Keep ASS's explicit two-line break and size reduction for oversized words.
export function karaokeLayout(tokens: string[], fontSize: number) {
  const total = tokens.join(" ").length;
  let split = 0;
  let widest = total;
  if (total > 24) {
    for (let i = 1; i < tokens.length; i++) {
      const left = tokens.slice(0, i).join(" ").length;
      const width = Math.max(left, total - left - 1);
      if (width < widest) {
        widest = width;
        split = i;
      }
    }
  }
  return {
    split,
    size: widest > 24 ? Math.max(40, Math.round(fontSize * 24 / widest)) : fontSize,
  };
}

export function overlayBox(
  width: number, height: number, x: number, y: number, scale: number
) {
  // FFmpeg scales down only, keeps the aspect ratio and clamps the whole image inside the frame.
  const factor = Math.min(1, (Math.floor(Math.round(1080 * scale) / 2) * 2) / width, 1920 / height);
  const w = Math.max(2, Math.floor(width * factor / 2) * 2) / 1080;
  const h = Math.max(2, Math.floor(height * factor / 2) * 2) / 1920;
  return {
    left: `${100 * Math.max(w / 2, Math.min(1 - w / 2, x))}%`,
    top: `${100 * Math.max(h / 2, Math.min(1 - h / 2, y))}%`,
    width: `${100 * w}%`,
  };
}

export function webcamBox(
  [x, y, w, h]: StudioConfig["webcam_region"], videoAspect: number, targetAspect: number,
  contain = false
) {
  // Scale the actual crop, then centre it within the target region.
  const sx = videoAspect / targetAspect;
  const scale = (contain ? Math.min : Math.max)(1 / (w * sx), 1 / h);
  return {
    position: "absolute" as const,
    maxWidth: "none",
    width: `${100 * sx * scale}%`,
    height: `${100 * scale}%`,
    left: `${50 - (x + w / 2) * sx * scale * 100}%`,
    top: `${50 - (y + h / 2) * scale * 100}%`,
    clipPath: `inset(${y * 100}% ${(1 - x - w) * 100}% ${(1 - y - h) * 100}% ${x * 100}%)`,
  };
}
