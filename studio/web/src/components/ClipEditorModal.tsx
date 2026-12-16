import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  Check,
  ClipboardPaste,
  Eye,
  EyeOff,
  ImagePlus,
  Loader2,
  Pause,
  Pencil,
  Play,
  Plus,
  RefreshCw,
  Trash2,
  VolumeX,
  X,
} from "lucide-react";
import { api } from "../api";
import type { AssetsInfo, Clip, ClipWord, StudioConfig } from "../types";
import { isProfaneRu } from "../utils/profanity";
import {
  EMPTY_RETENTION,
  isRetentionMode,
  normalizeHexColor,
  normalizeStudioConfig,
  retentionValidationError,
} from "../utils/configNorm";
import { BannerControls } from "./BannerControls";
import { ClipLivePreview } from "./ClipLivePreview";
import { HookControls } from "./HookControls";
import { RetentionVideoControls } from "./RetentionVideoControls";
import { AiClipCopyPanel } from "./AiClipCopyPanel";
import { ColorPalettePicker } from "./ColorPalettePicker";
import { randomFullPresetPatch, randomTextStyle } from "../utils/textStyleRandomizer";

interface Props {
  clipId: string | null;
  globalConfig: StudioConfig;
  projectConfig?: Partial<StudioConfig> | null;
  projectSourceMode?: string | null;
  assets?: AssetsInfo | null;
  aiEnabled?: boolean;
  onClose: () => void;
  onSaved: (clip: Clip, rerendering: boolean) => void;
  onApplyToAll?: (overrides: Partial<StudioConfig>) => Promise<void>;
  onRetentionsUpdated?: (items: AssetsInfo["retentions"]) => void;
}

