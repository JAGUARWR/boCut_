import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  Check,
  Eye,
  EyeOff,
  Loader2,
  Pause,
  Pencil,
  Play,
  Plus,
  RefreshCw,
  VolumeX,
  X,
} from "lucide-react";
import { api } from "../api";
import type { Clip, ClipWord, StudioConfig } from "../types";
import { isProfaneRu } from "../utils/profanity";

interface Props {
  clipId: string | null;
  globalConfig: StudioConfig;
  onClose: () => void;
  onSaved: (clip: Clip, rerendering: boolean) => void;
}

function fmtMmSsDec(seconds: number): string {
  const s = Math.max(0, seconds);
  const mins = Math.floor(s / 60);
  const rem = s - mins * 60;
  return `${String(mins).padStart(2, "0")}:${rem.toFixed(1).padStart(4, "0")}`;
}

function parseMmSsDec(raw: string): number | null {
  const clean = raw.trim().replace(",", ".");
  if (!clean) return null;
  if (clean.includes(":")) {
    const parts = clean.split(":");
    if (parts.length !== 2) return null;
    const m = Number(parts[0]);
    const sec = Number(parts[1]);
    if (!Number.isFinite(m) || !Number.isFinite(sec) || m < 0 || sec < 0 || sec >= 60) return null;
    return Number((m * 60 + sec).toFixed(3));
  }
  const v = Number(clean);
  return Number.isFinite(v) && v >= 0 ? Number(v.toFixed(3)) : null;
}

