import { Layers, Timeline, useHistory, clamp } from "./EditTools";
import { Undo2, Redo2, Repeat, Magnet, Scan, Maximize2, ZoomIn, Camera, Monitor, Subtitles, Type, Image, MessageSquare } from "lucide-react";
import "./editor.css";
type Tab="text"|"subs"|"frame"|"hook"|"motion"|"layers"|"sound"|"banner"|"image";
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
import { useDialog } from "../hooks/useDialog";
import { ScreenFocusEditor } from "./ScreenFocusEditor";
import { WebcamPickerModal } from "./WebcamPickerModal";
import { subtitleCues } from "../utils/clipPreview";
import { api } from "../api";
import type { AssetsInfo, Clip, ClipWord, MusicTrack, StudioConfig } from "../types";
import { isProfaneRu } from "../utils/profanity";
import {
  EMPTY_RETENTION,
  isRetentionMode,
  normalizeHexColor,
  normalizeStudioConfig,
  retentionValidationError,
} from "../utils/configNorm";
import { BannerControls } from "./BannerControls";
import { HyperframesControls } from "./HyperframesControls";
import { HyperframesEventsEditor } from "./HyperframesEventsEditor";
import { ClipLivePreview } from "./ClipLivePreview";
import { HookControls } from "./HookControls";
import { MusicControls } from "./MusicControls";
import { RetentionVideoControls } from "./RetentionVideoControls";
import { AiClipCopyPanel } from "./AiClipCopyPanel";
import { ColorPalettePicker } from "./ColorPalettePicker";
import { randomFullPresetPatch, randomTextStyle } from "../utils/textStyleRandomizer";

interface Props {
  clipId: string | null;
  globalConfig: StudioConfig;
  projectConfig?: Partial<StudioConfig> | null;
  projectSource?: string;
  projectSourceMode?: string | null;
  assets?: AssetsInfo | null;
  aiEnabled?: boolean;
  onClose: () => void;
  onSaved: (clip: Clip, rerendering: boolean) => void;
  onApplyToAll?: (overrides: Partial<StudioConfig>) => Promise<void>;
  onRetentionsUpdated?: (items: AssetsInfo["retentions"]) => void;
  onMusicUpdated?: (items: MusicTrack[]) => void;
}

function cropPreviewKey(cfg: Partial<StudioConfig>): string {
  return JSON.stringify({
    crop_mode: cfg.crop_mode ?? null,
    webcam_region: cfg.webcam_region,
    screen_region: cfg.screen_region ?? null,
    webcam_locked: cfg.webcam_locked,
    retention_enabled: cfg.retention_enabled ?? null,
    retention_preset: cfg.retention_preset ?? null,
    retention_videos: cfg.retention_videos ?? null,
    retention_height_pct: cfg.retention_height_pct ?? null,
  });
}