function cropPreviewKey(cfg: Partial<StudioConfig>): string {
  return JSON.stringify({
    crop_mode: cfg.crop_mode ?? null,
    retention_enabled: cfg.retention_enabled ?? null,
    retention_preset: cfg.retention_preset ?? null,
    retention_videos: cfg.retention_videos ?? null,
    retention_height_pct: cfg.retention_height_pct ?? null,
  });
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
  projectConfig,
  projectSourceMode,
  assets,
  aiEnabled = false,
  onClose,
  onSaved,
  onApplyToAll,
  onRetentionsUpdated,
}) => {
  const safeGlobal = useMemo(
    () =>
      normalizeStudioConfig({
        ...globalConfig,
        ...(projectConfig || {}),
        ...(projectSourceMode
          ? { source_mode: projectSourceMode as StudioConfig["source_mode"] }
          : {}),
      }),
    [globalConfig, projectConfig, projectSourceMode]
  );
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [activeTab, setActiveTab] = useState<"text" | "subs" | "frame" | "hook">("text");
  const [reloadTick, setReloadTick] = useState(0);
  const initialSnapshotRef = useRef<string>("");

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
  const [previewRetention, setPreviewRetention] = useState<string>("");
  const [frames, setFrames] = useState<string[]>([]);
  const [videoUrl, setVideoUrl] = useState<string | null>(null);
  const [sourceVideoUrl, setSourceVideoUrl] = useState<string | null>(null);
  const [useSourceVideo, setUseSourceVideo] = useState(true);
  const [projectId, setProjectId] = useState("");
  const [overlayPreviewUrl, setOverlayPreviewUrl] = useState<string | null>(null);
  const [overlayBusy, setOverlayBusy] = useState(false);
  const overlayFileRef = useRef<HTMLInputElement | null>(null);
  const uploadSeqRef = useRef(0);
  const overlayActiveRef = useRef(0);
  const clipTranscript = useMemo(
    () =>
      words
        .map((w) => String(w.word || "").trim())
        .filter(Boolean)
        .join(" ")
        .slice(0, 12000),
    [words]
  );
  const initialBoundsRef = useRef<{ start: number; end: number } | null>(null);
  const initialCropKeyRef = useRef<string | null>(null);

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
    setPreviewRetention("");
    setOverlayPreviewUrl(null);
    setProjectId("");
    setActiveTab("text");
    initialSnapshotRef.current = "";

    api
      .getClipEditor(clipId)
      .then((data) => {
        if (cancelled) return;
        const loadedTitle = data.clip.title || `Клип #${data.clip.index_num + 1}`;
        const loadedWords = data.words || [];
        const loadedOv = { ...(data.overrides || {}) };
        setTitle(loadedTitle);
        setStartSec(data.start_sec);
        setEndSec(data.end_sec);
        setStartText(fmtMmSsDec(data.start_sec));
        setEndText(fmtMmSsDec(data.end_sec));
        setMinStart(data.min_start);
        setMaxEnd(data.max_end);
        setFragOffset(data.frag_offset || 0);
        setWords(loadedWords);
        setOverrides(loadedOv);
        initialSnapshotRef.current = JSON.stringify({
          title: loadedTitle,
          startSec: data.start_sec,
          endSec: data.end_sec,
          words: loadedWords,
          overrides: loadedOv,
        });
        setVideoUrl(data.video_url);
        setSourceVideoUrl(data.source_video_url);
        setProjectId(String(data.clip.project_id || ""));
        setOverlayPreviewUrl(data.overlay_image_url || null);
        // Для живого превью (цвета/субтитры/слои) предпочитаем исходник ±10 с:
        // готовый MP4 уже содержит запечённые эффекты и не отражает новые правки.
        setUseSourceVideo(Boolean(data.source_video_url));
        initialBoundsRef.current = { start: data.start_sec, end: data.end_sec };
        initialCropKeyRef.current = cropPreviewKey(loadedOv);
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
  }, [clipId, reloadTick]);

  useEffect(() => {
    if (!clipId) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || saving || editingWordIdx !== null) return;
      e.preventDefault();
      onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [clipId, saving, editingWordIdx, onClose]);

  const overridesCropKey = cropPreviewKey(overrides);

  // Изменили кроп/залипалку — готовый клип уже не отражает настройки,
  // показываем живой превью исходника (если он доступен).
  useEffect(() => {
    if (!videoUrl || !sourceVideoUrl) return;
    const initial = initialCropKeyRef.current;
    if (initial === null) return;
    if (overridesCropKey !== initial) setUseSourceVideo(true);
  }, [overridesCropKey, videoUrl, sourceVideoUrl]);

  // Сдвинули границы клипа — готовое видео больше не соответствует
  // выбранному диапазону, переключаемся на исходник ±10 с.
  useEffect(() => {
    if (!videoUrl || !sourceVideoUrl) return;
    const bounds = initialBoundsRef.current;
    if (!bounds) return;
    if (Math.abs(startSec - bounds.start) > 0.001 || Math.abs(endSec - bounds.end) > 0.001) {
      setUseSourceVideo(true);
    }
  }, [startSec, endSec, videoUrl, sourceVideoUrl]);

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

  const startSecRef = useRef(startSec);
  startSecRef.current = startSec;
  const syncSeekRef = useRef(syncSeek);
  syncSeekRef.current = syncSeek;

  useEffect(() => {
    const v = videoRef.current;
    if (!v || !activePlayerUrl) return;
    const onLoaded = () => {
      syncSeekRef.current(startSecRef.current);
    };
    v.addEventListener("loadedmetadata", onLoaded);
    return () => v.removeEventListener("loadedmetadata", onLoaded);
  }, [activePlayerUrl, fragOffset, loading]);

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
      const playPromise = v.play();
      if (playPromise && typeof playPromise.then === "function") {
        playPromise.then(() => setPlaying(true)).catch(() => setPlaying(false));
      } else {
        setPlaying(true);
      }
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

  const liveSubtitleWords = useMemo(() => {
    if (!visiblePhrase.length) return null;
    return visiblePhrase.map((w) => ({
      word: w.word,
      censored: Boolean(w.censored),
      active: playTimeProj >= w.start - 0.05 && playTimeProj <= w.end + 0.1,
    }));
  }, [visiblePhrase, playTimeProj]);

  const previewConfig = useMemo(() => {
    const merged = normalizeStudioConfig({ ...safeGlobal, ...overrides });
    if ("subtitle_y_pct" in overrides) {
      merged.subtitle_y_pct = overrides.subtitle_y_pct ?? null;
    }
    return merged;
  }, [safeGlobal, overrides]);
  const retentionError = useMemo(
    () => retentionValidationError(previewConfig),
    [previewConfig]
  );
  const overlayError = useMemo(() => {
    const pick = (value: unknown): number | null => {
      if (value === null || value === undefined || String(value).trim() === "") return null;
      const num = Number(value);
      return Number.isFinite(num) ? num : NaN;
    };
    const rawStart = "overlay_start" in overrides ? overrides.overlay_start : safeGlobal.overlay_start;
    const rawEnd = "overlay_end" in overrides ? overrides.overlay_end : safeGlobal.overlay_end;
    const start = pick(rawStart);
    const end = pick(rawEnd);
    if (start !== null && (!Number.isFinite(start) || start < 0)) {
      return "Время начала показа оверлея должно быть неотрицательным.";
    }
    if (end !== null && (!Number.isFinite(end) || end < 0)) {
      return "Время окончания показа оверлея должно быть неотрицательным.";
    }
    if (start !== null && end !== null && start >= end) {
      return "Время начала показа оверлея должно быть меньше времени окончания.";
    }
    return null;
  }, [overrides.overlay_start, overrides.overlay_end, safeGlobal.overlay_start, safeGlobal.overlay_end]);

  const uploadOverlayFile = useCallback(
    async (file: File) => {
      if (!clipId) return;
      if (!projectId) {
        setNotice("Дождитесь загрузки редактора, затем повторите вставку картинки.");
        return;
      }
      if (!file.type.startsWith("image/")) {
        setError("Поддерживаются только PNG, JPG и WEBP.");
        return;
      }
      const seq = ++uploadSeqRef.current;
      overlayActiveRef.current += 1;
      setOverlayBusy(true);
      setError("");
      try {
        const res = await api.uploadClipOverlay(projectId, clipId, file);
        if (seq !== uploadSeqRef.current) return;
        setOverrides((prev) => ({
          ...prev,
          overlay_image_path: res.path,
          overlay_x: prev.overlay_x ?? 0.5,
          overlay_y: prev.overlay_y ?? 0.65,
          overlay_scale: prev.overlay_scale ?? 0.65,
        }));
        setOverlayPreviewUrl(res.url);
        setNotice("Картинка добавлена поверх клипа.");
      } catch (e) {
        if (seq === uploadSeqRef.current) {
          setError(e instanceof Error ? e.message : String(e));
        }
      } finally {
        overlayActiveRef.current = Math.max(0, overlayActiveRef.current - 1);
        if (overlayActiveRef.current === 0) setOverlayBusy(false);
      }
    },
    [clipId, projectId]
  );

  useEffect(() => {
    if (!clipId) return;
    const onPaste = (event: ClipboardEvent) => {
      const target = event.target as HTMLElement | null;
      const activeEl = (typeof document !== "undefined" ? document.activeElement : null) as HTMLElement | null;
      const isEditable = (el: HTMLElement | null): boolean => {
        if (!el) return false;
        const tag = el.tagName;
        return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || Boolean(el.isContentEditable);
      };
      if (isEditable(target) || isEditable(activeEl)) {
        // Не перехватываем вставку текста в поля ввода (включая Ctrl+V в редакторе слов).
        return;
      }
      const items = Array.from(event.clipboardData?.items || []);
      const imageItem = items.find((item) => item.type.startsWith("image/"));
      const file = imageItem?.getAsFile();
      if (!file) return;
      event.preventDefault();
      void uploadOverlayFile(file);
    };
    window.addEventListener("paste", onPaste);
    return () => window.removeEventListener("paste", onPaste);
  }, [clipId, uploadOverlayFile]);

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

  const applyRandomTextStyle = () => {
    setOverrides((prev) => ({
      ...prev,
      ...randomTextStyle({ ...safeGlobal, ...prev }, assets?.fonts),
    }));
    setNotice("Случайный стиль текста применён — превью обновлено.");
    setError("");
  };

  const applyRandomPreset = () => {
    setPreviewRetention("");
    setOverrides((prev) => ({
      ...prev,
      ...randomFullPresetPatch({
        sourceMode: safeGlobal.source_mode,
        assets,
        current: { ...safeGlobal, ...prev },
        fonts: assets?.fonts,
      }),
    }));
    setNotice("Случайный пресет применён.");
    setError("");
  };

  const handleSave = async (rerender: boolean) => {
    if (!clipId) return;
    if (retentionError) {
      setError(retentionError);
      return;
    }
    if (overlayError) {
      setError(overlayError);
      return;
    }
    if (endSec - startSec < 1.0) {
      setError("Длительность клипа должна быть минимум 1 секунда.");
      return;
    }
    setSaving(true);
    setError("");
    try {
      if (rerender) {
        const isMovies = safeGlobal.source_mode === "movies";
        // Отправляем только разреженные overrides клипа, а не весь глобальный конфиг:
        // иначе после перерендера клип перестаёт наследовать настройки проекта.
        const rerenderOverrides: Partial<StudioConfig> = {
          ...overrides,
          ...(isMovies
            ? {}
            : {
                part_badge_enabled: overrides.part_badge_enabled === true,
                movie_part_badge: overrides.part_badge_enabled === true,
              }),
        };
        const res = await api.rerenderClip(clipId, rerenderOverrides, {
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

  const currentSnapshot = JSON.stringify({ title, startSec, endSec, words, overrides });
  const isDirty =
    !loading && Boolean(initialSnapshotRef.current) && currentSnapshot !== initialSnapshotRef.current;
  const validationMessage =
    retentionError ||
    overlayError ||
    (endSec - startSec < 1 ? "Длительность клипа должна быть минимум 1 секунда." : "");
  const fontOptions =
    Array.isArray(assets?.fonts) && assets.fonts.length > 0
      ? assets.fonts
      : ["Montserrat ExtraBold", "Arial", "Impact", "Segoe UI", "Verdana"];
  const previewSubStyle = String(overrides.sub_style ?? safeGlobal.sub_style ?? "Караоке");
  const previewSubFont = String(overrides.sub_font ?? safeGlobal.sub_font ?? "Montserrat ExtraBold");
  const karaokeMode = previewSubStyle === "Караоке";
  const loadFailed = !loading && !initialSnapshotRef.current && Boolean(error);
  const previewSubSize = Math.max(56, Math.min(136, Math.round(Number(previewConfig.sub_size ?? 96))));
  const tabs: Array<{ id: "text" | "subs" | "frame" | "hook"; label: string; hint: string }> = [
    { id: "text", label: "Текст и слова", hint: "Тайминги и правка слов" },
    { id: "subs", label: "Стиль субтитров", hint: "Шрифт, цвета и эффекты" },
    { id: "frame", label: "Кадр и фон", hint: "Режим, вебка и залипалка" },
    { id: "hook", label: "Хук и картинка", hint: "Заголовок и оверлей" },
  ];
  const subtitleLabelState = (enabled: boolean) => (enabled ? " · вкл" : " · выкл");

  return (
    <div className="fixed inset-0 z-50 bg-black/80 flex items-center justify-center p-4">
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Редактор клипа"
        className="w-full max-w-6xl max-h-[calc(var(--ui-vh)-24px)] rounded-2xl border border-[#2A3045] bg-[#111113] shadow-2xl flex flex-col overflow-hidden"
      >
        {/* Header */}
        <div className="modal-compact-head px-4 py-3 border-b border-white/[0.07] flex items-center justify-between gap-3">
          <div className="flex items-center gap-2.5 min-w-0 flex-1">
            <Pencil className="w-4 h-4 text-[#F4F4F5] shrink-0" />
            <span className="text-sm font-semibold text-white shrink-0">Изменить клип</span>
            <input
              type="text"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="Название клипа"
              className="ml-2 min-w-0 flex-1 max-w-sm bg-[#09090B] border border-white/[0.07] focus:border-white/[0.16] rounded-lg px-2.5 py-1 text-[13px] text-slate-100 outline-none"
            />
          </div>
          <button
            type="button"
            onClick={onClose}
            className="p-1 rounded-lg text-slate-400 hover:text-white hover:bg-[#1E2333] transition shrink-0"
            aria-label="Закрыть редактор"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {loading ? (
          <div className="p-12 flex items-center justify-center gap-2 text-[13px] text-slate-300">
            <Loader2 className="w-5 h-5 animate-spin text-[#F4F4F5]" />
            Загружаю редактор клипа и расшифровку…
          </div>
        ) : loadFailed ? (
          <div className="p-8 flex flex-col items-center justify-center gap-3 text-center">
            <div className="text-[13px] text-[#E57373] max-w-lg leading-relaxed">{error}</div>
            <button
              type="button"
              onClick={() => {
                setError("");
                setReloadTick((v) => v + 1);
              }}
              className="px-3.5 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.1] text-[13px] font-medium text-slate-100"
            >
              Повторить загрузку
            </button>
          </div>
        ) : (
          <div className="flex-1 min-h-0 overflow-y-auto lg:overflow-hidden p-4">
            <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 lg:h-full min-h-0">
              {/* Left: fixed 9:16 live preview */}
              <div className="lg:col-span-5 flex flex-col items-center gap-2.5 bg-[#09090B] border border-white/[0.07] rounded-xl p-3 min-h-0 lg:overflow-y-auto">
                <div className="w-full flex items-center justify-between gap-2 text-[13px] text-[#9CA3AF]">
                  <span className="font-medium text-[#E4E4E7]">Предпросмотр 9:16</span>
                  <span className="text-[12.5px]">
                    {useSourceVideo || !videoUrl ? "Слои можно двигать мышью" : "Готовый клип: слои уже в видео"}
                  </span>
                </div>

                <ClipLivePreview
                  config={previewConfig}
                  assets={assets ?? null}
                  previewRetention={previewRetention || undefined}
                  videoUrl={activePlayerUrl}
                  videoRef={videoRef}
                  onVideoTimeUpdate={handleTimeUpdate}
                  onVideoEnded={() => setPlaying(false)}
                  isReadyClipVideo={Boolean(!useSourceVideo && videoUrl)}
                  liveSubtitleWords={liveSubtitleWords}
                  hideSampleSubtitles={playing}
                  overlayImageUrl={overlayPreviewUrl}
                  previewTimeSec={Math.max(0, playTimeProj - startSec)}
                  onOverlayPositionChange={(x, y) =>
                    setOverrides((prev) => ({ ...prev, overlay_x: x, overlay_y: y }))
                  }
                  onChange={(patch) => setOverrides((prev) => ({ ...prev, ...patch }))}
                />

                <div className="w-full flex flex-wrap items-center justify-between gap-2 text-[13px]">
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      disabled={!activePlayerUrl}
                      onClick={togglePlay}
                      className="px-3 py-1.5 rounded-lg bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] disabled:opacity-40 font-medium flex items-center gap-1.5"
                    >
                      {playing ? <Pause className="w-3.5 h-3.5" /> : <Play className="w-3.5 h-3.5" />}
                      {playing ? "Пауза" : "Воспроизвести"}
                    </button>
                    <span className="font-mono text-[12.5px] text-slate-300 tabular-nums">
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
                      className="text-[12.5px] text-slate-400 hover:text-slate-200 underline"
                    >
                      {useSourceVideo ? "Смотреть готовый клип" : "Смотреть исходник (±10 с)"}
                    </button>
                  )}
                </div>
              </div>

              {/* Right: tabbed settings */}
              <div className="lg:col-span-7 flex flex-col min-h-0 gap-3 bg-[#09090B] border border-white/[0.07] rounded-xl p-3.5">
                <div className="flex items-center justify-between gap-2">
                  <div>
                    <div className="text-[13px] font-semibold text-white">Настройки клипа</div>
                    <div className="text-[12.5px] text-slate-500">
                      Выберите раздел — изменения сразу видны в предпросмотре
                    </div>
                  </div>
                  <span
                    className="px-2 py-0.5 rounded-full text-[12.5px] font-medium bg-[#18181B] text-[#D4D4D8] border border-white/[0.12] shrink-0"
                    title="Длительность клипа"
                  >
                    {shortClipWarn && <AlertTriangle className="w-3 h-3 inline mr-1" />}
                    {durationSec.toFixed(1)} с
                  </span>
                </div>

                <div className="grid grid-cols-2 sm:grid-cols-4 gap-1.5" role="tablist" aria-label="Разделы редактора клипа">
                  {tabs.map((tab) => {
                    const active = activeTab === tab.id;
                    return (
                      <button
                        key={tab.id}
                        type="button"
                        role="tab"
                        aria-selected={active}
                        onClick={() => setActiveTab(tab.id)}
                        title={tab.hint}
                        className={`px-2.5 py-2 rounded-xl border text-left transition-colors ${
                          active
                            ? "bg-[#18181B] border-white/[0.18] text-[#F4F4F5]"
                            : "bg-transparent border-white/[0.07] text-[#A1A1AA] hover:text-[#F4F4F5] hover:bg-white/[0.03]"
                        }`}
                      >
                        <span className="block text-[12.5px] font-medium truncate">{tab.label}</span>
                        <span className="block mt-0.5 text-[11.5px] text-slate-500 truncate">{tab.hint}</span>
                      </button>
                    );
                  })}
                </div>

                <div className="flex-1 min-h-0 space-y-3 lg:overflow-y-auto lg:pr-1">
                  {activeTab === "text" && (
                    <>
                      <div className="p-3 rounded-xl bg-[#111113] border border-white/[0.07] space-y-3">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="text-[13px] font-medium text-slate-200">Обрезка начала и конца</span>
                          <span className="text-[12.5px] text-slate-500">Минимум 1 секунда</span>
                        </div>
                        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                          <div>
                            <label className="block text-[12.5px] text-slate-400 mb-1">
                              Начало клипа (доступно от {fmtMmSsDec(minStart)})
                            </label>
                            <div className="flex items-center gap-1">
                              <button
                                type="button"
                                onClick={() => {
                                  const next = Math.max(minStart, Number((startSec - 1).toFixed(3)));
                                  if (endSec - next >= 1) {
                                    setStartSec(next);
                                    setStartText(fmtMmSsDec(next));
                                  }
                                }}
                                className="px-2 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[13px] text-slate-300 tabular-nums"
                              >
                                -1с
                              </button>
                              <input
                                type="text"
                                value={startText}
                                onChange={(e) => setStartText(e.target.value)}
                                onBlur={(e) => applyTimeInput("left", e.target.value)}
                                onKeyDown={(e) => {
                                  if (e.key === "Enter") applyTimeInput("left", startText);
                                }}
                                className="flex-1 min-w-0 px-2.5 py-1.5 rounded-lg bg-[#09090B] border border-white/[0.09] font-mono text-[13px] text-slate-100"
                              />
                              <button
                                type="button"
                                onClick={() => {
                                  const next = Math.min(endSec - 1, Number((startSec + 1).toFixed(3)));
                                  if (next >= minStart) {
                                    setStartSec(next);
                                    setStartText(fmtMmSsDec(next));
                                  }
                                }}
                                className="px-2 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[13px] text-slate-300 tabular-nums"
                              >
                                +1с
                              </button>
                            </div>
                          </div>
                          <div>
                            <label className="block text-[12.5px] text-slate-400 mb-1">
                              Конец клипа (доступно до {fmtMmSsDec(maxEnd)})
                            </label>
                            <div className="flex items-center gap-1">
                              <button
                                type="button"
                                onClick={() => {
                                  const next = Math.max(startSec + 1, Number((endSec - 1).toFixed(3)));
                                  setEndSec(next);
                                  setEndText(fmtMmSsDec(next));
                                }}
                                className="px-2 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[13px] text-slate-300 tabular-nums"
                              >
                                -1с
                              </button>
                              <input
                                type="text"
                                value={endText}
                                onChange={(e) => setEndText(e.target.value)}
                                onBlur={(e) => applyTimeInput("right", e.target.value)}
                                onKeyDown={(e) => {
                                  if (e.key === "Enter") applyTimeInput("right", endText);
                                }}
                                className="flex-1 min-w-0 px-2.5 py-1.5 rounded-lg bg-[#09090B] border border-white/[0.09] font-mono text-[13px] text-slate-100"
                              />
                              <button
                                type="button"
                                onClick={() => {
                                  const next = Math.min(maxEnd, Number((endSec + 1).toFixed(3)));
                                  setEndSec(next);
                                  setEndText(fmtMmSsDec(next));
                                }}
                                className="px-2 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[13px] text-slate-300 tabular-nums"
                              >
                                +1с
                              </button>
                            </div>
                          </div>
                        </div>
                      </div>

                      <div className="space-y-1.5">
                        <div className="flex items-center justify-between text-[12.5px] text-slate-400">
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
                          <div
                            className="pointer-events-none absolute inset-y-0 left-0 bg-black/65"
                            style={{ width: `${leftPct}%` }}
                          />
                          <div
                            className="pointer-events-none absolute inset-y-0 right-0 bg-black/65"
                            style={{ width: `${Math.max(0, 100 - rightPct)}%` }}
                          />
                          <div
                            className="absolute inset-y-0 border-y-2 border-white/[0.12] pointer-events-none"
                            style={{ left: `${leftPct}%`, width: `${Math.max(0.5, rightPct - leftPct)}%` }}
                          />
                          <div
                            onPointerDown={(e) => {
                              e.stopPropagation();
                              e.currentTarget.setPointerCapture(e.pointerId);
                              setDragEdge("left");
                            }}
                            title="Потяните, чтобы подрезать или расширить начало"
                            className="absolute inset-y-0 w-3 -ml-1.5 bg-[#18181B] hover:bg-[#FAFAFA]/30 cursor-ew-resize flex items-center justify-center rounded-l"
                            style={{ left: `${leftPct}%` }}
                          >
                            <div className="w-0.5 h-6 bg-[#FAFAFA]/70 rounded" />
                          </div>
                          <div
                            onPointerDown={(e) => {
                              e.stopPropagation();
                              e.currentTarget.setPointerCapture(e.pointerId);
                              setDragEdge("right");
                            }}
                            title="Потяните, чтобы подрезать или расширить конец"
                            className="absolute inset-y-0 w-3 -ml-1.5 bg-[#18181B] hover:bg-[#FAFAFA]/30 cursor-ew-resize flex items-center justify-center rounded-r"
                            style={{ left: `${rightPct}%` }}
                          >
                            <div className="w-0.5 h-6 bg-[#FAFAFA]/70 rounded" />
                          </div>
                          <div
                            className="pointer-events-none absolute inset-y-0 w-0.5 bg-white shadow"
                            style={{ left: `${playPct}%` }}
                          />
                        </div>
                      </div>

                      <div className="rounded-xl border border-white/[0.07] bg-[#111113] p-3 space-y-2.5">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex items-center gap-2">
                            <span className="text-[13px] font-semibold text-white">
                              Слова субтитров ({words.length})
                            </span>
                            {censoredCount > 0 && (
                              <span className="text-[12.5px] px-2 py-0.5 rounded-full bg-red-500/20 text-[#E57373] border border-white/[0.07]">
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
                                  className="px-2 py-1 rounded-lg text-[12.5px] bg-[#181C27] hover:bg-[#22283A] border border-[#2B3248] text-slate-200 flex items-center gap-1"
                                >
                                  {selectedWord.hidden ? <Eye className="w-3 h-3" /> : <EyeOff className="w-3 h-3" />}
                                  {selectedWord.hidden ? "Показать" : "Скрыть"}
                                </button>
                                <button
                                  type="button"
                                  onClick={() => toggleWordFlag(selectedWordIdx, "censored")}
                                  className={`px-2 py-1 rounded-lg text-[12.5px] border flex items-center gap-1 ${
                                    selectedWord.censored
                                      ? "bg-red-500/20 border-white/[0.07] text-[#D4D4D8] hover:text-[#E57373]"
                                      : "bg-[#181C27] hover:bg-[#222226] border-[#2B3248] text-slate-200"
                                  }`}
                                >
                                  <VolumeX className="w-3 h-3" />
                                  {selectedWord.censored ? "Снять пик" : "Запикать"}
                                </button>
                                <button
                                  type="button"
                                  onClick={() => insertWordAfter(selectedWordIdx)}
                                  className="px-2 py-1 rounded-lg text-[12.5px] bg-[#181C27] hover:bg-[#222226] border border-[#2B3248] text-slate-200 flex items-center gap-1"
                                >
                                  <Plus className="w-3 h-3" />
                                  Добавить слово
                                </button>
                              </>
                            )}
                            <button
                              type="button"
                              onClick={handleAutoCensorMat}
                              className="px-2.5 py-1 rounded-lg text-[12.5px] font-medium bg-red-500/15 hover:bg-red-500/25 border border-white/[0.07] text-[#D4D4D8] hover:text-[#E57373] transition"
                            >
                              Авто-запикать мат
                            </button>
                          </div>
                        </div>

                        {words.length === 0 ? (
                          <p className="text-[12.5px] text-slate-500 py-2">
                            Для этого клипа нет распознанных слов субтитров.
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
                                    className="px-2 py-1 rounded-lg bg-[#1A2033] border border-white/[0.16] text-[12.5px] text-white w-28 outline-none"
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
                                    setEditingWordIdx(idx);
                                    setEditingWordText(w.word);
                                  }}
                                  onContextMenu={(e) => {
                                    e.preventDefault();
                                    toggleWordFlag(idx, "hidden");
                                    setSelectedWordIdx(idx);
                                  }}
                                  title={`${fmtMmSsDec(w.start)}–${fmtMmSsDec(w.end)}${
                                    w.censored ? " · ЗАПИКАНО (***)" : ""
                                  }${w.hidden ? " · СКРЫТО" : ""}`}
                                  className={`px-2 py-1 rounded-lg text-[12.5px] border transition flex items-center gap-1 ${
                                    !inBounds ? "opacity-35" : ""
                                  } ${
                                    w.hidden
                                      ? "line-through text-slate-500 bg-[#11131B] border-[#202434]"
                                      : w.censored
                                      ? "bg-[#18181B] border-white/[0.07] text-[#D4D4D8] hover:text-[#E57373]"
                                      : isPlayingNow
                                      ? "bg-[#18181B] border-white/[0.12] text-[#D4D4D8]"
                                      : isSelected
                                      ? "bg-[#222226] border-white/[0.16] text-white"
                                      : "bg-[#111113] hover:bg-[#1E2333] border-white/[0.07] text-slate-200"
                                  }`}
                                >
                                  <span>{w.word}</span>
                                  {w.censored && (
                                    <span className="px-1 rounded bg-red-600 text-[11.5px] font-bold text-white">
                                      ***
                                    </span>
                                  )}
                                </button>
                              );
                            })}
                          </div>
                        )}
                        <p className="text-[12.5px] text-slate-500 leading-relaxed">
                          Кликните по слову, чтобы перемотать и поправить текст. Ctrl+клик — запикать слово,
                          ПКМ — скрыть из субтитров.
                        </p>
                      </div>
                    </>
                  )}

                  {activeTab === "subs" && (
                    <>
                      <div className="flex flex-wrap items-center gap-1.5">
                        <button
                          type="button"
                          onClick={applyRandomPreset}
                          className="px-2.5 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.12] text-[12.5px] font-medium text-[#F3F4F6] transition-colors"
                          title="Случайно выбрать режим кадра, позицию вебки, залипалку и стиль текста"
                        >
                          Случайный пресет
                        </button>
                        <button
                          type="button"
                          onClick={applyRandomTextStyle}
                          className="px-2.5 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[12.5px] font-medium text-[#F3F4F6] transition-colors"
                          title="Случайно выбрать шрифт, цвета, обводку, подсветку, размер и позицию субтитров"
                        >
                          Случайный стиль текста
                        </button>
                      </div>

                      <div className="p-3 rounded-xl bg-[#111113] border border-white/[0.07] space-y-3">
                        <div>
                          <label className="block text-[12.5px] text-slate-400 mb-1">Режим субтитров</label>
                          <select
                            value={previewSubStyle}
                            onChange={(e) =>
                              setOverrides((prev) => ({
                                ...prev,
                                sub_style: e.target.value as StudioConfig["sub_style"],
                              }))
                            }
                            className="w-full px-2.5 py-2 rounded-lg bg-[#09090B] border border-white/[0.09] text-[13px] text-slate-100"
                          >
                            <option value="Караоке">Караоке — подсветка произносимого слова</option>
                            <option value="Фразы">Фразы — обычные короткие субтитры</option>
                            <option value="Выкл">Выкл — без субтитров</option>
                          </select>
                          <p className="mt-1 text-[12px] text-slate-500">
                            Стиль субтитров сохраняется отдельно для каждого клипа.
                          </p>
                        </div>

                        {previewSubStyle !== "Выкл" && (() => {
                          const textColor = normalizeHexColor(
                            overrides.sub_color ?? safeGlobal.sub_color,
                            "#FFFFFF"
                          );
                          const accentName = String(overrides.sub_accent ?? safeGlobal.sub_accent ?? "Жёлтый");
                          const accentFallback =
                            assets?.accents?.find((a) => a.name === accentName)?.hex || "#FFE24A";
                          const accentColor =
                            normalizeHexColor(overrides.sub_accent_color ?? safeGlobal.sub_accent_color ?? "", "") ||
                            accentFallback;
                          const outlineColor = normalizeHexColor(
                            overrides.sub_outline_color ?? safeGlobal.sub_outline_color,
                            "#000000"
                          );
                          const outlineEnabled = previewConfig.sub_outline_enabled !== false;
                          const highlightEnabled = previewConfig.sub_highlight_enabled !== false;
                          return (
                            <>
                              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                                <div>
                                  <label className="block text-[12.5px] text-slate-400 mb-1">Шрифт субтитров</label>
                                  <select
                                    value={previewSubFont}
                                    onChange={(e) =>
                                      setOverrides((prev) => ({ ...prev, sub_font: e.target.value }))
                                    }
                                    className="w-full px-2.5 py-2 rounded-lg bg-[#09090B] border border-white/[0.09] text-[13px] text-slate-100"
                                  >
                                    {fontOptions.map((font) => (
                                      <option key={font} value={font}>
                                        {font}
                                      </option>
                                    ))}
                                  </select>
                                </div>
                                <div>
                                  <div className="flex justify-between text-[12.5px] text-slate-400 mb-1">
                                    <span>Размер субтитров</span>
                                    <span className="tabular-nums text-slate-200">{previewSubSize} px</span>
                                  </div>
                                  <input
                                    type="range"
                                    min={56}
                                    max={136}
                                    step={2}
                                    value={previewSubSize}
                                    onChange={(e) =>
                                      setOverrides((prev) => ({ ...prev, sub_size: Number(e.target.value) }))
                                    }
                                    className="w-full accent-[#F4F4F5]"
                                  />
                                </div>
                              </div>

                              <div className="p-2.5 rounded-xl bg-[#09090B] border border-white/[0.08] space-y-1.5">
                                <div className="flex items-center justify-between text-[12.5px]">
                                  <span className="text-slate-400">Позиция субтитров по вертикали</span>
                                  <span className="text-[#F3F4F6] tabular-nums">
                                    {previewConfig.subtitle_y_pct == null
                                      ? "Авто"
                                      : `${Math.round(previewConfig.subtitle_y_pct)}%`}
                                  </span>
                                </div>
                                <div className="flex flex-wrap items-center gap-1.5">
                                  {([
                                    ["Авто", null],
                                    ["Сверху", 22],
                                    ["Центр", 50],
                                    ["Снизу", 78],
                                  ] as const).map(([label, value]) => (
                                    <button
                                      key={label}
                                      type="button"
                                      onClick={() =>
                                        setOverrides((prev) => ({ ...prev, subtitle_y_pct: value }))
                                      }
                                      className={`px-2 py-1 rounded-lg border text-[12.5px] transition-colors ${
                                        (previewConfig.subtitle_y_pct ?? null) === value
                                          ? "bg-[#18181B] border-white/[0.18] text-[#F3F4F6]"
                                          : "bg-[#111113] border-white/[0.06] text-[#9CA3AF] hover:text-[#F3F4F6]"
                                      }`}
                                    >
                                      {label}
                                    </button>
                                  ))}
                                </div>
                                <input
                                  type="range"
                                  min={10}
                                  max={92}
                                  step={1}
                                  value={previewConfig.subtitle_y_pct ?? 78}
                                  onChange={(e) =>
                                    setOverrides((prev) => ({
                                      ...prev,
                                      subtitle_y_pct: Number(e.target.value),
                                    }))
                                  }
                                  className="w-full accent-[#F3F4F6]"
                                  aria-label="Позиция субтитров по вертикали"
                                />
                              </div>

                              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 p-3 rounded-xl bg-[#09090B] border border-white/[0.08]">
                                <ColorPalettePicker
                                  label="Цвет текста"
                                  value={textColor}
                                  onChange={(hex) =>
                                    setOverrides((prev) => ({ ...prev, sub_color: hex }))
                                  }
                                />
                                <div
                                  className={highlightEnabled && karaokeMode ? "" : "opacity-50"}
                                  title={karaokeMode ? undefined : "Подсветка работает только в режиме «Караоке»"}
                                >
                                  <ColorPalettePicker
                                    label={karaokeMode ? "Цвет подсветки слова" : "Цвет подсветки (только караоке)"}
                                    value={accentColor}
                                    onChange={(hex) =>
                                      setOverrides((prev) => ({ ...prev, sub_accent_color: hex }))
                                    }
                                  />
                                </div>
                                <div className={outlineEnabled ? "" : "opacity-65"}>
                                  <ColorPalettePicker
                                    label="Цвет обводки"
                                    value={outlineColor}
                                    onChange={(hex) =>
                                      setOverrides((prev) => ({ ...prev, sub_outline_color: hex }))
                                    }
                                  />
                                </div>
                              </div>

                              <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
                                <label className="inline-flex items-center gap-2 text-[13px] text-[#D1D5DB] cursor-pointer">
                                  <input
                                    type="checkbox"
                                    checked={outlineEnabled}
                                    onChange={(e) =>
                                      setOverrides((prev) => ({
                                        ...prev,
                                        sub_outline_enabled: e.target.checked,
                                      }))
                                    }
                                    className="rounded accent-[#E4E4E7]"
                                  />
                                  Обводка{subtitleLabelState(outlineEnabled)}
                                </label>
                                <label
                                  className={`inline-flex items-center gap-2 text-[13px] ${
                                    karaokeMode ? "text-[#D1D5DB] cursor-pointer" : "text-slate-500 cursor-not-allowed"
                                  }`}
                                  title={karaokeMode ? undefined : "Подсветка работает только в режиме «Караоке»"}
                                >
                                  <input
                                    type="checkbox"
                                    disabled={!karaokeMode}
                                    checked={highlightEnabled}
                                    onChange={(e) =>
                                      setOverrides((prev) => ({
                                        ...prev,
                                        sub_highlight_enabled: e.target.checked,
                                      }))
                                    }
                                    className="rounded accent-[#E4E4E7] disabled:opacity-40"
                                  />
                                  Подсветка слова{subtitleLabelState(highlightEnabled)}
                                </label>
                                <label
                                  className={`inline-flex items-center gap-2 text-[13px] ${
                                    karaokeMode ? "text-[#D1D5DB] cursor-pointer" : "text-slate-500 cursor-not-allowed"
                                  }`}
                                  title={karaokeMode ? undefined : "Заглавные буквы работают только в режиме «Караоке»"}
                                >
                                  <input
                                    type="checkbox"
                                    disabled={!karaokeMode}
                                    checked={previewConfig.sub_caps !== false}
                                    onChange={(e) =>
                                      setOverrides((prev) => ({ ...prev, sub_caps: e.target.checked }))
                                    }
                                    className="rounded accent-[#E4E4E7] disabled:opacity-40"
                                  />
                                  Заглавные буквы (CAPS)
                                </label>
                              </div>
                              <p className="text-[12px] text-slate-500 leading-relaxed">
                                Цвета и тумблеры сразу видны в предпросмотре и сохраняются вместе с клипом.
                                Даже если эффект выключен, цвет запомнится до включения. Подсветка и заглавные
                                буквы работают в режиме «Караоке».
                              </p>
                            </>
                          );
                        })()}
                      </div>
                    </>
                  )}

                  {activeTab === "frame" && (
                    <>
                      <div className="p-3 rounded-xl bg-[#111113] border border-white/[0.07] space-y-2">
                        <label className="block text-[12.5px] text-slate-400">Режим кадра 9:16</label>
                        <select
                          value={String(overrides.crop_mode ?? safeGlobal.crop_mode)}
                          onChange={(e) => {
                            const mode = e.target.value as StudioConfig["crop_mode"];
                            const chosenPreset = String(
                              overrides.retention_preset ||
                                safeGlobal.retention_preset ||
                                assets?.retention_presets?.[0]?.id ||
                                ""
                            );
                            const patch: Partial<StudioConfig> =
                              mode === "split"
                                ? { crop_mode: mode, ...EMPTY_RETENTION }
                                : mode === "full_retention" || mode === "webcam_retention"
                                ? {
                                    crop_mode: mode,
                                    retention_enabled: true,
                                    retention_preset: chosenPreset,
                                    retention_video: "",
                                    retention_videos: chosenPreset ? [chosenPreset] : [],
                                  }
                                : { crop_mode: mode, ...EMPTY_RETENTION };
                            setOverrides((prev) => ({ ...prev, ...patch }));
                            if (!isRetentionMode(mode) || mode === "split") setPreviewRetention("");
                          }}
                          className="w-full px-2.5 py-2 rounded-lg bg-[#09090B] border border-white/[0.09] text-[13px] text-slate-100"
                        >
                          <option value="auto">Умный кроп — следит за лицом говорящего</option>
                          <option value="center">Центр 9:16 — быстрый кроп по центру</option>
                          <option value="blur">16:9 на размытом фоне</option>
                          <option value="split">Игра + вебка — сверху вебка, снизу экран</option>
                          <option value="webcam_retention">Вебка + залипалка — сверху вебка, снизу ролик</option>
                          <option value="webcam_blur">Вебка на размытом фоне</option>
                          <option value="full_retention">Весь кадр + залипалка — сверху видео целиком, снизу ролик</option>
                        </select>
                        <p className="text-[12px] text-slate-500">
                          Выберите, как расположить исходное видео и дополнительные слои в вертикальном кадре.
                        </p>
                      </div>

                      {isRetentionMode(String(overrides.crop_mode ?? safeGlobal.crop_mode)) && (
                        <div className="space-y-3">
                          <div className="p-3 rounded-xl bg-[#111113] border border-white/[0.07] space-y-2">
                            <label className="block text-[12.5px] text-slate-400">Залипалка</label>
                            <select
                              value={String(overrides.retention_preset ?? safeGlobal.retention_preset ?? "")}
                              onChange={(e) => {
                                const preset = e.target.value;
                                setOverrides((prev) => ({
                                  ...prev,
                                  retention_preset: preset,
                                  retention_videos: [],
                                  retention_video: "",
                                  retention_enabled: Boolean(preset),
                                }));
                                if (!preset) setPreviewRetention("");
                              }}
                              className="w-full px-2.5 py-2 rounded-lg bg-[#09090B] border border-white/[0.09] text-[13px] text-slate-100"
                            >
                              <option value="">Без залипалки</option>
                              {(assets?.retention_presets || []).map((rp) => (
                                <option key={rp.id} value={rp.id}>
                                  {rp.name}
                                </option>
                              ))}
                            </select>
                          </div>

                          {(() => {
                            const effRetVideos = overrides.retention_videos ?? safeGlobal.retention_videos;
                            const effRetVideo = String(overrides.retention_video ?? safeGlobal.retention_video ?? "random");
                            const effRetPreset = String(overrides.retention_preset ?? safeGlobal.retention_preset ?? "");
                            const effEnabled = (overrides.retention_enabled ?? safeGlobal.retention_enabled) !== false;
                            const effPct = Math.max(
                              35,
                              Math.min(65, Math.round(Number(overrides.retention_height_pct ?? safeGlobal.retention_height_pct ?? 50)))
                            );
                            const activePreview = effEnabled
                              ? previewRetention ||
                                (Array.isArray(effRetVideos) && effRetVideos.length > 0 ? String(effRetVideos[0] || "") : "") ||
                                effRetPreset ||
                                (effRetVideo !== "random" ? effRetVideo : "")
                              : "";
                            const presets = assets?.retention_presets || [];
                            return (
                              <>
                                <RetentionVideoControls
                                  compact
                                  retentionVideo={effRetVideo}
                                  retentionVideos={effRetVideos}
                                  retentionPreset={String(
                                    overrides.retention_preset ?? safeGlobal.retention_preset ?? ""
                                  )}
                                  retentionHeightPct={effPct}
                                  retentions={assets?.retentions || []}
                                  presets={presets}
                                  previewKey={activePreview}
                                  onPreviewChange={setPreviewRetention}
                                  cropMode={String(overrides.crop_mode ?? safeGlobal.crop_mode ?? "blur")}
                                  retentionEnabled={effEnabled}
                                  onChange={(patch) => setOverrides((prev) => ({ ...prev, ...patch }))}
                                  onRetentionsUpdated={onRetentionsUpdated}
                                />
                                {effEnabled && (
                                  <label className="flex items-start gap-2 p-2.5 rounded-xl bg-[#111113] border border-white/[0.07] cursor-pointer">
                                    <input
                                      type="checkbox"
                                      checked={(overrides.retention_random_start ?? safeGlobal.retention_random_start) === true}
                                      onChange={(e) =>
                                        setOverrides((prev) => ({
                                          ...prev,
                                          retention_random_start: e.target.checked,
                                        }))
                                      }
                                      className="mt-0.5 rounded accent-[#E4E4E7]"
                                    />
                                    <span>
                                      <span className="block text-[13px] font-medium text-slate-200">
                                        Случайный старт залипалки
                                      </span>
                                      <span className="block text-[12px] text-slate-500 leading-snug">
                                        Выкл: ролик всегда начинается с 0:00. Вкл: случайный момент для длинного геймплея.
                                      </span>
                                    </span>
                                  </label>
                                )}
                              </>
                            );
                          })()}

                          {isRetentionMode(String(overrides.crop_mode ?? safeGlobal.crop_mode)) &&
                            String(overrides.crop_mode ?? safeGlobal.crop_mode) !== "full_retention" &&
                            (overrides.retention_enabled ?? safeGlobal.retention_enabled) !== false &&
                            (Boolean(overrides.retention_preset ?? safeGlobal.retention_preset) ||
                              (Array.isArray(overrides.retention_videos ?? safeGlobal.retention_videos) &&
                                (overrides.retention_videos ?? safeGlobal.retention_videos)!.length > 0)) && (() => {
                              const effPct = Math.max(
                                35,
                                Math.min(65, Math.round(Number(overrides.retention_height_pct ?? safeGlobal.retention_height_pct ?? 50)))
                              );
                              return (
                                <div className="p-3 rounded-xl bg-[#111113] border border-white/[0.07] space-y-1">
                                  <div className="flex items-center justify-between text-[12.5px] text-[#9CA3AF]">
                                    <span>Высота залипалки</span>
                                    <span className="tabular-nums text-[#F3F4F6]">{effPct}%</span>
                                  </div>
                                  <input
                                    type="range"
                                    min={35}
                                    max={65}
                                    step={1}
                                    value={effPct}
                                    onChange={(e) =>
                                      setOverrides((prev) => ({
                                        ...prev,
                                        retention_height_pct: Number(e.target.value),
                                      }))
                                    }
                                    className="w-full accent-[#F3F4F6]"
                                  />
                                </div>
                              );
                            })()}
                        </div>
                      )}

                      {retentionError && (
                        <div className="rounded-xl border border-[#E57373]/35 bg-[#18181B] px-3 py-2 text-[12.5px] text-[#E57373] leading-relaxed">
                          {retentionError}
                        </div>
                      )}

                      <div className="p-3 rounded-xl bg-[#111113] border border-white/[0.07] space-y-2">
                        <label className="block text-[12.5px] text-slate-400">Уникализация</label>
                        <select
                          value={String(overrides.uniquify_mode ?? safeGlobal.uniquify_mode ?? "off")}
                          onChange={(e) =>
                            setOverrides((prev) => ({
                              ...prev,
                              uniquify_mode: e.target.value as StudioConfig["uniquify_mode"],
                            }))
                          }
                          className="w-full px-2.5 py-2 rounded-lg bg-[#09090B] border border-white/[0.09] text-[13px] text-slate-100"
                        >
                          <option value="off">Выкл — без изменений</option>
                          <option value="light">Лёгкая (с авто-зумом)</option>
                          <option value="light_no_zoom">Лёгкая (без зума)</option>
                        </select>
                        <p className="text-[12px] text-slate-500 leading-snug">
                          Меняет технические параметры файла, чтобы ролик меньше походил на исходный рендер.
                        </p>
                      </div>

                      <BannerControls
                        compact
                        value={overrides}
                        fallback={safeGlobal}
                        banners={Array.isArray(assets?.banners) ? assets.banners : []}
                        onChange={(patch) => setOverrides((prev) => ({ ...prev, ...patch }))}
                      />

                      {safeGlobal.source_mode === "movies" && (
                        <div className="p-3 rounded-xl bg-[#111113] border border-white/[0.07] space-y-2.5">
                          <div className="flex items-center justify-between gap-2">
                            <span className="text-[13px] font-medium text-[#F4F4F5]">Плашка «Часть N»</span>
                            <label className="inline-flex items-center gap-2 text-[12.5px] text-slate-300 cursor-pointer">
                              <input
                                type="checkbox"
                                checked={(overrides.part_badge_enabled ?? safeGlobal.part_badge_enabled) !== false}
                                onChange={(e) =>
                                  setOverrides((prev) => ({
                                    ...prev,
                                    part_badge_enabled: e.target.checked,
                                    movie_part_badge: e.target.checked,
                                  }))
                                }
                                className="rounded"
                              />
                              Показывать
                            </label>
                          </div>
                          {(overrides.part_badge_enabled ?? safeGlobal.part_badge_enabled) !== false && (
                            <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                              <div>
                                <label className="block text-[12px] text-slate-400 mb-1">Текст</label>
                                <input
                                  type="text"
                                  value={String(overrides.part_badge_prefix ?? safeGlobal.part_badge_prefix ?? "Часть")}
                                  onChange={(e) =>
                                    setOverrides((prev) => ({ ...prev, part_badge_prefix: e.target.value }))
                                  }
                                  className="w-full px-2 py-1.5 rounded-lg bg-[#09090B] border border-white/[0.08] text-[12.5px] text-[#F4F4F5]"
                                />
                              </div>
                              <div>
                                <label className="block text-[12px] text-slate-400 mb-1">Номер</label>
                                <input
                                  type="number"
                                  min={1}
                                  value={Number(overrides.part_badge_number ?? safeGlobal.part_start_number ?? 1)}
                                  onChange={(e) =>
                                    setOverrides((prev) => ({
                                      ...prev,
                                      part_badge_number: Math.max(1, Number(e.target.value) || 1),
                                    }))
                                  }
                                  className="w-full px-2 py-1.5 rounded-lg bg-[#09090B] border border-white/[0.08] text-[12.5px] text-[#F4F4F5] tabular-nums"
                                />
                              </div>
                              <div>
                                <div className="flex justify-between text-[12px] text-slate-400 mb-1 tabular-nums">
                                  <span>Позиция Y</span>
                                  <span>{Number(overrides.part_badge_y ?? safeGlobal.part_badge_y ?? 140)}</span>
                                </div>
                                <input
                                  type="range"
                                  min={40}
                                  max={1750}
                                  step={10}
                                  value={Number(overrides.part_badge_y ?? safeGlobal.part_badge_y ?? 140)}
                                  onChange={(e) =>
                                    setOverrides((prev) => ({ ...prev, part_badge_y: Number(e.target.value) }))
                                  }
                                  className="w-full"
                                />
                              </div>
                            </div>
                          )}
                        </div>
                      )}
                    </>
                  )}

                  {activeTab === "hook" && (
                    <>
                      <div className="p-3 rounded-xl bg-[#111113] border border-white/[0.07] space-y-3">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div>
                            <div className="text-[13px] font-medium text-slate-200">Картинка поверх клипа</div>
                            <div className="text-[12px] text-slate-500">
                              PNG / JPG / WEBP. Можно вставить скриншот из буфера через Ctrl + V.
                            </div>
                          </div>
                          <div className="flex items-center gap-1.5">
                            <input
                              ref={overlayFileRef}
                              type="file"
                              accept=".png,.jpg,.jpeg,.webp,image/png,image/jpeg,image/webp"
                              className="hidden"
                              onChange={(e) => {
                                const file = e.currentTarget.files?.[0];
                                e.currentTarget.value = "";
                                if (file) void uploadOverlayFile(file);
                              }}
                            />
                            <button
                              type="button"
                              disabled={overlayBusy || !projectId}
                              onClick={() => overlayFileRef.current?.click()}
                              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[12.5px] text-slate-200 disabled:opacity-40"
                            >
                              {overlayBusy ? (
                                <Loader2 className="w-3.5 h-3.5 animate-spin" />
                              ) : (
                                <ImagePlus className="w-3.5 h-3.5" />
                              )}
                              Загрузить
                            </button>
                            <button
                              type="button"
                              onClick={() => {
                                setOverrides((prev) => ({ ...prev, overlay_image_path: null }));
                                setOverlayPreviewUrl(null);
                              }}
                              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[12.5px] text-slate-400 hover:text-[#E57373]"
                            >
                              <Trash2 className="w-3.5 h-3.5" />
                              Убрать
                            </button>
                          </div>
                        </div>
                        <div className="flex flex-wrap items-center gap-2 text-[12px] text-slate-500">
                          <ClipboardPaste className="w-3.5 h-3.5" />
                          Подсказка: картинку можно перетащить мышкой по превью.
                        </div>
                        <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                          <div>
                            <div className="flex justify-between text-[12px] text-slate-400 mb-1">
                              <span>Размер</span>
                              <span className="tabular-nums text-slate-200">
                                {Math.round(Number(previewConfig.overlay_scale ?? 0.65) * 100)}%
                              </span>
                            </div>
                            <input
                              type="range"
                              min={15}
                              max={100}
                              step={1}
                              value={Math.round(Number(previewConfig.overlay_scale ?? 0.65) * 100)}
                              onChange={(e) =>
                                setOverrides((prev) => ({
                                  ...prev,
                                  overlay_scale: Number(e.target.value) / 100,
                                }))
                              }
                              className="w-full accent-[#F4F4F5]"
                            />
                          </div>
                          <div>
                            <label className="block text-[12px] text-slate-400 mb-1">Показывать с (сек)</label>
                            <input
                              type="number"
                              min={0}
                              max={durationSec}
                              step={0.1}
                              value={previewConfig.overlay_start ?? ""}
                              onChange={(e) =>
                                setOverrides((prev) => ({
                                  ...prev,
                                  overlay_start:
                                    e.target.value.trim() === "" ? null : Number(e.target.value),
                                }))
                              }
                              placeholder="с начала клипа"
                              className="w-full px-2 py-1.5 rounded-lg bg-[#09090B] border border-white/[0.08] text-[12.5px] text-slate-100"
                            />
                          </div>
                          <div>
                            <label className="block text-[12px] text-slate-400 mb-1">Показывать до (сек)</label>
                            <input
                              type="number"
                              min={0}
                              max={durationSec}
                              step={0.1}
                              value={previewConfig.overlay_end ?? ""}
                              onChange={(e) =>
                                setOverrides((prev) => ({
                                  ...prev,
                                  overlay_end:
                                    e.target.value.trim() === "" ? null : Number(e.target.value),
                                }))
                              }
                              placeholder="до конца клипа"
                              className="w-full px-2 py-1.5 rounded-lg bg-[#09090B] border border-white/[0.08] text-[12.5px] text-slate-100"
                            />
                          </div>
                        </div>
                        {overlayError && (
                          <div className="text-[12.5px] text-[#E57373] bg-[#18181B] border border-white/[0.07] rounded-lg px-3 py-2">
                            {overlayError}
                          </div>
                        )}
                      </div>

                      <HookControls
                        compact
                        mode="editor"
                        value={overrides}
                        fallback={safeGlobal}
                        fonts={Array.isArray(assets?.fonts) ? assets.fonts : undefined}
                        onChange={(patch) => setOverrides((prev) => ({ ...prev, ...patch }))}
                      />

                      <AiClipCopyPanel
                        aiEnabled={aiEnabled}
                        transcript={clipTranscript}
                        onPickHook={(hook) =>
                          setOverrides((prev) => ({ ...prev, hook_text: hook, hook_enabled: true }))
                        }
                      />
                    </>
                  )}
                </div>

              </div>
            </div>
          </div>
        )}

        {/* Always-visible footer actions */}
        <div className="modal-compact-foot px-4 py-3 border-t border-white/[0.07] bg-[#111113] space-y-2">
          {!loadFailed && (validationMessage || error) ? (
            <div className="text-[12.5px] text-[#E57373] bg-[#18181B] border border-[#E57373]/30 rounded-lg px-3 py-2 leading-relaxed">
              {validationMessage || error}
            </div>
          ) : !loadFailed && notice ? (
            <div className="text-[12.5px] text-[#D4D4D8] bg-[#18181B] border border-white/[0.07] rounded-lg px-3 py-1.5 leading-relaxed">
              {notice}
            </div>
          ) : null}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              {onApplyToAll && (
                <button
                  type="button"
                  disabled={saving || loading || Boolean(validationMessage)}
                  onClick={async () => {
                    setSaving(true);
                    setError("");
                    try {
                      await onApplyToAll(overrides);
                      onClose();
                    } catch (e) {
                      setError(e instanceof Error ? e.message : String(e));
                    } finally {
                      setSaving(false);
                    }
                  }}
                  className="px-3 py-1.5 rounded-lg text-[12.5px] font-medium bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-slate-200 disabled:opacity-40 transition"
                  title="Применить только оформление (цвета, шрифт, эффекты) к остальным клипам"
                >
                  Оформление ко всем клипам
                </button>
              )}
              <span
                className={`text-[12.5px] ${isDirty ? "text-[#FBBF24]" : "text-slate-500"}`}
                title="Изменения сохраняются кнопками ниже"
              >
                {isDirty ? "● Есть несохранённые изменения" : "Изменений нет"}
              </span>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={onClose}
                className="px-3.5 py-1.5 rounded-lg text-[12.5px] font-medium bg-[#1A1E2B] hover:bg-[#23283A] border border-[#2B3248] text-slate-300 transition"
              >
                Отмена
              </button>
              <button
                type="button"
                disabled={saving || loading || Boolean(validationMessage)}
                onClick={() => handleSave(false)}
                className="px-3.5 py-1.5 rounded-lg text-[12.5px] font-medium bg-[#1B2235] hover:bg-[#252E47] border border-[#2F3A56] text-slate-100 disabled:opacity-40 flex items-center gap-1.5 transition"
              >
                <Check className="w-3.5 h-3.5" />
                Сохранить
              </button>
              <button
                type="button"
                disabled={saving || loading || Boolean(validationMessage)}
                onClick={() => handleSave(true)}
                className="px-4 py-1.5 rounded-lg text-[12.5px] font-semibold bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] disabled:opacity-40 flex items-center gap-1.5 transition"
              >
                {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RefreshCw className="w-3.5 h-3.5" />}
                Сохранить и перерендерить
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