export const ClipEditorModal: React.FC<Props> = ({
  clipId,
  globalConfig,
  onClose,
  onSaved,
}) => {
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const [title, setTitle] = useState("");
  const [startSec, setStartSec] = useState(0);
  const [endSec, setEndSec] = useState(10);
  const [startText, setStartText] = useState("00:00.0");
  const [endText, setEndText] = useState("00:10.0");
  const [minStart, setMinStart] = useState(0);
  const [maxEnd, setMaxEnd] = useState(10);
  const [fragOffset, setFragOffset] = useState(0);
  const [words, setWords] = useState<ClipWord[]>([]);
  const [overrides, setOverrides] = useState<Partial<StudioConfig>>({});
  const [frames, setFrames] = useState<string[]>([]);
  const [videoUrl, setVideoUrl] = useState<string | null>(null);
  const [sourceVideoUrl, setSourceVideoUrl] = useState<string | null>(null);
  const [useSourceVideo, setUseSourceVideo] = useState(true);

  const videoRef = useRef<HTMLVideoElement>(null);
  const trackRef = useRef<HTMLDivElement>(null);
  const [playing, setPlaying] = useState(false);
  const [playTimeProj, setPlayTimeProj] = useState(0);
  const [dragEdge, setDragEdge] = useState<"left" | "right" | null>(null);

  const [selectedWordIdx, setSelectedWordIdx] = useState<number | null>(null);
  const [editingWordIdx, setEditingWordIdx] = useState<number | null>(null);
  const [editingWordText, setEditingWordText] = useState("");

  useEffect(() => {
    if (!clipId) return;
    let cancelled = false;
    setLoading(true);
    setError("");
    setNotice("");
    setFrames([]);
    setSelectedWordIdx(null);
    setEditingWordIdx(null);
    setPlaying(false);

    api
      .getClipEditor(clipId)
      .then((data) => {
        if (cancelled) return;
        setTitle(data.clip.title || `Клип #${data.clip.index_num + 1}`);
        setStartSec(data.start_sec);
        setEndSec(data.end_sec);
        setStartText(fmtMmSsDec(data.start_sec));
        setEndText(fmtMmSsDec(data.end_sec));
        setMinStart(data.min_start);
        setMaxEnd(data.max_end);
        setFragOffset(data.frag_offset || 0);
        setWords(data.words || []);
        setOverrides(data.overrides || {});
        setVideoUrl(data.video_url);
        setSourceVideoUrl(data.source_video_url);
        setUseSourceVideo(Boolean(data.source_video_url));
        setPlayTimeProj(data.start_sec);
      })
      .catch((e: Error) => {
        if (!cancelled) setError(e.message);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    api
      .getClipFilmstrip(clipId)
      .then((res) => {
        if (!cancelled) setFrames(res.frames || []);
      })
      .catch(() => {
        /* кинолента опциональна, если исходника нет */
      });

    return () => {
      cancelled = true;
    };
  }, [clipId]);

  const activePlayerUrl = useSourceVideo && sourceVideoUrl ? sourceVideoUrl : videoUrl;

  const syncSeek = (projSec: number) => {
    const v = videoRef.current;
    const clamped = Math.max(minStart, Math.min(maxEnd, projSec));
    setPlayTimeProj(clamped);
    if (!v) return;
    const mediaTarget = useSourceVideo && sourceVideoUrl
      ? Math.max(0, clamped - fragOffset)
      : Math.max(0, clamped - startSec);
    if (Number.isFinite(mediaTarget)) {
      v.currentTime = mediaTarget;
    }
  };

  useEffect(() => {
    const v = videoRef.current;
    if (!v || !activePlayerUrl) return;
    const onLoaded = () => {
      syncSeek(startSec);
    };
    v.addEventListener("loadedmetadata", onLoaded);
    return () => v.removeEventListener("loadedmetadata", onLoaded);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activePlayerUrl, fragOffset]);

  const handleTimeUpdate = () => {
    const v = videoRef.current;
    if (!v) return;
    const projT =
      useSourceVideo && sourceVideoUrl
        ? v.currentTime + fragOffset
        : v.currentTime + startSec;
    setPlayTimeProj(projT);
    if (useSourceVideo && sourceVideoUrl && projT >= endSec && !v.paused) {
      v.pause();
      setPlaying(false);
    }
  };

  const togglePlay = () => {
    const v = videoRef.current;
    if (!v || !activePlayerUrl) return;
    if (v.paused) {
      if (playTimeProj < startSec || playTimeProj >= endSec - 0.05) {
        syncSeek(startSec);
      }
      v.play();
      setPlaying(true);
    } else {
      v.pause();
      setPlaying(false);
    }
  };

  const handleTrackPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!dragEdge || !trackRef.current) return;
    const r = trackRef.current.getBoundingClientRect();
    const ratio = Math.max(0, Math.min(1, (e.clientX - r.left) / Math.max(1, r.width)));
    const t = Number((minStart + ratio * (maxEnd - minStart)).toFixed(2));
    if (dragEdge === "left") {
      const next = Math.min(t, endSec - 2.0);
      const clamped = Math.max(minStart, next);
      setStartSec(clamped);
      setStartText(fmtMmSsDec(clamped));
    } else {
      const next = Math.max(t, startSec + 2.0);
      const clamped = Math.min(maxEnd, next);
      setEndSec(clamped);
      setEndText(fmtMmSsDec(clamped));
    }
  };

  const applyTimeInput = (edge: "left" | "right", raw: string) => {
    const val = parseMmSsDec(raw);
    if (val === null) {
      if (edge === "left") setStartText(fmtMmSsDec(startSec));
      else setEndText(fmtMmSsDec(endSec));
      return;
    }
    if (edge === "left") {
      const next = Math.max(minStart, Math.min(endSec - 2.0, val));
      setStartSec(next);
      setStartText(fmtMmSsDec(next));
      syncSeek(next);
    } else {
      const next = Math.min(maxEnd, Math.max(startSec + 2.0, val));
      setEndSec(next);
      setEndText(fmtMmSsDec(next));
    }
  };

  const visiblePhrase = useMemo(() => {
    const activeWords = words.filter(
      (w) => !w.hidden && w.end > startSec && w.start < endSec
    );
    const activeIdx = activeWords.findIndex(
      (w) => playTimeProj >= w.start - 0.05 && playTimeProj <= w.end + 0.15
    );
    if (activeIdx === -1) return [];
    const blockStart = Math.floor(activeIdx / 4) * 4;
    return activeWords.slice(blockStart, blockStart + 4);
  }, [words, startSec, endSec, playTimeProj]);

  const commitInlineEdit = () => {
    if (editingWordIdx === null) return;
    const trimmed = editingWordText.trim();
    if (trimmed) {
      setWords((prev) =>
        prev.map((w, i) => (i === editingWordIdx ? { ...w, word: trimmed } : w))
      );
    }
    setEditingWordIdx(null);
    setEditingWordText("");
  };

  const toggleWordFlag = (idx: number, key: "hidden" | "censored") => {
    setWords((prev) =>
      prev.map((w, i) => (i === idx ? { ...w, [key]: !w[key] } : w))
    );
  };

  const insertWordAfter = (idx: number) => {
    setWords((prev) => {
      const cur = prev[idx];
      if (!cur) return prev;
      const mid = Number(((cur.start + cur.end) / 2).toFixed(3));
      const safeEnd = Math.max(cur.start + 0.12, cur.end);
      const first: ClipWord = { ...cur, end: Math.max(cur.start + 0.06, mid) };
      const added: ClipWord = {
        word: "слово",
        start: first.end,
        end: Math.max(first.end + 0.06, safeEnd),
      };
      const next = [...prev];
      next.splice(idx, 1, first, added);
      return next;
    });
    setSelectedWordIdx(idx + 1);
    setEditingWordIdx(idx + 1);
    setEditingWordText("слово");
  };

  const handleAutoCensorMat = () => {
    let count = 0;
    setWords((prev) =>
      prev.map((w) => {
        if (w.end > startSec && w.start < endSec && isProfaneRu(w.word)) {
          count += 1;
          return { ...w, censored: true };
        }
        return w;
      })
    );
    setNotice(
      count > 0
        ? `Отмечено слов для запикивания: ${count}`
        : "Матерных слов в границах клипа не найдено"
    );
  };

  const handleSave = async (rerender: boolean) => {
    if (!clipId) return;
    if (endSec - startSec < 1.0) {
      setError("Длительность клипа должна быть минимум 1 секунда.");
      return;
    }
    setSaving(true);
    setError("");
    try {
      if (rerender) {
        const mergedOverrides: Partial<StudioConfig> = {
          ...globalConfig,
          ...overrides,
        };
        const res = await api.rerenderClip(clipId, mergedOverrides, {
          title: title.trim(),
          start_sec: startSec,
          end_sec: endSec,
          words,
        });
        onSaved(res.clip, true);
      } else {
        const res = await api.patchClip(clipId, {
          title: title.trim(),
          start_sec: startSec,
          end_sec: endSec,
          words,
          overrides,
        });
        onSaved(res.clip, false);
      }
      onClose();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  };

  if (!clipId) return null;

  const span = Math.max(0.1, maxEnd - minStart);
  const leftPct = ((startSec - minStart) / span) * 100;
  const rightPct = ((endSec - minStart) / span) * 100;
  const playPct = Math.max(0, Math.min(100, ((playTimeProj - minStart) / span) * 100));
  const durationSec = Math.max(0, endSec - startSec);
  const shortClipWarn = durationSec < 25.0;
  const selectedWord = selectedWordIdx !== null ? words[selectedWordIdx] : null;
  const censoredCount = words.filter(
    (w) => w.censored && w.end > startSec && w.start < endSec
  ).length;

  return (
    <div className="fixed inset-0 z-50 bg-black/80 backdrop-blur-sm flex items-center justify-center p-4">
      <div className="w-full max-w-5xl max-h-[92vh] rounded-2xl border border-[#2A3045] bg-[#13161F] shadow-2xl flex flex-col overflow-hidden">
        {/* Header */}
        <div className="px-4 py-3 border-b border-[#232838] flex items-center justify-between">
          <div className="flex items-center gap-2.5 min-w-0">
            <Pencil className="w-4 h-4 text-violet-400 shrink-0" />
            <span className="text-sm font-semibold text-white shrink-0">Изменить клип</span>
            <input
              type="text"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="Название клипа"
              className="ml-2 bg-[#0D0F14] border border-[#232838] focus:border-violet-500 rounded-lg px-2.5 py-1 text-xs text-slate-100 w-72 outline-none"
            />
          </div>
          <button
            type="button"
            onClick={onClose}
            className="p-1 rounded-lg text-slate-400 hover:text-white hover:bg-[#1E2333] transition"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {loading ? (
          <div className="p-12 flex items-center justify-center gap-2 text-xs text-slate-300">
            <Loader2 className="w-5 h-5 animate-spin text-violet-400" />
            Загружаю редактор клипа и расшифровку…
          </div>
        ) : (
          <div className="flex-1 min-h-0 overflow-y-auto p-4 space-y-4">
            {/* Top 2 Columns: Player + Overrides */}
            <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
              {/* Video Preview */}
              <div className="lg:col-span-6 space-y-2">
                <div className="relative aspect-video rounded-xl overflow-hidden bg-[#07080C] border border-[#232838] flex items-center justify-center">
                  {activePlayerUrl ? (
                    <video
                      ref={videoRef}
                      src={activePlayerUrl}
                      onTimeUpdate={handleTimeUpdate}
                      onEnded={() => setPlaying(false)}
                      className="w-full h-full object-contain"
                    />
                  ) : (
                    <span className="text-xs text-slate-500">Видео недоступно для предпросмотра</span>
                  )}

                  {/* Live Subtitle Preview */}
                  {visiblePhrase.length > 0 && (
                    <div className="pointer-events-none absolute bottom-3 inset-x-4 flex justify-center">
                      <div className="px-3 py-1 rounded-lg bg-black/75 text-center text-sm font-extrabold uppercase tracking-wide shadow-lg flex flex-wrap justify-center gap-1.5">
                        {visiblePhrase.map((w, idx) => {
                          const isNow = playTimeProj >= w.start - 0.05 && playTimeProj <= w.end + 0.1;
                          return (
                            <span
                              key={`${w.start}_${idx}`}
                              className={
                                w.censored
                                  ? "text-red-400"
                                  : isNow
                                  ? "text-amber-300"
                                  : "text-white"
                              }
                            >
                              {w.censored ? "***" : w.word}
                            </span>
                          );
                        })}
                      </div>
                    </div>
                  )}
                </div>

                <div className="flex items-center justify-between gap-2 text-xs">
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      disabled={!activePlayerUrl}
                      onClick={togglePlay}
                      className="px-3 py-1.5 rounded-lg bg-violet-600 hover:bg-violet-500 disabled:opacity-40 text-white font-medium flex items-center gap-1.5"
                    >
                      {playing ? <Pause className="w-3.5 h-3.5" /> : <Play className="w-3.5 h-3.5" />}
                      {playing ? "Пауза" : "Воспроизвести"}
                    </button>
                    <span className="font-mono text-[11px] text-slate-300">
                      {fmtMmSsDec(Math.max(0, playTimeProj - startSec))} / {durationSec.toFixed(1)} с
                    </span>
                  </div>

                  {sourceVideoUrl && videoUrl && (
                    <button
                      type="button"
                      onClick={() => {
                        setPlaying(false);
                        setUseSourceVideo((v) => !v);
                      }}
                      className="text-[11px] text-slate-400 hover:text-slate-200 underline"
                    >
                      {useSourceVideo ? "Смотреть готовый клип" : "Смотреть исходник (с запасом ±10 с)"}
                    </button>
                  )}
                </div>
              </div>

              {/* Right Column: Timing + Quick Overrides */}
              <div className="lg:col-span-6 space-y-3 bg-[#0D0F14] border border-[#232838] rounded-xl p-3.5">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-semibold text-white">Границы клипа и параметры</span>
                  <span
                    className={`px-2 py-0.5 rounded-full text-[11px] font-semibold flex items-center gap-1 ${
                      shortClipWarn
                        ? "bg-amber-500/20 text-amber-300 border border-amber-500/40"
                        : "bg-emerald-500/15 text-emerald-300 border border-emerald-500/30"
                    }`}
                    title={
                      shortClipWarn
                        ? "Клип короче 25 с: timed-баннер с озвучкой или длинная монетизация могут пропускаться"
                        : "Оптимальная длительность"
                    }
                  >
                    {shortClipWarn && <AlertTriangle className="w-3 h-3" />}
                    Длительность: {durationSec.toFixed(1)} с
                  </span>
                </div>

                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <label className="block text-[11px] text-slate-400 mb-1">
                      Начало (от {fmtMmSsDec(minStart)})
                    </label>
                    <input
                      type="text"
                      value={startText}
                      onChange={(e) => setStartText(e.target.value)}
                      onBlur={(e) => applyTimeInput("left", e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") applyTimeInput("left", startText);
                      }}
                      className="w-full px-2.5 py-1.5 rounded-lg bg-[#151821] border border-[#232838] font-mono text-xs text-slate-100"
                    />
                  </div>
                  <div>
                    <label className="block text-[11px] text-slate-400 mb-1">
                      Конец (до {fmtMmSsDec(maxEnd)})
                    </label>
                    <input
                      type="text"
                      value={endText}
                      onChange={(e) => setEndText(e.target.value)}
                      onBlur={(e) => applyTimeInput("right", e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") applyTimeInput("right", endText);
                      }}
                      className="w-full px-2.5 py-1.5 rounded-lg bg-[#151821] border border-[#232838] font-mono text-xs text-slate-100"
                    />
                  </div>
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-1 border-t border-[#232838]/70">
                  <div>
                    <label className="block text-[11px] text-slate-400 mb-1">
                      Надпись сверху (индивид. хук)
                    </label>
                    <input
                      type="text"
                      value={String(overrides.hook_text ?? globalConfig.hook_text ?? "")}
                      onChange={(e) =>
                        setOverrides((prev) => ({
                          ...prev,
                          hook_enabled: Boolean(e.target.value.trim()),
                          hook_text: e.target.value,
                        }))
                      }
                      placeholder="Пусто = как в настройках"
                      className="w-full px-2.5 py-1.5 rounded-lg bg-[#151821] border border-[#232838] text-xs text-slate-100"
                    />
                  </div>
                  <div>
                    <div className="flex justify-between text-[11px] text-slate-400 mb-1">
                      <span>Позиция баннера Y</span>
                      <span className="text-slate-200">
                        {Number(overrides.banner_y ?? globalConfig.banner_y)} px
                      </span>
                    </div>
                    <input
                      type="range"
                      min={100}
                      max={1820}
                      value={Number(overrides.banner_y ?? globalConfig.banner_y)}
                      onChange={(e) =>
                        setOverrides((prev) => ({ ...prev, banner_y: Number(e.target.value) }))
                      }
                      className="w-full"
                    />
                  </div>
                </div>

                <div className="text-[11px] text-slate-400 leading-relaxed">
                  Подсказка: кликните по слову ниже, чтобы перемотать и поправить текст; <kbd className="px-1 rounded bg-[#1D2232]">Ctrl+клик</kbd> — запикать пиком (`***`), <kbd className="px-1 rounded bg-[#1D2232]">ПКМ</kbd> — скрыть из субтитров.
                </div>
              </div>
            </div>

            {/* Filmstrip Timeline */}
            <div className="space-y-1.5">
              <div className="flex items-center justify-between text-[11px] text-slate-400">
                <span>Таймлайн (±10 с от исходных границ клипа)</span>
                <span className="font-mono">
                  {fmtMmSsDec(minStart)} — {fmtMmSsDec(maxEnd)}
                </span>
              </div>
              <div
                ref={trackRef}
                onPointerMove={handleTrackPointerMove}
                onPointerUp={() => setDragEdge(null)}
                onPointerLeave={() => setDragEdge(null)}
                onClick={(e) => {
                  if (dragEdge || !trackRef.current) return;
                  const r = trackRef.current.getBoundingClientRect();
                  const ratio = Math.max(0, Math.min(1, (e.clientX - r.left) / Math.max(1, r.width)));
                  syncSeek(minStart + ratio * span);
                }}
                className="relative h-16 rounded-xl overflow-hidden bg-[#0A0C11] border border-[#2A3045] select-none cursor-pointer"
              >
                {/* 10 Thumbnail Strip */}
                <div className="absolute inset-0 grid grid-cols-10">
                  {frames.length > 0
                    ? frames.map((src, i) => (
                        <img
                          key={i}
                          src={src}
                          alt=""
                          draggable={false}
                          className="w-full h-full object-cover opacity-85 pointer-events-none"
                        />
                      ))
                    : Array.from({ length: 10 }).map((_, i) => (
                        <div
                          key={i}
                          className="border-r border-[#1C2130] bg-[#10141F]/60"
                        />
                      ))}
                </div>

                {/* Dimmed Excluded Left & Right */}
                <div
                  className="pointer-events-none absolute inset-y-0 left-0 bg-black/65"
                  style={{ width: `${leftPct}%` }}
                />
                <div
                  className="pointer-events-none absolute inset-y-0 right-0 bg-black/65"
                  style={{ width: `${Math.max(0, 100 - rightPct)}%` }}
                />

                {/* Active Window + Handles */}
                <div
                  className="absolute inset-y-0 border-y-2 border-emerald-400 pointer-events-none"
                  style={{ left: `${leftPct}%`, width: `${Math.max(0.5, rightPct - leftPct)}%` }}
                />

                <div
                  onPointerDown={(e) => {
                    e.stopPropagation();
                    e.currentTarget.setPointerCapture(e.pointerId);
                    setDragEdge("left");
                  }}
                  title="Потяните, чтобы подрезать или расширить начало"
                  className="absolute inset-y-0 w-3 -ml-1.5 bg-emerald-400 hover:bg-emerald-300 cursor-ew-resize flex items-center justify-center rounded-l"
                  style={{ left: `${leftPct}%` }}
                >
                  <div className="w-0.5 h-6 bg-[#07130C] rounded" />
                </div>

                <div
                  onPointerDown={(e) => {
                    e.stopPropagation();
                    e.currentTarget.setPointerCapture(e.pointerId);
                    setDragEdge("right");
                  }}
                  title="Потяните, чтобы подрезать или расширить конец"
                  className="absolute inset-y-0 w-3 -ml-1.5 bg-emerald-400 hover:bg-emerald-300 cursor-ew-resize flex items-center justify-center rounded-r"
                  style={{ left: `${rightPct}%` }}
                >
                  <div className="w-0.5 h-6 bg-[#07130C] rounded" />
                </div>

                {/* Playhead */}
                <div
                  className="pointer-events-none absolute inset-y-0 w-0.5 bg-white shadow"
                  style={{ left: `${playPct}%` }}
                />
              </div>
            </div>

            {/* Word Chips Panel */}
            <div className="rounded-xl border border-[#232838] bg-[#0D0F14] p-3 space-y-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="text-xs font-semibold text-white">Слова субтитров ({words.length})</span>
                  {censoredCount > 0 && (
                    <span className="text-[11px] px-2 py-0.5 rounded-full bg-red-500/20 text-red-300 border border-red-500/40">
                      Запикано: {censoredCount}
                    </span>
                  )}
                </div>

                <div className="flex flex-wrap items-center gap-1.5">
                  {selectedWord !== null && selectedWordIdx !== null && (
                    <>
                      <button
                        type="button"
                        onClick={() => toggleWordFlag(selectedWordIdx, "hidden")}
                        className="px-2 py-1 rounded-lg text-[11px] bg-[#181C27] hover:bg-[#22283A] border border-[#2B3248] text-slate-200 flex items-center gap-1"
                      >
                        {selectedWord.hidden ? <Eye className="w-3 h-3" /> : <EyeOff className="w-3 h-3" />}
                        {selectedWord.hidden ? "Показать" : "Скрыть"}
                      </button>
                      <button
                        type="button"
                        onClick={() => toggleWordFlag(selectedWordIdx, "censored")}
                        className={`px-2 py-1 rounded-lg text-[11px] border flex items-center gap-1 ${
                          selectedWord.censored
                            ? "bg-red-500/20 border-red-500/50 text-red-200"
                            : "bg-[#181C27] hover:bg-red-950/40 border-[#2B3248] text-slate-200"
                        }`}
                      >
                        <VolumeX className="w-3 h-3" />
                        {selectedWord.censored ? "Снять пик" : "Запикать"}
                      </button>
                      <button
                        type="button"
                        onClick={() => insertWordAfter(selectedWordIdx)}
                        className="px-2 py-1 rounded-lg text-[11px] bg-[#181C27] hover:bg-violet-600/25 border border-[#2B3248] text-slate-200 flex items-center gap-1"
                      >
                        <Plus className="w-3 h-3" />
                        Слово
                      </button>
                    </>
                  )}
                  <button
                    type="button"
                    onClick={handleAutoCensorMat}
                    className="px-2.5 py-1 rounded-lg text-[11px] font-medium bg-red-600/20 hover:bg-red-600/35 border border-red-500/40 text-red-200 transition"
                  >
                    🤬 Авто-запикать мат
                  </button>
                </div>
              </div>

              {words.length === 0 ? (
                <p className="text-xs text-slate-500 py-2">
                  Для этого клипа нет распознанных слов.
                </p>
              ) : (
                <div className="flex flex-wrap gap-1.5 max-h-48 overflow-y-auto pr-1">
                  {words.map((w, idx) => {
                    const inBounds = w.end > startSec && w.start < endSec;
                    const isSelected = selectedWordIdx === idx;
                    const isEditing = editingWordIdx === idx;
                    const isPlayingNow =
                      inBounds && playTimeProj >= w.start - 0.05 && playTimeProj <= w.end + 0.1;

                    if (isEditing) {
                      return (
                        <input
                          key={`${w.start}_${idx}`}
                          type="text"
                          autoFocus
                          value={editingWordText}
                          onChange={(e) => setEditingWordText(e.target.value)}
                          onBlur={commitInlineEdit}
                          onKeyDown={(e) => {
                            if (e.key === "Enter") {
                              e.preventDefault();
                              commitInlineEdit();
                            } else if (e.key === "Escape") {
                              setEditingWordIdx(null);
                            }
                          }}
                          className="px-2 py-1 rounded-lg bg-[#1A2033] border border-violet-400 text-xs text-white w-28 outline-none"
                        />
                      );
                    }

                    return (
                      <button
                        key={`${w.start}_${idx}`}
                        type="button"
                        onClick={(e) => {
                          if (e.ctrlKey || e.metaKey) {
                            e.preventDefault();
                            toggleWordFlag(idx, "censored");
                            setSelectedWordIdx(idx);
                            return;
                          }
                          setSelectedWordIdx(idx);
                          syncSeek(w.start);
                          if (isSelected) {
                            setEditingWordIdx(idx);
                            setEditingWordText(w.word);
                          } else {
                            setEditingWordIdx(idx);
                            setEditingWordText(w.word);
                          }
                        }}
                        onContextMenu={(e) => {
                          e.preventDefault();
                          toggleWordFlag(idx, "hidden");
                          setSelectedWordIdx(idx);
                        }}
                        title={`${fmtMmSsDec(w.start)}–${fmtMmSsDec(w.end)}${
                          w.censored ? " · ЗАПИКАНО (***)" : ""
                        }${w.hidden ? " · СКРЫТО" : ""}`}
                        className={`px-2 py-1 rounded-lg text-xs border transition flex items-center gap-1 ${
                          !inBounds ? "opacity-35" : ""
                        } ${
                          w.hidden
                            ? "line-through text-slate-500 bg-[#11131B] border-[#202434]"
                            : w.censored
                            ? "bg-red-950/50 border-red-500/60 text-red-200"
                            : isPlayingNow
                            ? "bg-amber-500/20 border-amber-400 text-amber-200"
                            : isSelected
                            ? "bg-violet-600/25 border-violet-400 text-white"
                            : "bg-[#151821] hover:bg-[#1E2333] border-[#232838] text-slate-200"
                        }`}
                      >
                        <span>{w.word}</span>
                        {w.censored && (
                          <span className="px-1 py-0.2 rounded bg-red-600 text-[9px] font-bold text-white">
                            ***
                          </span>
                        )}
                      </button>
                    );
                  })}
                </div>
              )}
            </div>

            {notice && <div className="text-xs text-emerald-400">{notice}</div>}
            {error && (
              <div className="text-xs text-red-400 bg-red-950/30 border border-red-900/40 rounded-lg px-3 py-2">
                {error}
              </div>
            )}
          </div>
        )}

        {/* Footer */}
        <div className="px-4 py-3 border-t border-[#232838] bg-[#13161F] flex flex-wrap items-center justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            className="px-3.5 py-1.5 rounded-lg text-xs font-medium bg-[#1A1E2B] hover:bg-[#23283A] border border-[#2B3248] text-slate-300 transition"
          >
            Отмена
          </button>
          <button
            type="button"
            disabled={saving || loading}
            onClick={() => handleSave(false)}
            className="px-3.5 py-1.5 rounded-lg text-xs font-medium bg-[#1B2235] hover:bg-[#252E47] border border-[#2F3A56] text-slate-100 disabled:opacity-40 flex items-center gap-1.5 transition"
          >
            <Check className="w-3.5 h-3.5" />
            Сохранить без рендера
          </button>
          <button
            type="button"
            disabled={saving || loading}
            onClick={() => handleSave(true)}
            className="px-4 py-1.5 rounded-lg text-xs font-semibold bg-violet-600 hover:bg-violet-500 disabled:opacity-40 text-white flex items-center gap-1.5 transition"
          >
            {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RefreshCw className="w-3.5 h-3.5" />}
            Сохранить и перерендерить
          </button>
        </div>
      </div>
    </div>
  );
};