function fmtMmSsDec(seconds: number): string {
  const s = Math.round(Math.max(0, seconds) * 10) / 10;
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

const CLIP_MIN_DURATION_SEC = 3;
const CLIP_BOUNDARY_ADJUST_LIMIT_SEC = 60;

export const ClipEditorModal: React.FC<Props> = ({
  clipId,
  globalConfig,
  projectConfig,
  projectSource = "",
  projectSourceMode,
  assets,
  aiEnabled = false,
  onClose,
  onSaved,
  onApplyToAll,
  onRetentionsUpdated,
  onMusicUpdated,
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
  const [large,setLarge]=useState(false);
  const [detail,setDetail]=useState<[number,number]|null>(null);
  const [snap,setSnap]=useState(true);
  const [guides,setGuides]=useState(false);
  const [loop,setLoop]=useState(false);
  const [selected,setSelected]=useState("");
  const originalImage=useRef<string|null>(null);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [activeTab, setActiveTab] = useState<Tab>("text");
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
  const [overrides, replaceOverrides] = useState<Partial<StudioConfig>>({});
  const setOverrides = (action: React.SetStateAction<Partial<StudioConfig>>) =>
    replaceOverrides((prev) => {
      if (typeof action !== "function") return action;
      const next = action(prev);
      const changed = Object.keys(next).filter(
        (k) => next[k as keyof StudioConfig] !== prev[k as keyof StudioConfig],
      );
      return {
        ...next,
        ...(changed.some((k) => k.startsWith("hook_")) ? { edit_hook: true } : {}),
        ...(changed.some((k) => /^sub_|^subtitle_/.test(k)) ? { edit_sub: true } : {}),
      };
    });
  const [previewRetention, setPreviewRetention] = useState<string>("");
  const [frames, setFrames] = useState<string[]>([]);
  const [videoUrl, setVideoUrl] = useState<string | null>(null);
  const [sourceVideoUrl, setSourceVideoUrl] = useState<string | null>(null);
  const [useSourceVideo, setUseSourceVideo] = useState(true);
  const [projectId, setProjectId] = useState("");
  const [overlayPreviewUrl, setOverlayPreviewUrl] = useState<string | null>(null);
  const [pendingOverlay, setPendingOverlay] = useState<File | null>(null);
  const overlayFileRef = useRef<HTMLInputElement | null>(null);
  const [webcamTime, setWebcamTime] = useState<number | null>(null);
  const webcamOpen = webcamTime !== null;
  const uploadedOverlay = useRef<{ file: File; path: string } | null>(null);
  const [savedSpeed,setSavedSpeed]=useState(1);
  const [clipHook, setClipHook] = useState("");
  useEffect(() => {
    uploadedOverlay.current = null;
    if (!clipId || !pendingOverlay) return;
    const url = URL.createObjectURL(pendingOverlay);
    setOverlayPreviewUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [clipId, pendingOverlay]);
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
  const [playing, setPlaying] = useState(false);
  const [playTimeProj, setPlayTimeProj] = useState(0);

  const [selectedWordIdx, setSelectedWordIdx] = useState<number | null>(null);
  const [editingWordIdx, setEditingWordIdx] = useState<number | null>(null);
  const [editingWordText, setEditingWordText] = useState("");

  useEffect(() => {
    if (!clipId) {
      setPendingOverlay(null);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setError("");
    setNotice("");
    setFrames([]);
    setSelectedWordIdx(null);
    setEditingWordIdx(null);
    setPlaying(false);
    setPreviewRetention("");
    setPendingOverlay(null);
    setWebcamTime(null);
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
        setClipHook(data.clip.hook_text || "");
        setSelected("");setDetail(null);setLarge(false);
        setStartSec(data.start_sec);
        setEndSec(data.end_sec);
        setStartText(fmtMmSsDec(data.start_sec));
        setEndText(fmtMmSsDec(data.end_sec));
        setMinStart(data.min_start);
        setMaxEnd(data.max_end);
        setFragOffset(data.frag_offset || 0);
        setWords(loadedWords);
        setOverrides(loadedOv);setSavedSpeed(loadedOv.clip_speed||1);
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
        originalImage.current=data.overlay_image_url||null; setOverlayPreviewUrl(originalImage.current);
        // Для живого превью (цвета/субтитры/слои) предпочитаем исходник ±60 с:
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

  const currentSnapshot = useMemo(
    () => JSON.stringify({ title, startSec, endSec, words, overrides }),
    [title, startSec, endSec, words, overrides]
  );
  const isDirty = !loading && Boolean(initialSnapshotRef.current) &&
    (Boolean(pendingOverlay) || currentSnapshot !== initialSnapshotRef.current);
  const closeEditor = () => {
    if (!saving && (!isDirty || window.confirm("Закрыть редактор и потерять несохранённые изменения?"))) {
      onClose();
    }
  };
  const dialogRef = useDialog(Boolean(clipId), () => {
    if (!webcamOpen && editingWordIdx === null) closeEditor();
  });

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
  // выбранному диапазону, переключаемся на исходник ±60 с.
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
      : Math.max(0, (clamped - startSec)/savedSpeed);
    if (Number.isFinite(mediaTarget)) {
      v.currentTime = mediaTarget;
    }
  };

  const handleTimeUpdate = () => {
    const v = videoRef.current;
    if (!v) return;
    const projT =
      useSourceVideo && sourceVideoUrl
        ? v.currentTime + fragOffset
        : v.currentTime*savedSpeed + startSec;
    setPlayTimeProj(projT);
    if (useSourceVideo && sourceVideoUrl && projT >= endSec && !v.paused) {
      if(loop){syncSeek(startSec);return}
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

  const nudgeBoundary = (edge: "left" | "right", delta: number) => {
    if (edge === "left") {
      const next = Math.max(minStart, Math.min(endSec - CLIP_MIN_DURATION_SEC, startSec + delta));
      setStartSec(Number(next.toFixed(3)));
      setStartText(fmtMmSsDec(next));
      syncSeek(next);
    } else {
      const next = Math.min(maxEnd, Math.max(startSec + CLIP_MIN_DURATION_SEC, endSec + delta));
      setEndSec(Number(next.toFixed(3)));
      setEndText(fmtMmSsDec(next));
    }
  };

  const resetBoundary = (edge: "left" | "right") => {
    const original = initialBoundsRef.current;
    if (!original) return;
    if (edge === "left") {
      const next = Math.max(minStart, Math.min(endSec - CLIP_MIN_DURATION_SEC, original.start));
      setStartSec(Number(next.toFixed(3)));
      setStartText(fmtMmSsDec(next));
      syncSeek(next);
    } else {
      const next = Math.min(maxEnd, Math.max(startSec + CLIP_MIN_DURATION_SEC, original.end));
      setEndSec(Number(next.toFixed(3)));
      setEndText(fmtMmSsDec(next));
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
      const next = Math.max(minStart, Math.min(endSec - CLIP_MIN_DURATION_SEC, val));
      setStartSec(next);
      setStartText(fmtMmSsDec(next));
      syncSeek(next);
    } else {
      const next = Math.min(maxEnd, Math.max(startSec + CLIP_MIN_DURATION_SEC, val));
      setEndSec(next);
      setEndText(fmtMmSsDec(next));
    }
  };

  const previewConfig = useMemo(() => {
    const merged = normalizeStudioConfig({ ...safeGlobal, ...overrides });
    if ("subtitle_y_pct" in overrides) {
      merged.subtitle_y_pct = overrides.subtitle_y_pct ?? null;
    }
    return merged;
  }, [safeGlobal, overrides]);
  const musicLimit=59*Math.min(1,previewConfig.clip_speed??1);
  const musicActive = Boolean(String(previewConfig.music_file || "").trim());
  useEffect(() => {
    if (!musicActive) return;
    if (endSec - startSec > musicLimit + 1e-6) {
      const nextEnd = Math.min(maxEnd, Number((startSec + musicLimit).toFixed(3)));
      setEndSec(nextEnd);
      setEndText(fmtMmSsDec(nextEnd));
      setNotice(
        "С музыкой итоговое видео ограничено 59 секундами."
      );
    }
  }, [musicActive, musicLimit, startSec, endSec, maxEnd]);

  const cues = useMemo(
    () => subtitleCues(words, startSec, endSec, previewConfig.sub_style === "Караоке", previewConfig.hf_enabled),
    [words, startSec, endSec, previewConfig.sub_style, previewConfig.hf_enabled]
  );
  const liveSubtitleWords = useMemo(() => {
    const cue = cues.find(c => playTimeProj >= c.start && playTimeProj < c.end);
    // ASS \k keeps the accent colour on all words already sung.
    return cue?.words.map(w => ({ ...w, active: playTimeProj >= w.start && (!previewConfig.hf_enabled || playTimeProj < w.end) })) ?? [];
  }, [cues, playTimeProj, previewConfig.hf_enabled]);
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
      return "Укажите начало показа картинки в секундах от нуля.";
    }
    if (end !== null && (!Number.isFinite(end) || end < 0)) {
      return "Укажите конец показа картинки в секундах от нуля.";
    }
    if (start !== null && end !== null && start >= end) {
      return "Картинка должна исчезнуть позже, чем появится.";
    }
    return null;
  }, [overrides.overlay_start, overrides.overlay_end, safeGlobal.overlay_start, safeGlobal.overlay_end]);

  const selectOverlay = useCallback((file: File) => {
    if (!["image/png", "image/jpeg", "image/webp"].includes(file.type)) {
      setError("Поддерживаются только PNG, JPG и WEBP.");
      return;
    }
    if (file.size > 15 * 1024 * 1024) {
      setError("Картинка должна быть не больше 15 МБ.");
      return;
    }
    setError("");
    setPendingOverlay(file);
    if (sourceVideoUrl) setUseSourceVideo(true);
    setNotice("Картинка выбрана. Сохраните изменения, чтобы добавить её к клипу.");
  }, [sourceVideoUrl]);

  const prepareOverrides = async () => {
    if (!pendingOverlay || !clipId) return overrides;
    if (uploadedOverlay.current?.file !== pendingOverlay) {
      const { path } = await api.uploadClipOverlay(projectId, clipId, pendingOverlay, true);
      uploadedOverlay.current = { file: pendingOverlay, path };
    }
    return { ...overrides, overlay_image_path: uploadedOverlay.current.path };
  };

  useEffect(() => {
    if (!clipId || !projectId || webcamOpen || saving) return;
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
      selectOverlay(file);
      setActiveTab("image");
    };
    window.addEventListener("paste", onPaste);
    return () => window.removeEventListener("paste", onPaste);
  }, [clipId, projectId, webcamOpen, saving, selectOverlay]);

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
    const matches = words.filter(w => w.end > startSec && w.start < endSec && isProfaneRu(w.word));
    const count = matches.length;
    const flagged = new Set(matches);
    setWords(words.map(w => flagged.has(w) ? { ...w, censored: true } : w));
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
    if (!clipId || !projectId || saving) return;
    let targetEndSec = endSec;
    if (musicActive && targetEndSec - startSec > musicLimit + 1e-6) {
      targetEndSec = Math.min(maxEnd, Number((startSec + musicLimit).toFixed(3)));
      setEndSec(targetEndSec);
      setEndText(fmtMmSsDec(targetEndSec));
      setNotice(
        "С музыкой итоговое видео ограничено 59 секундами."
      );
    }
    if (retentionError) {
      setError(retentionError);
      return;
    }
    if (overlayError) {
      setError(overlayError);
      return;
    }
    if (targetEndSec - startSec < CLIP_MIN_DURATION_SEC) {
      setError(`Длительность клипа должна быть минимум ${CLIP_MIN_DURATION_SEC} секунды.`);
      return;
    }
    setSaving(true);
    setError("");
    try {
      const prepared = await prepareOverrides();
      if (rerender) {
        const isMovies = safeGlobal.source_mode === "movies";
        // Отправляем только разреженные overrides клипа, а не весь глобальный конфиг:
        // иначе после перерендера клип перестаёт наследовать настройки проекта.
        const rerenderOverrides: Partial<StudioConfig> = {
          ...prepared,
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
          end_sec: targetEndSec,
          words,
        });
        onSaved(res.clip, true);
      } else {
        const res = await api.patchClip(clipId, {
          title: title.trim(),
          start_sec: startSec,
          end_sec: targetEndSec,
          words,
          overrides: prepared,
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

  const patch = (v: Partial<StudioConfig>) => setOverrides((prev) => ({ ...prev, ...v }));
  const choose = (id: string) => {
    const tab: Tab = id.startsWith("ai")
      ? "motion"
      : id.startsWith("title")
        ? "layers"
        : id === "camera" || id === "screen"
          ? "frame"
          : (id as Tab);
    setActiveTab(tab);
    setSelected(id);
    requestAnimationFrame(() => {
      const body = dialogRef.current?.querySelector<HTMLElement>("[data-dialog-scroll]");
      body?.scrollTo(0, 0);
      const item = body?.querySelector('[data-layer="' + id + '"]');
      if (body && item) {
        const bounds = body.getBoundingClientRect();
        body.scrollTop =
          ((item.getBoundingClientRect().top - bounds.top) * body.offsetHeight) / bounds.height - 12;
      }
    });
  };
  const draft = useMemo(
    () => ({ title, startSec, endSec, words, overrides, pendingOverlay }),
    [title, startSec, endSec, words, overrides, pendingOverlay],
  );
  const history = useHistory(draft, Boolean(clipId && projectId && !loading), (d) => {
    setTitle(d.title);
    setWords(d.words);
    setOverrides(d.overrides);
    setPendingOverlay(d.pendingOverlay);
    if (!d.pendingOverlay)
      setOverlayPreviewUrl(d.overrides.overlay_image_path === null ? null : originalImage.current);
    setStartSec(d.startSec);
    setEndSec(d.endSec);
    setStartText(fmtMmSsDec(d.startSec));
    setEndText(fmtMmSsDec(d.endSec));
    setEditingWordIdx(null);
    setSelectedWordIdx(null);
    syncSeek(clamp(playTimeProj, d.startSec, d.endSec));
  });
  const speed = previewConfig.clip_speed ?? 1;
  useEffect(() => {
    if (detail && (startSec < detail[0] || endSec > detail[1])) setDetail(null);
  }, [startSec, endSec, detail]);
  useEffect(() => {
    dialogRef.current
      ?.querySelectorAll<HTMLVideoElement>(".cut-stage video:not([loop])")
      .forEach((v) => (v.playbackRate = useSourceVideo ? speed : 1));
  }, [speed, useSourceVideo, loading, previewConfig.crop_mode, previewConfig.webcam_locked]);
  useEffect(() => {
    if (!clipId || webcamOpen || saving) return;
    const key = (e: KeyboardEvent) => {
      if (e.isComposing) return;
      if ((e.ctrlKey || e.metaKey) && e.code === "KeyZ" && editingWordIdx === null) {
        e.preventDefault();
        history.step(e.shiftKey ? 1 : -1);
      } else if (
        e.code === "Space" &&
        !(e.target instanceof Element && e.target.closest("button,input,textarea,select"))
      ) {
        e.preventDefault();
        togglePlay();
      }
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  });
  if (!clipId) return null;

  const durationSec = Math.max(0, endSec - startSec);
  const selectedWord = selectedWordIdx !== null ? words[selectedWordIdx] : null;
  const censoredCount = words.filter(
    (w) => w.censored && w.end > startSec && w.start < endSec
  ).length;

  const validationMessage =
    retentionError ||
    overlayError ||
    (endSec - startSec < CLIP_MIN_DURATION_SEC ? `Длительность клипа должна быть минимум ${CLIP_MIN_DURATION_SEC} секунды.` : "");
  const fontOptions =
    Array.isArray(assets?.fonts) && assets.fonts.length > 0
      ? assets.fonts
      : ["Montserrat ExtraBold", "Arial", "Impact", "Segoe UI", "Verdana"];
  const previewSubStyle = String(overrides.sub_style ?? safeGlobal.sub_style ?? "Караоке");
  const previewSubFont = String(overrides.sub_font ?? safeGlobal.sub_font ?? "Montserrat ExtraBold");
  const karaokeMode = previewSubStyle === "Караоке" || Boolean(previewConfig.hf_enabled);
  const loadFailed = !loading && !initialSnapshotRef.current && Boolean(error);
  const previewSubSize = Math.max(56, Math.min(136, Math.round(Number(previewConfig.sub_size ?? 96))));
  const tabs: Array<{ id: Tab; label: string; hint: string }> = [
    { id: "text", label: "Текст и слова", hint: "Время и правка слов" },
    { id: "subs", label: "Субтитры", hint: "Стиль, шрифт, цвета и эффекты" },
    { id: "frame", label: "Кадр и фон", hint: "Режим, вебка и залипалка" },
    { id: "hook", label: "Хук", hint: "Плашка, текст и изображение" },
    {id:"layers",label:"Титры",hint:"Надписи с независимым временем"},
    {id:"sound",label:"Звук",hint:"Музыка и скорость"},
    {id:"banner",label:"Баннер",hint:"Баннер и звук вставки"},
    {id:"image",label:"Фото",hint:"Изображение поверх клипа"},
    { id: "motion", label: "Плашки", hint: "HyperFrames, анимация и SFX" },
  ];
  const hfEvents = previewConfig.hf_overlay_events || [];
  const subtitleLabelState = (enabled: boolean) => (enabled ? " · вкл" : " · выкл");

  return (
    <div className="fixed inset-0 z-50 bg-bg0 flex">
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-label="Редактор клипа"
        className="cut-editor w-full h-full bg-bg1 shadow-none flex flex-col overflow-hidden modal-surface"
      >
        {/* Header */}
        <div className="modal-compact-head shrink-0 px-4 py-3 border-b border-line flex items-center justify-between gap-3">
          <div className="flex items-center gap-2.5 min-w-0 flex-1">
            <Pencil className="w-4 h-4 text-text shrink-0" />
            <span className="text-sm font-semibold text-text shrink-0">Изменить клип</span>
            <input
              type="text"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="Название клипа"
              aria-label="Название клипа"
              disabled={loading || saving || !projectId}
              className="ml-2 min-w-0 flex-1 max-w-sm bg-bg0 border border-line focus:border-accent rounded-lg px-2.5 py-1 text-[13px] text-text outline-none"
            />
          </div>
          <button title="Отменить · Ctrl+Z" disabled={!history.undo||saving} onClick={()=>history.step(-1)}><Undo2 size={17}/></button>
          <button title="Повторить · Ctrl+Shift+Z" disabled={!history.redo||saving} onClick={()=>history.step(1)}><Redo2 size={17}/></button>
          <button title="Увеличить холст" aria-pressed={large} onClick={()=>setLarge(!large)}><Maximize2 size={17}/></button>
          <button title="Приблизить шкалу к границам клипа" aria-pressed={!!detail} onClick={()=>setDetail(detail?null:[Math.max(minStart,startSec-1),Math.min(maxEnd,endSec+1)])}><ZoomIn size={17}/></button>
          <button title="Привязка к центру и безопасным полям" aria-pressed={snap} onClick={()=>setSnap(!snap)}><Magnet size={17}/></button>
          <button title="Безопасные поля TikTok, Reels и Shorts" aria-pressed={guides} onClick={()=>setGuides(!guides)}><Scan size={17}/></button>
          <button title="Зациклить выделение" aria-pressed={loop} onClick={()=>setLoop(!loop)}><Repeat size={17}/></button>
          <button
            type="button"
            disabled={saving}
            onClick={closeEditor}
            className="p-1 rounded-lg text-text2 hover:text-text hover:bg-raised transition shrink-0"
            aria-label="Закрыть редактор"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {loading ? (
          <div className="p-12 flex items-center justify-center gap-2 text-[13px] text-text2">
            <Loader2 className="w-5 h-5 animate-spin text-text" />
            Загружаю редактор клипа и расшифровку…
          </div>
        ) : loadFailed ? (
          <div className="p-8 flex flex-col items-center justify-center gap-3 text-center">
            <div className="text-[13px] text-danger max-w-lg leading-relaxed">{error}</div>
            <button
              type="button"
              onClick={() => {
                setError("");
                setReloadTick((v) => v + 1);
              }}
              className="px-3.5 py-1.5 rounded-lg bg-card hover:bg-raised border border-line-strong text-[13px] font-medium text-text"
            >
              Повторить загрузку
            </button>
          </div>
        ) : (
          <fieldset disabled={saving} className={"cut-work"+(large?" focus-canvas":"")}>
            <div className="cut-stage">
                <ClipLivePreview
                  config={previewConfig} tools={{select:choose,selected,snap,guides}}
                  assets={assets ?? null}
                  previewRetention={previewRetention || undefined}
                  videoUrl={activePlayerUrl}
                  videoRef={videoRef}
                  onVideoTimeUpdate={handleTimeUpdate}
                  onVideoLoaded={() => {
                    setPlaying(false);
                    syncSeek(Math.max(startSec, Math.min(endSec, playTimeProj)));
                  }}
                  onVideoEnded={() => {if(loop){syncSeek(startSec);void videoRef.current?.play()}else setPlaying(false)}}
                  isReadyClipVideo={Boolean(!useSourceVideo && videoUrl)}
                  liveSubtitleWords={liveSubtitleWords}
                  sampleHookText={previewConfig.hook_text?.trim() || clipHook}
                  overlayImageUrl={overlayPreviewUrl}
                  previewTimeSec={playTimeProj - startSec}
                  onOverlayPositionChange={saving ? undefined : (x, y) =>
                    setOverrides((prev) => ({ ...prev, overlay_x: x, overlay_y: y }))
                  }
                  onChange={saving ? undefined : patch => setOverrides(prev => ({ ...prev, ...patch }))}
                />

                <nav className="cut-rail" aria-label="Слои клипа">
                  <strong>Слои</strong>
                  {([
                    ["frame","Кадр",Monitor],["subs","Субтитры",Subtitles],["hook","Хук",MessageSquare],
                    ["layers","Титры",Type],["image","Фото",Image],["motion","Плашки",Scan]
                  ] as const).map(([id,label,Icon])=><button key={id} aria-pressed={activeTab===id} onClick={()=>{
                    if(id==="hook")syncSeek(startSec);
                    if(id==="motion"&&hfEvents.length)syncSeek(startSec+hfEvents[0].start_sec);
                    if(id==="layers"&&previewConfig.text_layers?.length)syncSeek(startSec+previewConfig.text_layers[0].start_sec);
                    choose(id);
                  }}><Icon size={15}/>{label}</button>)}
                  {previewConfig.crop_mode==="split"&&previewConfig.webcam_locked&&
                    <button aria-pressed={selected==="camera"} onClick={()=>choose("camera")}><Camera size={15}/>Вебка</button>}
                </nav>
                <div className="cut-player">
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      disabled={!activePlayerUrl}
                      title="Воспроизвести или приостановить · Пробел" onClick={togglePlay}
                      className="ui-btn ui-btn-secondary !min-h-[32px] !px-3 text-[12.5px] disabled:opacity-40"
                    >
                      {playing ? <Pause className="w-3.5 h-3.5" /> : <Play className="w-3.5 h-3.5" />}
                      {playing ? "Пауза" : "Воспроизвести"}
                    </button>
                    <span className="font-mono text-[12.5px] text-text2 tabular-nums">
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
                      className="text-[12.5px] text-text2 hover:text-text underline"
                    >
                      {useSourceVideo ? "Готовый MP4" : "Исходник"}
                    </button>
                  )}
                </div>
              </div>

              <aside className="cut-inspector">
                <div className="cut-tabs" role="tablist" aria-label="Разделы редактора">
                  {tabs.map((tab) => {
                    const active = activeTab === tab.id;
                    return (
                      <button
                        key={tab.id} data-tab={tab.id}
                        type="button"
                        role="tab"
                        aria-selected={active}
                        onClick={() => {
                          choose(tab.id);
                          dialogRef.current?.querySelector("[data-dialog-scroll]")?.scrollTo(0, 0);
                        }}
                        title={tab.hint}
                        className={`px-2.5 py-2 rounded-lg border text-left transition-colors ${
 active
 ? "bg-accent/10 border-accent/50 text-text ui-inset-highlight"
 : "bg-transparent border-line text-text2 hover:text-text hover:bg-raised"
 }`}
                      >
                        <span className="block text-[12px] font-medium truncate">{tab.label}</span>
                      </button>
                    );
                  })}
                </div>

                <div data-dialog-scroll="" className="cut-scroll">
                <div className="space-y-3">
                {activeTab==="layers"&&<Layers cfg={previewConfig} patch={patch} at={playTimeProj-startSec} duration={durationSec} fonts={fontOptions} select={choose}/>}
                  {activeTab === "text" && (
                    <>
                      <div className="p-3 rounded-xl bg-bg1 border border-line space-y-3">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="text-[13px] font-medium text-text">Обрезка начала и конца</span>
                          <span className="text-[12.5px] text-text3">Минимум {CLIP_MIN_DURATION_SEC} секунды · до ±{CLIP_BOUNDARY_ADJUST_LIMIT_SEC} с</span>
                        </div>
                        <div className="grid grid-cols-1 gap-3">
                          <div>
                            <label className="block text-[12.5px] text-text2 mb-1">
                              Начало клипа (доступно от {fmtMmSsDec(minStart)})
                            </label>
                            <div className="flex items-center gap-1">
                              {[-5, -1].map((step) => (
                                <button key={step} type="button" onClick={() => nudgeBoundary("left", step)} className="px-2 py-1.5 rounded-lg bg-card hover:bg-raised border border-line text-[13px] text-text2 tabular-nums">
                                  {step}с
                                </button>
                              ))}
                              <input
                                type="text"
                                value={startText}
                                aria-label="Начало клипа"
                                onChange={(e) => setStartText(e.target.value)}
                                onBlur={(e) => applyTimeInput("left", e.target.value)}
                                onKeyDown={(e) => {
                                  if (e.key === "Enter") applyTimeInput("left", startText);
                                }}
                                className="flex-1 min-w-0 px-2.5 py-1.5 rounded-lg bg-bg0 border border-line font-mono text-[13px] text-text"
                              />
                              <button
                                type="button"
                                onClick={() => {
                                  nudgeBoundary("left", 1);
                                }}
                                className="px-2 py-1.5 rounded-lg bg-card hover:bg-raised border border-line text-[13px] text-text2 tabular-nums"
                              >
                                +1с
                              </button>
                              {[5].map((step) => (
                                <button key={step} type="button" onClick={() => nudgeBoundary("left", step)} className="px-2 py-1.5 rounded-lg bg-card hover:bg-raised border border-line text-[13px] text-text2 tabular-nums">+{step}с</button>
                              ))}
                              <button type="button" onClick={() => resetBoundary("left")} className="px-2 py-1.5 rounded-lg bg-bg1 hover:bg-raised border border-line text-[13px] text-text3 tabular-nums">0</button>
                            </div>
                          </div>
                          <div>
                            <label className="block text-[12.5px] text-text2 mb-1">
                              Конец клипа (доступно до {fmtMmSsDec(maxEnd)})
                            </label>
                            <div className="flex items-center gap-1">
                              <button
                                type="button"
                                onClick={() => {
                                  nudgeBoundary("right", -1);
                                }}
                                className="px-2 py-1.5 rounded-lg bg-card hover:bg-raised border border-line text-[13px] text-text2 tabular-nums"
                              >
                                -1с
                              </button>
                              {[-5].map((step) => (
                                <button key={step} type="button" onClick={() => nudgeBoundary("right", step)} className="px-2 py-1.5 rounded-lg bg-card hover:bg-raised border border-line text-[13px] text-text2 tabular-nums">{step}с</button>
                              ))}
                              <input
                                type="text"
                                value={endText}
                                aria-label="Конец клипа"
                                onChange={(e) => setEndText(e.target.value)}
                                onBlur={(e) => applyTimeInput("right", e.target.value)}
                                onKeyDown={(e) => {
                                  if (e.key === "Enter") applyTimeInput("right", endText);
                                }}
                                className="flex-1 min-w-0 px-2.5 py-1.5 rounded-lg bg-bg0 border border-line font-mono text-[13px] text-text"
                              />
                              <button
                                type="button"
                                onClick={() => {
                                  nudgeBoundary("right", 1);
                                }}
                                className="px-2 py-1.5 rounded-lg bg-card hover:bg-raised border border-line text-[13px] text-text2 tabular-nums"
                              >
                                +1с
                              </button>
                              {[5].map((step) => (
                                <button key={step} type="button" onClick={() => nudgeBoundary("right", step)} className="px-2 py-1.5 rounded-lg bg-card hover:bg-raised border border-line text-[13px] text-text2 tabular-nums">+{step}с</button>
                              ))}
                              <button type="button" onClick={() => resetBoundary("right")} className="px-2 py-1.5 rounded-lg bg-bg1 hover:bg-raised border border-line text-[13px] text-text3 tabular-nums">0</button>
                            </div>
                          </div>
                        </div>
                      </div>


                      <div className="rounded-xl border border-line bg-bg1 p-3 space-y-2.5">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex items-center gap-2">
                            <span className="text-[13px] font-semibold text-text">
                              Слова субтитров ({words.length})
                            </span>
                            {censoredCount > 0 && (
                              <span className="text-[12.5px] px-2 py-0.5 rounded-full bg-danger/20 text-danger border border-line">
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
                                  className="px-2 py-1 rounded-lg text-[12.5px] bg-card hover:bg-raised border border-line-strong text-text flex items-center gap-1"
                                >
                                  {selectedWord.hidden ? <Eye className="w-3 h-3" /> : <EyeOff className="w-3 h-3" />}
                                  {selectedWord.hidden ? "Показать" : "Скрыть"}
                                </button>
                                <button
                                  type="button"
                                  onClick={() => toggleWordFlag(selectedWordIdx, "censored")}
                                  className={`px-2 py-1 rounded-lg text-[12.5px] border flex items-center gap-1 ${
 selectedWord.censored
 ? "bg-danger/20 border-line text-text2 hover:text-danger"
 : "bg-card hover:bg-raised border-line-strong text-text"
 }`}
                                >
                                  <VolumeX className="w-3 h-3" />
                                  {selectedWord.censored ? "Снять пик" : "Запикать"}
                                </button>
                                <button
                                  type="button"
                                  onClick={() => insertWordAfter(selectedWordIdx)}
                                  className="px-2 py-1 rounded-lg text-[12.5px] bg-card hover:bg-raised border border-line-strong text-text flex items-center gap-1"
                                >
                                  <Plus className="w-3 h-3" />
                                  Добавить слово
                                </button>
                              </>
                            )}
                            <button
                              type="button"
                              onClick={handleAutoCensorMat}
                              className="px-2.5 py-1 rounded-lg text-[12.5px] font-medium bg-danger/15 hover:bg-danger/25 border border-line text-text2 hover:text-danger transition"
                            >
                              Авто-запикать мат
                            </button>
                          </div>
                        </div>

                        {words.length === 0 ? (
                          <p className="text-[12.5px] text-text3 py-2">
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
                                        e.preventDefault();
                                        setEditingWordIdx(null);
                                      }
                                    }}
                                    className="px-2 py-1 rounded-lg bg-raised border border-line-strong text-[12.5px] text-text w-28 outline-none"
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
 ? "line-through text-text3 bg-bg1 border-raised"
 : w.censored
 ? "bg-card border-line text-text2 hover:text-danger"
 : isPlayingNow
 ? "bg-card border-line text-text2"
 : isSelected
 ? "bg-raised border-line-strong text-text"
 : "bg-bg1 hover:bg-raised border-line text-text"
 }`}
                                >
                                  <span>{w.word}</span>
                                  {w.censored && (
                                    <span className="px-1 rounded bg-danger/15 text-[11.5px] font-medium text-danger">
                                      ***
                                    </span>
                                  )}
                                </button>
                              );
                            })}
                          </div>
                        )}
                        <p className="text-[12.5px] text-text3 leading-relaxed">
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
                          className="px-2.5 py-1.5 rounded-lg bg-card hover:bg-raised border border-line text-[12.5px] font-medium text-text transition-colors"
                          title="Случайно выбрать режим кадра, позицию вебки, залипалку и стиль текста"
                        >
                          Случайный пресет
                        </button>
                        <button
                          type="button"
                          onClick={applyRandomTextStyle}
                          className="px-2.5 py-1.5 rounded-lg bg-card hover:bg-raised border border-line text-[12.5px] font-medium text-text transition-colors"
                          title="Случайно выбрать шрифт, цвета, обводку, подсветку, размер и позицию субтитров"
                        >
                          Случайный стиль текста
                        </button>
                      </div>

                      <div className="p-3 rounded-xl bg-bg1 border border-line space-y-3">
                        <div>
                          <label className="block text-[12.5px] text-text2 mb-1">Режим субтитров</label>
                          <select
                            value={previewSubStyle}
                            onChange={(e) =>
                              setOverrides((prev) => ({
                                ...prev,
                                sub_style: e.target.value as StudioConfig["sub_style"],
                              }))
                            }
                            className="w-full px-2.5 py-2 rounded-lg bg-bg0 border border-line text-[13px] text-text"
                          >
                            <option value="Караоке">Караоке — подсветка произносимого слова</option>
                            <option value="Фразы">Фразы — обычные короткие субтитры</option>
                            <option value="Выкл">Выкл — без субтитров</option>
                          </select>
                          <p className="mt-1 text-[12px] text-text3">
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
                              <div className="grid grid-cols-1 gap-3">
                                <div>
                                  <label className="block text-[12.5px] text-text2 mb-1">Шрифт субтитров</label>
                                  <select
                                    value={previewSubFont}
                                    onChange={(e) =>
                                      setOverrides((prev) => ({ ...prev, sub_font: e.target.value }))
                                    }
                                    className="w-full px-2.5 py-2 rounded-lg bg-bg0 border border-line text-[13px] text-text"
                                  >
                                    {fontOptions.map((font) => (
                                      <option key={font} value={font}>
                                        {font}
                                      </option>
                                    ))}
                                  </select>
                                </div>
                                <div>
                                  <div className="flex justify-between text-[12.5px] text-text2 mb-1">
                                    <span>Размер субтитров</span>
                                    <span className="tabular-nums text-text">{previewSubSize} px</span>
                                  </div>
                                  <input
                                    type="range"
                                    aria-label="Размер субтитров"
                                    min={56}
                                    max={136}
                                    step={2}
                                    value={previewSubSize}
                                    onChange={(e) =>
                                      setOverrides((prev) => ({ ...prev, sub_size: Number(e.target.value) }))
                                    }
                                    className="w-full accent-text"
                                  />
                                </div>
                              </div>

                              <label className="block text-xs text-text2 tabular-nums">
                                По горизонтали · {Math.round(previewConfig.subtitle_x_pct ?? 50)}%
                                <input className="w-full accent-text" type="range" min={5} max={95}
                                  value={previewConfig.subtitle_x_pct ?? 50}
                                  onChange={e => patch({ subtitle_x_pct: Number(e.target.value) })} />
                              </label>
                              <div className="p-2.5 rounded-xl bg-bg0 border border-line space-y-1.5">
                                <div className="flex items-center justify-between text-[12.5px]">
                                  <span className="text-text2">Позиция субтитров по вертикали</span>
                                  <span className="text-text tabular-nums">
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
 ? "bg-card border-line-strong text-text"
 : "bg-bg1 border-line text-text2 hover:text-text"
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
                                  className="w-full accent-text"
                                  aria-label="Позиция субтитров по вертикали"
                                />
                              </div>

                              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 p-3 rounded-xl bg-bg0 border border-line">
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
                                <label className="inline-flex items-center gap-2 text-[13px] text-text2 cursor-pointer">
                                  <input
                                    type="checkbox"
                                    checked={outlineEnabled}
                                    onChange={(e) =>
                                      setOverrides((prev) => ({
                                        ...prev,
                                        sub_outline_enabled: e.target.checked,
                                      }))
                                    }
                                    className="rounded accent-cta-hover"
                                  />
                                  Обводка{subtitleLabelState(outlineEnabled)}
                                </label>
                                {previewConfig.hf_enabled && outlineEnabled &&
                                  <label className="w-full text-xs text-text2 tabular-nums">
                                    Обводка HyperFrames · {previewConfig.sub_outline_width ?? 5} px
                                    <input type="range" min={0} max={14} className="w-full accent-text"
                                      value={previewConfig.sub_outline_width ?? 5}
                                      onChange={e => patch({sub_outline_width: Number(e.target.value)})} />
                                  </label>}
                                <label
                                  className={`inline-flex items-center gap-2 text-[13px] ${
 karaokeMode ? "text-text2 cursor-pointer" : "text-text3 cursor-not-allowed"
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
                                    className="rounded accent-cta-hover disabled:opacity-40"
                                  />
                                  Подсветка слова{subtitleLabelState(highlightEnabled)}
                                </label>
                                <label
                                  className={`inline-flex items-center gap-2 text-[13px] ${
 karaokeMode ? "text-text2 cursor-pointer" : "text-text3 cursor-not-allowed"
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
                                    className="rounded accent-cta-hover disabled:opacity-40"
                                  />
                                  Заглавные буквы (CAPS)
                                </label>
                              </div>
                              <p className="text-[12px] text-text3 leading-relaxed">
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
                      {previewConfig.crop_mode==="split"&&previewConfig.webcam_locked&&(["camera","screen"] as const).map(id=>{
                        const camera=id==="camera",key=camera?"camera_box":"screen_box";
                        const h=previewConfig.cam_pct, y=camera?h/2:50+h/2;
                        const pos=previewConfig[key]??{x:50,y:previewConfig.cam_top?y:100-y,scale:1};
                        return <section className="cut-layer" key={id} data-layer={id}>
                          <strong>{camera?"Вебка":"Экран"}</strong>
                          {(["x","y","scale"] as const).map(k=><label key={k} className="cut-range">
                            {k==="scale"?"Размер":k.toUpperCase()} · {Math.round(k==="scale"?pos[k]*100:pos[k])}%
                            <input type="range" min={k==="scale"?.2:0} max={k==="scale"?2:100} step={k==="scale"?.01:1} value={pos[k]}
                             onChange={e=>patch({[key]:{...pos,[k]:+e.target.value}})}/>
                          </label>)}
                        </section>
                      })}
                      <section className="cut-layer">
                        <div className="flex justify-between"><label><input type="checkbox" checked={!!previewConfig.clip_mirror} onChange={e=>patch({clip_mirror:e.target.checked})}/> Отразить видео</label>
                        <button onClick={()=>patch({clip_contrast:1,clip_brightness:0,clip_saturation:1,clip_mirror:false,camera_box:null,screen_box:null})}>Сбросить кадр</button></div>
                        {([["clip_brightness","Яркость",0,-.3,.3],["clip_contrast","Контраст",1,.5,1.5],["clip_saturation","Насыщенность",1,0,2]] as const).map(([k,label,d,min,max])=>
                          <label className="cut-range" key={k}>{label} · {previewConfig[k]??d}<input type="range" min={min} max={max} step=".01" value={previewConfig[k]??d} onChange={e=>patch({[k]:+e.target.value})}/></label>)}
                      </section>

                      <div className="p-3 rounded-xl bg-bg1 border border-line space-y-2">
                        <label className="block text-[12.5px] text-text2">Режим кадра 9:16</label>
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
                          className="w-full px-2.5 py-2 rounded-lg bg-bg0 border border-line text-[13px] text-text"
                        >
                          <option value="auto">Автокадрирование — следит за лицом говорящего</option>
                          <option value="center">Центр 9:16 — обрезка по центру</option>
                          <option value="blur">16:9 на размытом фоне</option>
                          <option value="split">Игра + вебка — сверху вебка, снизу экран</option>
                          <option value="webcam_retention">Вебка + залипалка — сверху вебка, снизу ролик</option>
                          <option value="webcam_blur">Вебка на размытом фоне</option>
                          <option value="full_retention">Весь кадр + залипалка — сверху видео целиком, снизу ролик</option>
                        </select>
                        {previewConfig.source_mode !== "movies" &&
                          ["split", "webcam_retention", "webcam_blur"].includes(previewConfig.crop_mode) && (
                            <button
                              type="button"
                              className="block rounded-lg px-3 py-2 bg-raised text-[13px] text-text hover:bg-line-strong"
                              onClick={() => {
                                videoRef.current?.pause();
                                setPlaying(false);
                                setWebcamTime(playTimeProj);
                              }}
                            >
                              {previewConfig.webcam_locked ? "Изменить область вебки" : "Выбрать вебку на кадре"}
                            </button>
                          )}
                        <p className="text-[12px] text-text3">
                          Выберите, как расположить исходное видео и дополнительные слои в вертикальном кадре.
                        </p>
                      </div>

                      {previewConfig.source_mode !== "movies" &&
                        ["split", "full_retention", "blur", "center", "auto"].includes(previewConfig.crop_mode) && (
                          <ScreenFocusEditor
                            value={
                              overrides.screen_region !== undefined
                                ? overrides.screen_region
                                : (safeGlobal.screen_region ?? null)
                            }
                            onChange={(screen_region) =>
                              setOverrides((prev) => ({ ...prev, screen_region }))
                            }
                            label="Фокус нижнего экрана для этого клипа"
                          />
                        )}

                      {isRetentionMode(String(overrides.crop_mode ?? safeGlobal.crop_mode)) && (
                        <div className="space-y-3">
                          <div className="p-3 rounded-xl bg-bg1 border border-line space-y-2">
                            <label className="block text-[12.5px] text-text2">Залипалка</label>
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
                              className="w-full px-2.5 py-2 rounded-lg bg-bg0 border border-line text-[13px] text-text"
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
                                  <label className="flex items-start gap-2 p-2.5 rounded-xl bg-bg1 border border-line cursor-pointer">
                                    <input
                                      type="checkbox"
                                      checked={(overrides.retention_random_start ?? safeGlobal.retention_random_start) === true}
                                      onChange={(e) =>
                                        setOverrides((prev) => ({
                                          ...prev,
                                          retention_random_start: e.target.checked,
                                        }))
                                      }
                                      className="mt-0.5 rounded accent-cta-hover"
                                    />
                                    <span>
                                      <span className="block text-[13px] font-medium text-text">
                                        Случайный старт залипалки
                                      </span>
                                      <span className="block text-[12px] text-text3 leading-snug">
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
                                <div className="p-3 rounded-xl bg-bg1 border border-line space-y-1">
                                  <div className="flex items-center justify-between text-[12.5px] text-text2">
                                    <span>Высота залипалки</span>
                                    <span className="tabular-nums text-text">{effPct}%</span>
                                  </div>
                                  <input
                                    type="range"
                                    aria-label="Высота залипалки в процентах"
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
                                    className="w-full accent-text"
                                  />
                                </div>
                              );
                            })()}
                        </div>
                      )}

                      {retentionError && (
                        <div className="rounded-xl border border-danger/35 bg-card px-3 py-2 text-[12.5px] text-danger leading-relaxed">
                          {retentionError}
                        </div>
                      )}

                      <div className="p-3 rounded-xl bg-bg1 border border-line space-y-2">
                        <label className="block text-[12.5px] text-text2">Уникализация</label>
                        <select
                          value={String(overrides.uniquify_mode ?? safeGlobal.uniquify_mode ?? "off")}
                          onChange={(e) =>
                            setOverrides((prev) => ({
                              ...prev,
                              uniquify_mode: e.target.value as StudioConfig["uniquify_mode"],
                            }))
                          }
                          className="w-full px-2.5 py-2 rounded-lg bg-bg0 border border-line text-[13px] text-text"
                        >
                          <option value="off">Выкл — без изменений</option>
                          <option value="light">Лёгкая (с авто-зумом)</option>
                          <option value="light_no_zoom">Лёгкая (без зума)</option>
                        </select>
                        <p className="text-[12px] text-text3 leading-snug">
                          Меняет технические параметры файла, чтобы ролик меньше походил на исходный клип.
                        </p>
                      </div>

                    </>)}
                    {activeTab==="sound"&&<>
                      <label className="cut-range">Темп клипа · {speed}× · {(durationSec/speed).toFixed(1)} с
                      <input type="range" min=".5" max="2" step=".05" value={speed} onChange={e=>patch({clip_speed:+e.target.value})}/></label>
                      <MusicControls
                        value={overrides}
                        fallback={safeGlobal}
                        music={assets?.music}
                        onChange={(patch) => setOverrides((prev) => ({ ...prev, ...patch }))}
                        onMusicUpdated={onMusicUpdated}
                        onError={(message) => setError(message)}
                      />

                    </>}
                    {activeTab==="banner"&&(<>
                      <BannerControls
                        compact
                        value={overrides}
                        fallback={safeGlobal}
                        banners={Array.isArray(assets?.banners) ? assets.banners : []}
                        onChange={(patch) => setOverrides((prev) => ({ ...prev, ...patch }))}
                      />

                      {safeGlobal.source_mode === "movies" && (
                        <div className="p-3 rounded-xl bg-bg1 border border-line space-y-2.5">
                          <div className="flex items-center justify-between gap-2">
                            <span className="text-[13px] font-medium text-text">Плашка «Часть N»</span>
                            <label className="inline-flex items-center gap-2 text-[12.5px] text-text2 cursor-pointer">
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
                                <label className="block text-[12px] text-text2 mb-1">Текст</label>
                                <input
                                  type="text"
                                  value={String(overrides.part_badge_prefix ?? safeGlobal.part_badge_prefix ?? "Часть")}
                                  onChange={(e) =>
                                    setOverrides((prev) => ({ ...prev, part_badge_prefix: e.target.value }))
                                  }
                                  className="w-full px-2 py-1.5 rounded-lg bg-bg0 border border-line text-[12.5px] text-text"
                                />
                              </div>
                              <div>
                                <label className="block text-[12px] text-text2 mb-1">Номер</label>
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
                                  className="w-full px-2 py-1.5 rounded-lg bg-bg0 border border-line text-[12.5px] text-text tabular-nums"
                                />
                              </div>
                              <div>
                                <div className="flex justify-between text-[12px] text-text2 mb-1 tabular-nums">
                                  <span>Позиция Y</span>
                                  <span>{Number(overrides.part_badge_y ?? safeGlobal.part_badge_y ?? 140)}</span>
                                </div>
                                <input
                                  type="range"
                                  aria-label="Положение плашки по вертикали"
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

                  {activeTab === "image" && (
                    <>
                      <div className="p-3 rounded-xl bg-bg1 border border-line space-y-3">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div>
                            <div className="text-[13px] font-medium text-text">Картинка поверх клипа</div>
                            <div className="text-[12px] text-text3">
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
                                if (file) selectOverlay(file);
                              }}
                            />
                            <button
                              type="button"
                              disabled={saving || !projectId}
                              onClick={() => overlayFileRef.current?.click()}
                              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-card hover:bg-raised border border-line text-[12.5px] text-text disabled:opacity-40"
                            >
                              <ImagePlus className="w-3.5 h-3.5" />
                              Выбрать
                            </button>
                            <button
                              type="button"
                              onClick={() => {
                                setOverrides((prev) => ({ ...prev, overlay_image_path: null }));
                                setPendingOverlay(null);
                                setNotice("");
                                setOverlayPreviewUrl(null);
                              }}
                              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-card hover:bg-raised border border-line text-[12.5px] text-text2 hover:text-danger"
                            >
                              <Trash2 className="w-3.5 h-3.5" />
                              Убрать
                            </button>
                          </div>
                        </div>
                        <div className="flex flex-wrap items-center gap-2 text-[12px] text-text3">
                          <ClipboardPaste className="w-3.5 h-3.5" />
                          Подсказка: картинку можно перетащить мышкой по превью.
                        </div>
                        <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                          <div>
                            <div className="flex justify-between text-[12px] text-text2 mb-1">
                              <span>Размер</span>
                              <span className="tabular-nums text-text">
                                {Math.round(Number(previewConfig.overlay_scale ?? 0.65) * 100)}%
                              </span>
                            </div>
                            <input
                              type="range"
                              aria-label="Масштаб картинки в процентах"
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
                              className="w-full accent-text"
                            />
                          </div>
                          <div>
                            <label className="block text-[12px] text-text2 mb-1">Показывать с (сек)</label>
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
                              aria-label="Показывать картинку с секунды"
                              className="w-full px-2 py-1.5 rounded-lg bg-bg0 border border-line text-[12.5px] text-text"
                            />
                          </div>
                          <div>
                            <label className="block text-[12px] text-text2 mb-1">Показывать до (сек)</label>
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
                              aria-label="Показывать картинку до секунды"
                              className="w-full px-2 py-1.5 rounded-lg bg-bg0 border border-line text-[12.5px] text-text"
                            />
                          </div>
                        </div>
                        {overlayError && (
                          <div className="text-[12.5px] text-danger bg-card border border-line rounded-lg px-3 py-2">
                            {overlayError}
                          </div>
                        )}
                      </div>

                    </>)}
                    {activeTab==="hook"&&(<>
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

                  {activeTab === "motion" && (
                    <>
                      <HyperframesControls compact showEffects
                        value={overrides}
                        fallback={safeGlobal}
                        onChange={change => patch(change.hf_ai_overlays && !hfEvents.length
                          ? {...change, hf_overlay_events: null} : change)}
                      />
                      <div className="p-3 rounded-xl bg-bg1 border border-line space-y-2">
                        {previewConfig.hf_enabled && Array.isArray(previewConfig.hf_overlay_events) && !hfEvents.length &&
                          <button type="button" className="ui-btn ui-btn-secondary"
                            onClick={() => patch({hf_overlay_events: null, hf_ai_overlays: true})}>
                            Снова подобрать при рендере
                          </button>}
                        <HyperframesEventsEditor
                          events={hfEvents}
                          duration={durationSec}
                          disabled={saving}
                          onChange={(next) =>
                            setOverrides((prev) => ({ ...prev, hf_overlay_events: next }))
                          }
                        />
                        <p className="text-[12px] text-text3 leading-relaxed">
                          Моушн-графика и плашки применяются при перерендере клипа. После
                          изменений нажмите «Перерендерить» внизу окна.
                        </p>
                      </div>
                    </>
                  )}
                </div></div>
              </aside>
              <Timeline cfg={previewConfig} patch={patch} start={startSec} end={endSec} min={detail?.[0]??minStart} max={detail?.[1]??maxEnd} time={playTimeProj} frames={detail?frames.slice(Math.floor(frames.length*(detail[0]-minStart)/(maxEnd-minStart)),Math.ceil(frames.length*(detail[1]-minStart)/(maxEnd-minStart))):frames} words={words}
                select={choose} word={i=>{choose("text");setSelectedWordIdx(i)}} seek={syncSeek}
                trim={(edge,t)=>{
                  const left=edge==="left";
                  const v=left?clamp(t,minStart,endSec-3):clamp(t,startSec+3,maxEnd);
                  if(left){setStartSec(v);setStartText(fmtMmSsDec(v))}else{setEndSec(v);setEndText(fmtMmSsDec(v))}
                  syncSeek(left?v:v-.04);
                }}/>
          </fieldset>
        )}

        {/* Always-visible footer actions */}
        <div className="modal-compact-foot shrink-0 px-4 py-3 border-t border-line bg-bg1 space-y-2">
          {!loadFailed && (validationMessage || error) ? (
            <div role="alert" className="max-h-20 overflow-y-auto break-words text-[12.5px] text-danger bg-card border border-danger/30 rounded-lg px-3 py-2 leading-relaxed">
              {validationMessage || error}
            </div>
          ) : !loadFailed && notice ? (
            <div className="text-[12.5px] text-text2 bg-card border border-line rounded-lg px-3 py-1.5 leading-relaxed">
              {notice}
            </div>
          ) : null}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              {onApplyToAll && (
                <button
                  type="button"
                  disabled={saving || loading || !projectId || Boolean(validationMessage)}
                  onClick={async () => {
                    if (!window.confirm("Перенести оформление текста, цвет, баннер и уровни звука на все клипы и начать обработку? Слова, хук, титры и тайминги останутся индивидуальными.")) return;
                    setSaving(true);
                    setError("");
                    try {
                      const style=Object.fromEntries(Object.entries(previewConfig).filter(([k])=>
                        /^(sub_|subtitle_|hook_|hf_|clip_|banner_|music_|edit_)/.test(k)&&!["hook_text","hf_overlay_events","clip_len","clip_speed","sub_model","sub_lang","music_file","banner_pause_at_sec"].includes(k)));
                      await onApplyToAll(style);
                      setNotice("Повторная обработка запущена. Изменения названия, времени и слов сохраняются отдельно.");
                    } catch (e) {
                      setError(e instanceof Error ? e.message : String(e));
                    } finally {
                      setSaving(false);
                    }
                  }}
                  className="px-3 py-1.5 rounded-lg text-[12.5px] font-medium bg-card hover:bg-raised border border-line text-text disabled:opacity-40 transition"
                  title="Перенести оформление текста, цвет, баннер и уровни звука"
                >
                  Применить стиль ко всем
                </button>
              )}
              <span
                className={`text-[12.5px] ${isDirty ? "text-warning" : "text-text3"}`}
                title="Изменения сохраняются кнопками ниже"
              >
                {isDirty ? "● Есть несохранённые изменения" : "Изменений нет"}
              </span>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                disabled={saving}
                onClick={closeEditor}
                className="ui-btn ui-btn-ghost !min-h-[32px] !px-3 text-[12.5px] font-medium"
              >
                Отмена
              </button>
              <button
                type="button"
                disabled={saving || loading || !projectId || Boolean(validationMessage)}
                onClick={() => handleSave(false)}
                className="ui-btn ui-btn-secondary !min-h-[32px] !px-3 text-[12.5px] disabled:opacity-40"
              >
                <Check className="w-3.5 h-3.5" />
                Сохранить
              </button>
              <button
                type="button"
                disabled={saving || loading || !projectId || Boolean(validationMessage)}
                onClick={() => handleSave(true)}
                className="ui-btn ui-btn-primary !min-h-[32px] !px-3.5 text-[12.5px] disabled:opacity-40"
              >
                {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RefreshCw className="w-3.5 h-3.5" />}
                Сохранить и пересобрать клип
              </button>
            </div>
          </div>
        </div>
      </div>
      {webcamOpen && (
        <WebcamPickerModal
          open
          source={projectSource}
          projectId={projectId}
          initialTime={webcamTime}
          initialRegion={previewConfig.webcam_region}
          initialFrameUrl={null}
          onClose={() => setWebcamTime(null)}
          onApply={(region) => {
            setOverrides(prev => ({ ...prev, webcam_region: region, webcam_locked: true }));
            setWebcamTime(null);
          }}
        />
      )}
    </div>
  );
};
