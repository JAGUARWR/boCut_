import { useDialog } from "../hooks/useDialog";
import React, { useEffect, useRef, useState } from "react";
import {
  Ban,
  BookmarkPlus,
  Check,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  Crop,
  Database,
  Film,
  Layers,
  Loader2,
  Play,
  RefreshCw,
  Scissors,
  Sliders,
  Sparkles,
  Type,
  X,
  ZoomIn,
} from "lucide-react";
import { api } from "../api";
import type { AssetsInfo, MusicTrack, Preset, RetentionVideoItem, StudioConfig } from "../types";
import {
  EMPTY_RETENTION,
  cropModeLabel,
  hasRetentionSelection,
  isRetentionMode,
  normalizeStudioConfig,
  retentionPatchFromPreset,
  retentionSummary,
  safeNum,
  uniquifyLabel,
} from "../utils/configNorm";
import { BannerControls } from "./BannerControls";
import { HyperframesControls } from "./HyperframesControls";
import { ClipLivePreview } from "./ClipLivePreview";
import { HookControls } from "./HookControls";
import { MusicControls } from "./MusicControls";
import { RetentionVideoControls } from "./RetentionVideoControls";
import { ColorPalettePicker } from "./ColorPalettePicker";
import { rangeSummary, validateTimeRange } from "../utils/timeRange";
import { randomFullPresetPatch, randomTextStyle, TEXT_STYLE_FONTS } from "../utils/textStyleRandomizer";

interface Props {
  open: boolean;
  mode?: "create" | "rerender";
  targetClipCount?: number;
  source: string;
  initialConfig: StudioConfig;
  assets: AssetsInfo | null;
  presets?: Preset[];
  activePresetId?: string;
  onSelectPresetId?: (presetId: string) => void;
  onClose: () => void;
  onOpenWebcamPicker: (
    region: StudioConfig["webcam_region"],
    apply: (region: StudioConfig["webcam_region"]) => void
  ) => void;
  onUploadBanner: (file: File) => Promise<string | void>;
  onSavePreset: (name: string, config: StudioConfig) => Promise<Preset | void>;
  onLaunch: (config: StudioConfig) => Promise<void>;
  onMusicUpdated?: (items: MusicTrack[]) => void;
}

type WizardStep = "frame" | "retention" | "subs" | "slicing" | "uniquify";

const STEPS: Array<{ id: WizardStep; label: string; icon: React.ReactNode }> = [
  { id: "frame", label: "Кадр", icon: <Film className="w-4 h-4" /> },
  { id: "retention", label: "Залипалка", icon: <Layers className="w-4 h-4" /> },
  { id: "subs", label: "Субтитры", icon: <Type className="w-4 h-4" /> },
  { id: "slicing", label: "Нарезка", icon: <Scissors className="w-4 h-4" /> },
  { id: "uniquify", label: "Уникализация", icon: <Sparkles className="w-4 h-4" /> },
];

/** Простая мини-схема 9:16 для карточек кадра. */
const FrameGlyph: React.FC<{ mode: string }> = ({ mode }) => (
  <div
    aria-hidden="true"
    className="h-16 w-10 shrink-0 rounded-md border border-white/[0.12] bg-[#0B0B0D] p-1 flex flex-col gap-0.5"
  >
    {mode === "split" ? (
      <>
        <div className="h-[38%] rounded-[2px] bg-white/[0.2]" />
        <div className="flex-1 rounded-[2px] bg-white/[0.08]" />
      </>
    ) : mode === "full_retention" ? (
      <>
        <div className="flex-1 rounded-[2px] bg-white/[0.1]" />
        <div className="h-[32%] rounded-[2px] bg-white/[0.22]" />
      </>
    ) : mode === "webcam_retention" ? (
      <>
        <div className="h-[38%] rounded-[2px] bg-white/[0.24]" />
        <div className="flex-1 rounded-[2px] bg-white/[0.18]" />
      </>
    ) : mode === "webcam_blur" ? (
      <div className="relative flex-1 rounded-[2px] bg-white/[0.08] overflow-hidden">
        <div className="absolute inset-0 bg-white/[0.05] blur-[2px]" />
        <div className="absolute inset-x-0 top-[28%] h-[44%] rounded-[2px] bg-white/[0.24]" />
      </div>
    ) : mode === "blur" ? (
      <div className="flex-1 rounded-[2px] bg-white/[0.06] flex items-center justify-center">
        <div className="h-full w-[62%] rounded-[2px] bg-white/[0.18]" />
      </div>
    ) : mode === "center" ? (
      <div className="flex-1 flex items-center justify-center">
        <div className="h-[58%] w-[58%] rounded-[2px] border border-white/[0.32]" />
      </div>
    ) : (
      <div className="flex-1 rounded-[2px] border border-dashed border-white/[0.2] flex items-center justify-center">
        <div className="h-2.5 w-2.5 rounded-full border border-white/[0.4]" />
      </div>
    )}
  </div>
);

export const SetupWizardModal: React.FC<Props> = ({
  open,
  mode = "create",
  targetClipCount = 0,
  source,
  initialConfig,
  assets,
  presets = [],
  activePresetId = "",
  onSelectPresetId,
  onClose,
  onOpenWebcamPicker,
  onUploadBanner,
  onSavePreset,
  onLaunch,
  onMusicUpdated,
}) => {
  const isRerender = mode === "rerender";
  const visibleSteps = isRerender ? STEPS.filter((s) => s.id !== "slicing") : STEPS;
  const [step, setStep] = useState<WizardStep>("frame");
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [draft, setDraft] = useState<StudioConfig>(() => normalizeStudioConfig(initialConfig));
  const [launching, setLaunching] = useState(false);
  const [launchError, setLaunchError] = useState("");
  const [cacheInfo, setCacheInfo] = useState<{ cached: boolean; height: number } | null>(null);

  const [savingPreset, setSavingPreset] = useState(false);
  const [presetName, setPresetName] = useState("");
  const [presetSavedMsg, setPresetSavedMsg] = useState("");
  const presetMsgTimerRef = useRef<number | null>(null);
  const [sampleHookText, setSampleHookText] = useState("Почему этот момент все пересматривают?");
  const [localRetentions, setLocalRetentions] = useState<RetentionVideoItem[] | null>(null);
  const [previewRetention, setPreviewRetention] = useState<string>("");
  const [presetMenuOpen, setPresetMenuOpen] = useState(false);
  const [localActivePresetId, setLocalActivePresetId] = useState<string>("");
  const presetMenuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => () => {
    if (presetMsgTimerRef.current !== null) {
      window.clearTimeout(presetMsgTimerRef.current);
      presetMsgTimerRef.current = null;
    }
  }, []);

  useEffect(() => {
    if (!open) return;
    const norm = normalizeStudioConfig(initialConfig);
    if (norm.music_file) {
      norm.clip_len = Math.min(safeNum(norm.clip_len, 45), 59);
      norm.movie_part_len = Math.min(safeNum(norm.movie_part_len, 75), 59);
    }
    const isMovies = norm.source_mode === "movies";
    setDraft(
      isMovies
        ? norm
        : { ...norm, part_badge_enabled: false, movie_part_badge: false }
    );
    setStep("frame");
    setLaunchError("");
    setPresetSavedMsg("");
    setSavingPreset(false);
    setPresetName("");
    setLocalRetentions(null);
    setPreviewRetention("");
    setPresetMenuOpen(false);
    setLocalActivePresetId(activePresetId || "");
    setShowAdvanced(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  useEffect(() => {
    if (!presetMenuOpen) return;
    const onMouseDown = (e: MouseEvent) => {
      if (presetMenuRef.current && !presetMenuRef.current.contains(e.target as Node)) {
        setPresetMenuOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        setPresetMenuOpen(false);
      }
    };
    document.addEventListener("mousedown", onMouseDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onMouseDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [presetMenuOpen]);

  useEffect(() => {
    if (!open || isRerender) {
      setCacheInfo(null);
      return;
    }
    const clean = String(source || "").trim();
    if (!clean || !/^https?:\/\//i.test(clean)) {
      setCacheInfo(null);
      return;
    }
    let cancelled = false;
    const wantedH = draft.max_quality === "720p" ? 720 : draft.max_quality === "1080p" ? 1080 : 0;
    api
      .checkSourceCache(clean, draft.max_quality || "1080p")
      .then((res) => {
        if (cancelled) return;
        // Не предлагаем низкокачественный кэш (360p) при запросе 720p/1080p.
        const lowQuality = Boolean(wantedH && res.height && res.height < wantedH);
        setCacheInfo(lowQuality ? null : { cached: res.cached, height: res.height });
      })
      .catch(() => {
        if (!cancelled) setCacheInfo(null);
      });
    return () => {
      cancelled = true;
    };
  }, [open, isRerender, source, draft.max_quality]);

  const dialogRef = useDialog(open, () => { if (!launching) onClose(); });
  if (!open) return null;

  const patch = (p: Partial<StudioConfig>) => {
    setDraft((prev) => {
      const next = { ...prev, ...p };
      const musicActive =
        p.music_file !== undefined ? Boolean(p.music_file) : Boolean(prev.music_file);
      if (musicActive) {
        const clipValue = safeNum(next.clip_len, 45);
        if (clipValue > 59) next.clip_len = 59;
        const partValue = safeNum(next.movie_part_len, 75);
        if (partValue > 59) next.movie_part_len = 59;
      }
      if (p.source_mode === "movies") {
        if (next.crop_mode === "split" || next.crop_mode === "webcam_retention" || next.crop_mode === "webcam_blur") {
          next.crop_mode = "blur";
        }
        if (!next.movie_split_mode) next.movie_split_mode = "parts";
        if (!next.movie_part_len) next.movie_part_len = 75;
        if (prev.source_mode !== "movies") {
          next.part_badge_enabled = true;
          next.movie_part_badge = true;
        }
      } else if (p.source_mode !== undefined) {
        next.part_badge_enabled = false;
        next.movie_part_badge = false;
      }
      return next;
    });
  };

  const handleSavePreset = async () => {
    const clean = presetName.trim();
    if (!clean) return;
    try {
      const saved = await onSavePreset(clean, draft);
      if (saved && saved.id) {
        setLocalActivePresetId(saved.id);
        onSelectPresetId?.(saved.id);
      }
      setSavingPreset(false);
      setPresetName("");
      setPresetSavedMsg(`Пресет «${clean}» сохранён`);
    } catch (e) {
      setLaunchError(e instanceof Error ? e.message : String(e));
    }
  };

  const handleApplyRandomPreset = () => {
    const patchObj = randomFullPresetPatch({
      sourceMode: draft.source_mode,
      assets,
      current: draft,
      fonts: fonts.length > 0 ? fonts : undefined,
    });
    patch(patchObj);
    setPreviewRetention("");
    setPresetSavedMsg("Случайный пресет применён");
    if (presetMsgTimerRef.current !== null) window.clearTimeout(presetMsgTimerRef.current);
    presetMsgTimerRef.current = window.setTimeout(() => {
      setPresetSavedMsg("");
      presetMsgTimerRef.current = null;
    }, 2500);
  };

  const handleApplyRandomTextStyle = () => {
    patch(randomTextStyle(draft, fonts.length > 0 ? fonts : undefined));
    setPresetSavedMsg("Случайный стиль текста применён");
    if (presetMsgTimerRef.current !== null) window.clearTimeout(presetMsgTimerRef.current);
    presetMsgTimerRef.current = window.setTimeout(() => {
      setPresetSavedMsg("");
      presetMsgTimerRef.current = null;
    }, 2500);
  };

  const handleApplyPreset = (preset: Preset) => {
    // Пресет без залипалки обязан её погасить, а не унаследовать прошлый выбор.
    const next = normalizeStudioConfig({
      ...draft,
      ...preset.config,
      ...retentionPatchFromPreset(preset.config),
      // Пресет без uniquify_mode не должен сбрасывать текущий выбор.
      uniquify_mode: preset.config.uniquify_mode ?? draft.uniquify_mode,
    });
    if (next.music_file) {
      next.clip_len = Math.min(safeNum(next.clip_len, 45), 59);
      next.movie_part_len = Math.min(safeNum(next.movie_part_len, 75), 59);
    }
    setDraft(
      next.source_mode === "movies"
        ? next
        : { ...next, part_badge_enabled: false, movie_part_badge: false }
    );
    setPreviewRetention("");
    setLocalActivePresetId(preset.id);
    onSelectPresetId?.(preset.id);
    setPresetMenuOpen(false);
  };

  const handleLaunch = async () => {
    setLaunchError("");
    const rangeError = validateTimeRange(draft.range_start, draft.range_end);
    if (rangeError) {
      if (visibleSteps.some((s) => s.id === "slicing")) setStep("slicing");
      setLaunchError(rangeError);
      return;
    }
    // «Фулл + залипалка» и «Вебка + залипалка» без выбранного ролика дали бы пустой низ кадра.
    if (
      draft.source_mode !== "movies" &&
      (draft.crop_mode === "full_retention" || draft.crop_mode === "webcam_retention") &&
      draft.retention_enabled !== false &&
      !hasRetentionSelection(draft)
    ) {
      setStep("retention");
      setLaunchError("Выберите ролик залипалки на шаге 2 или смените режим кадра на шаге 1.");
      return;
    }
    setLaunching(true);
    try {
      const payload: StudioConfig = { ...draft };
      if (payload.music_file) {
        payload.clip_len = Math.min(safeNum(payload.clip_len, 45), 59);
        payload.movie_part_len = Math.min(safeNum(payload.movie_part_len, 75), 59);
      }
      if (payload.source_mode === "movies" && (payload.movie_split_mode || "parts") === "parts") {
        const partLen = Math.max(20, Math.min(payload.music_file ? 59 : 300, Number(payload.movie_part_len) || 75));
        payload.movie_split_mode = "parts";
        payload.movie_part_len = partLen;
        payload.clip_len = partLen;
      }
      await onLaunch(payload);
    } catch (e) {
      setLaunchError(e instanceof Error ? e.message : String(e));
    } finally {
      setLaunching(false);
    }
  };

  const activePreviewRetention =
    previewRetention ||
    (Array.isArray(draft.retention_videos) && draft.retention_videos.length > 0
      ? String(draft.retention_videos[0] || "")
      : "") ||
    String(draft.retention_preset || "");
  const retentionsList = Array.isArray(localRetentions)
    ? localRetentions
    : Array.isArray(assets?.retentions)
    ? assets.retentions
    : [];
  const effectiveAssets: AssetsInfo | null = assets
    ? { ...assets, retentions: retentionsList }
    : retentionsList.length > 0
    ? {
        banners: [],
        retentions: retentionsList,
        fonts: [],
        accents: [],
        default_config: draft,
      }
    : null;
  const fonts = Array.isArray(assets?.fonts) && assets.fonts.length > 0
    ? assets.fonts
    : [...TEXT_STYLE_FONTS];
  const accents = Array.isArray(assets?.accents) && assets.accents.length > 0
    ? assets.accents
    : [
    { name: "Жёлтый", hex: "#FFE24A" },
    { name: "Белый", hex: "#FFFFFF" },
    { name: "Голубой", hex: "#3DC8FF" },
    { name: "Зелёный", hex: "#6BFF8C" },
    { name: "Оранжевый", hex: "#FF8A3D" },
    { name: "Розовый", hex: "#FF5C8A" },
  ];

  const accentFallback =
    accents.find((a) => a.name === draft.sub_accent)?.hex || "#FFE24A";
  const karaokeMode = draft.sub_style === "Караоке";
  const momentsSummary =
    draft.mode === "timecodes"
      ? "Свои таймкоды"
      : draft.mode === "duration"
      ? "Равномерно по длине"
      : draft.mode === "loudness"
      ? "Громкие моменты"
      : draft.mode === "ai" || (draft.search_engine || "smart") === "ai"
      ? "AI (Gemini)"
      : (draft.search_engine || "smart") === "fast"
      ? "Быстрый"
      : "Умный E5";

  const stepHint = (id: WizardStep): string => {
    switch (id) {
      case "frame":
        return cropModeLabel(draft.crop_mode);
      case "retention":
        return retentionSummary(draft);
      case "subs":
        return draft.sub_style || "Выкл";
      case "slicing":
        return `${draft.clip_len} с · ${draft.ai_count} клипов${
          draft.range_start || draft.range_end ? ` · ${rangeSummary(draft.range_start, draft.range_end)}` : ""
        }`;
      case "uniquify":
        return uniquifyLabel(draft.uniquify_mode || "off");
      default:
        return "";
    }
  };

  const stepIndex = visibleSteps.findIndex((s) => s.id === step);
  const isLastStep = stepIndex === visibleSteps.length - 1;

  return (
    <div className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4">
      <div ref={dialogRef} role="dialog" aria-modal="true" aria-label="Настройка клипов" className="w-full max-w-5xl rounded-2xl bg-[#111113] border border-white/[0.08] flex flex-col overflow-hidden max-h-[calc(var(--ui-vh)-24px)]">
        {/* Header */}
        <div className="modal-compact-head px-6 py-4 border-b border-white/[0.08] flex items-center justify-between gap-4">
          <div className="min-w-0">
            <h2 className="text-base font-medium text-[#F3F4F6] flex items-center gap-2">
              <Sliders className="w-4 h-4 text-[#F4F4F5]" />
              {isRerender
                ? `Настройка пересборки клипов (${targetClipCount})`
                : "Настройка проекта перед запуском"}
            </h2>
            <div className="text-[13px] text-[#9CA3AF] truncate mt-0.5">{source}</div>
          </div>

          <div className="flex items-center gap-3 shrink-0">
            {cacheInfo?.cached && (
              <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-[#4CC38A]/12 border border-[#4CC38A]/30 text-[13px] text-[#4CC38A]">
                <Database className="w-3.5 h-3.5" />
                Видео уже в кэше — запустится без повторной загрузки
                {cacheInfo.height ? ` (${cacheInfo.height}p)` : ""}
              </span>
            )}
            <button
              type="button"
              onClick={onClose}
              className="p-1.5 rounded-lg text-[#9CA3AF] hover:text-[#F3F4F6] hover:bg-white/[0.06] transition-colors"
              aria-label="Закрыть"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* 2-Column Body */}
        <div className="flex-1 grid grid-cols-1 lg:grid-cols-[1fr_320px] min-h-0 overflow-hidden">
          {/* Left: 5 steps */}
          <div className="flex flex-col min-h-0 border-r border-white/[0.08]">
            {/* Step Tabs */}
            <div className="px-6 pt-4 pb-3 border-b border-white/[0.08] flex flex-wrap gap-1.5">
              {visibleSteps.map((s, idx) => {
                const active = step === s.id;
                return (
                  <button
                    key={s.id}
                    type="button"
                    onClick={() => setStep(s.id)}
                    aria-current={active ? "step" : undefined}
                    className={`flex-1 min-w-[118px] px-3 py-2 rounded-xl text-left border transition-colors ${
                      active
                        ? "bg-[#18181B] border-white/[0.18]"
                        : "bg-transparent border-white/[0.06] hover:bg-white/[0.04]"
                    }`}
                  >
                    <span
                      className={`flex items-center gap-1.5 text-[13px] font-medium ${
                        active ? "text-[#F4F4F5]" : "text-[#A1A1AA]"
                      }`}
                    >
                      <span className={active ? "text-[#F4F4F5] tabular-nums" : "text-[#9CA3AF] tabular-nums"}>
                        {idx + 1}
                      </span>
                      {s.icon}
                      <span className="truncate">{s.label}</span>
                    </span>
                    <span className="block mt-0.5 pl-[22px] text-[12.5px] text-[#9CA3AF] truncate">
                      {stepHint(s.id)}
                    </span>
                  </button>
                );
              })}
            </div>

            {/* Step Content */}
            <div className="flex-1 overflow-y-auto p-6 pb-10 space-y-5">
              {step === "frame" && (
                <>
                  <div>
                    <label className="block text-[13px] text-[#9CA3AF] mb-2">Тип контента</label>
                    <div className="grid grid-cols-3 gap-2">
                      {(
                        [
                          ["video", "Обычное видео"],
                          ["stream_vod", "Стрим / запись"],
                          ["movies", "Фильм / Сериал"],
                        ] as const
                      ).map(([val, label]) => (
                        <button
                          key={val}
                          type="button"
                          onClick={() => {
                            if (val === "movies") {
                              patch({ source_mode: val, ...EMPTY_RETENTION });
                              setPreviewRetention("");
                            } else {
                              patch({ source_mode: val });
                            }
                          }}
                          className={`px-3 py-2.5 rounded-xl border text-[13px] font-medium transition-colors ${
                            draft.source_mode === val
                              ? "bg-[#18181B] border-white/[0.16] text-[#F3F4F6]"
                              : "bg-[#09090B] border-white/[0.08] text-[#9CA3AF] hover:text-[#F3F4F6]"
                          }`}
                        >
                          {label}
                        </button>
                      ))}
                    </div>
                  </div>

                  <div>
                    <label className="block text-[13px] text-[#A1A1AA] mb-2">Режим кадра 9:16</label>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                      {(
                        [
                          ["auto", "Авто", "Умный кроп следит за лицом спикера"],
                          ...(draft.source_mode !== "movies"
                            ? ([
                                ["split", "Вебка + экран", "Верх - вебка, низ - экран или игра"],
                                ["webcam_retention", "Вебка + залипалка", "Сверху кроп вебки, снизу залипалка"],
                                ["webcam_blur", "Вебка по центру, блюр", "Вебка в центре, сверху и снизу размытый фон"],
                              ] as const)
                            : []),
                          ["blur", "Размытый фон", "Весь широкий кадр на размытом фоне"],
                          ["center", "Центр", "Быстрая обрезка по центру"],
                          ["full_retention", "Весь кадр + залипалка", "Сверху видео целиком, снизу ролик-вставка"],
                        ] as const
                      ).map(([val, title, desc]) => (
                        <button
                          key={val}
                          type="button"
                          onClick={() => {
                            const chosenPreset = String(
                              draft.retention_preset || assets?.retention_presets?.[0]?.id || ""
                            );
                            const retentionPatch =
                              val === "webcam_retention" || val === "full_retention"
                                ? {
                                    retention_enabled: true,
                                    retention_preset: chosenPreset,
                                    retention_video: "",
                                    retention_videos: chosenPreset ? [chosenPreset] : [],
                                  }
                                : {};
                            patch({
                              crop_mode: val,
                              ...(val === "split" ||
                              val === "webcam_retention" ||
                              val === "webcam_blur"
                                ? {
                                    webcam_locked: true,
                                    webcam_region:
                                      Array.isArray(draft.webcam_region) && draft.webcam_region.length === 4
                                        ? draft.webcam_region
                                        : ([0.69, 0.66, 0.3, 0.33] as [number, number, number, number]),
                                  }
                                : {}),
                              ...(val === "split"
                                ? EMPTY_RETENTION
                                : isRetentionMode(val)
                                ? retentionPatch
                                : EMPTY_RETENTION),
                            });
                            if (!isRetentionMode(val) || val === "split") setPreviewRetention("");
                          }}
                          aria-pressed={draft.crop_mode === val}
                          className={`flex items-start gap-3 p-3 rounded-xl border text-left transition-colors ${
                            draft.crop_mode === val
                              ? "bg-[#18181B] border-white/[0.2]"
                              : "bg-[#09090B] border-white/[0.08] hover:border-white/[0.16]"
                          }`}
                        >
                          <FrameGlyph mode={val} />
                          <span className="min-w-0">
                            <span className="block text-[13px] font-medium text-[#F4F4F5]">{title}</span>
                            <span className="block mt-0.5 text-[12.5px] text-[#9CA3AF] leading-relaxed">{desc}</span>
                          </span>
                        </button>
                      ))}
                    </div>
                  </div>

                  {(draft.crop_mode === "split" ||
                    draft.crop_mode === "webcam_retention" ||
                    draft.crop_mode === "webcam_blur") &&
                    draft.source_mode !== "movies" && (
                    <div className="p-4 rounded-xl bg-[#09090B] border border-white/[0.08] space-y-3">
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-[13px] font-medium text-[#F3F4F6]">Зона веб-камеры</span>
                        <button
                          type="button"
                          onClick={() => onOpenWebcamPicker(draft.webcam_region, (region) =>
                            setDraft(prev => ({ ...prev, webcam_region: region, webcam_locked: true }))
                          )}
                          className="px-2.5 py-1 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[13px] text-[#F3F4F6]"
                        >
                          Выбрать на кадре / по скриншоту (Ctrl+V)
                        </button>
                      </div>
                      <div>
                        <div className="text-[13px] text-[#9CA3AF] mb-1.5">Быстрый выбор угла (работает до скачивания видео)</div>
                        <div className="grid grid-cols-5 gap-1.5">
                          {(
                            [
                              { label: "Авто", locked: false, region: [0.69, 0.66, 0.3, 0.33] as [number, number, number, number] },
                              { label: "Левый низ", locked: true, region: [0.01, 0.66, 0.3, 0.33] as [number, number, number, number] },
                              { label: "Правый низ", locked: true, region: [0.69, 0.66, 0.3, 0.33] as [number, number, number, number] },
                              { label: "Левый верх", locked: true, region: [0.01, 0.01, 0.3, 0.33] as [number, number, number, number] },
                              { label: "Правый верх", locked: true, region: [0.69, 0.01, 0.3, 0.33] as [number, number, number, number] },
                            ] as const
                          ).map((preset) => {
                            const isSelected = !preset.locked
                              ? !draft.webcam_locked
                              : Boolean(draft.webcam_locked) &&
                                Math.abs((draft.webcam_region?.[0] ?? 0) - preset.region[0]) < 0.05 &&
                                Math.abs((draft.webcam_region?.[1] ?? 0) - preset.region[1]) < 0.05;
                            return (
                              <button
                                key={preset.label}
                                type="button"
                                onClick={() =>
                                  patch({
                                    crop_mode: draft.crop_mode,
                                    webcam_locked: preset.locked,
                                    webcam_region: preset.region,
                                  })
                                }
                                className={`px-2 py-1.5 rounded-lg border text-[13px] font-medium transition-colors ${
                                  isSelected
                                    ? "bg-[#18181B] border-white/[0.16] text-[#F3F4F6]"
                                    : "bg-[#09090B] border-white/[0.08] text-[#9CA3AF] hover:text-[#F3F4F6]"
                                }`}
                              >
                                {preset.label}
                              </button>
                            );
                          })}
                        </div>
                      </div>
                      <div className="flex items-center gap-4">
                        <label className="inline-flex items-center gap-2 text-[13px] text-[#D1D5DB] cursor-pointer">
                          <input
                            type="checkbox"
                            checked={draft.cam_top}
                            onChange={(e) => patch({ cam_top: e.target.checked })}
                            className="rounded accent-[#E4E4E7]"
                          />
                          Вебка сверху
                        </label>
                        <div className="flex-1 flex items-center gap-2">
                          <span className="text-[13px] text-[#9CA3AF] shrink-0">Доля вебки:</span>
                          <input
                            type="range"
                            min={20}
                            max={55}
                            value={draft.cam_pct}
                            onChange={(e) => patch({ cam_pct: Number(e.target.value) })}
                            className="flex-1"
                          />
                          <span className="text-[13px] text-[#F3F4F6] tabular-nums w-9 text-right">
                            {draft.cam_pct}%
                          </span>
                        </div>
                      </div>
                    </div>
                  )}

                  {draft.source_mode === "movies" && (
                    <div className="space-y-3">
                      <label className="inline-flex items-center gap-2 text-[13px] text-[#D1D5DB] cursor-pointer">
                        <input
                          type="checkbox"
                          checked={draft.movie_autocrop !== false}
                          onChange={(e) => patch({ movie_autocrop: e.target.checked })}
                          className="rounded accent-[#E4E4E7]"
                        />
                        Автоматически удалять чёрные полосы (letterbox)
                      </label>

                      <div className="p-3.5 rounded-xl bg-[#09090B] border border-white/[0.08] space-y-3">
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-[13px] font-medium text-[#F4F4F5]">Плашка номера части</span>
                          <label className="inline-flex items-center gap-2 text-[13px] text-[#D1D5DB] cursor-pointer">
                            <input
                              type="checkbox"
                              checked={draft.part_badge_enabled !== false && draft.movie_part_badge !== false}
                              onChange={(e) =>
                                patch({
                                  part_badge_enabled: e.target.checked,
                                  movie_part_badge: e.target.checked,
                                })
                              }
                              className="rounded accent-[#E4E4E7]"
                            />
                            Показывать «{draft.part_badge_prefix || "Часть"} N»
                          </label>
                        </div>

                        {draft.part_badge_enabled !== false && draft.movie_part_badge !== false && (
                          <div className="space-y-3 pt-1">
                            <div className="grid grid-cols-2 gap-3">
                              <div>
                                <label className="block text-[13px] text-[#9CA3AF] mb-1">Текст</label>
                                <input
                                  type="text"
                                  value={draft.part_badge_prefix ?? "Часть"}
                                  onChange={(e) => patch({ part_badge_prefix: e.target.value })}
                                  placeholder="Часть"
                                  className="w-full bg-[#111113] border border-white/[0.08] rounded-lg px-2.5 py-1.5 text-[13px] text-[#F4F4F5]"
                                />
                              </div>
                              <div>
                                <label className="block text-[13px] text-[#9CA3AF] mb-1">Начать с №</label>
                                <input
                                  type="number"
                                  min={1}
                                  value={draft.part_start_number ?? draft.movie_start_part ?? 1}
                                  onChange={(e) => {
                                    const num = Math.max(1, Number(e.target.value) || 1);
                                    patch({ part_start_number: num, movie_start_part: num });
                                  }}
                                  className="w-full bg-[#111113] border border-white/[0.08] rounded-lg px-2.5 py-1.5 text-[13px] text-[#F4F4F5] tabular-nums"
                                />
                              </div>
                            </div>

                            <div>
                              <div className="flex justify-between text-[13px] mb-1 tabular-nums">
                                <span className="text-[#9CA3AF]">Положение Y (можно перетащить на превью)</span>
                                <span className="text-[#F4F4F5]">{draft.part_badge_y ?? 140} px</span>
                              </div>
                              <input
                                type="range"
                                min={40}
                                max={1750}
                                step={10}
                                value={draft.part_badge_y ?? 140}
                                onChange={(e) => patch({ part_badge_y: Number(e.target.value) })}
                                className="w-full"
                              />
                            </div>

                            <div>
                              <label className="block text-[13px] text-[#9CA3AF] mb-1">Выравнивание по горизонтали</label>
                              <div className="grid grid-cols-3 gap-1.5">
                                {(
                                  [
                                    ["left", "Слева"],
                                    ["center", "Центр"],
                                    ["right", "Справа"],
                                  ] as const
                                ).map(([al, lbl]) => (
                                  <button
                                    key={al}
                                    type="button"
                                    onClick={() => patch({ part_badge_x_align: al, part_badge_x: null })}
                                    className={`px-2 py-1.5 rounded-lg border text-[13px] transition-colors ${
                                      (draft.part_badge_x_align || "center") === al && draft.part_badge_x == null
                                        ? "bg-[#18181B] border-white/[0.16] text-[#F4F4F5]"
                                        : "bg-[#111113] border-white/[0.08] text-[#9CA3AF]"
                                    }`}
                                  >
                                    {lbl}
                                  </button>
                                ))}
                              </div>
                            </div>
                          </div>
                        )}
                      </div>
                    </div>
                  )}

                </>
              )}

              {step === "retention" && (
                <div className="space-y-4">
                  <div>
                    <div className="text-[13px] font-medium text-[#F4F4F5]">Нужна ли залипалка снизу?</div>
                    <p className="mt-1 text-[13px] text-[#9CA3AF] leading-relaxed">
                      Короткий ролик внизу кадра. Если не уверены, оставьте «Нет»: клип будет чище.
                    </p>
                  </div>

                  <div className="grid grid-cols-2 gap-2">
                    {(
                      [
                        { on: true, title: "Да", desc: "Ролик или стиль внизу кадра" },
                        { on: false, title: "Нет", desc: "Чистый кадр без нижней вставки" },
                      ] as const
                    ).map((opt) => {
                      const retentionOn = draft.retention_enabled !== false;
                      const active = opt.on ? retentionOn : !retentionOn;
                      return (
                        <button
                          key={String(opt.on)}
                          type="button"
                          onClick={() => {
                            if (opt.on) {
                              const keepMode =
                                draft.crop_mode === "full_retention" ||
                                draft.crop_mode === "webcam_retention";
                              const chosenPreset = String(
                                draft.retention_preset || assets?.retention_presets?.[0]?.id || ""
                              );
                              const hasVideos =
                                Array.isArray(draft.retention_videos) && draft.retention_videos.length > 0;
                              patch({
                                retention_enabled: true,
                                retention_preset: chosenPreset,
                                retention_videos: hasVideos
                                  ? draft.retention_videos
                                  : chosenPreset
                                  ? [chosenPreset]
                                  : [],
                                ...(keepMode ? {} : { crop_mode: "full_retention" }),
                              });
                            } else {
                              const nextMode =
                                draft.crop_mode === "webcam_retention"
                                  ? "webcam_blur"
                                  : isRetentionMode(draft.crop_mode)
                                  ? "blur"
                                  : draft.crop_mode;
                              patch({
                                ...EMPTY_RETENTION,
                                ...(nextMode !== draft.crop_mode ? { crop_mode: nextMode } : {}),
                              });
                              setPreviewRetention("");
                            }
                          }}
                          className={`p-3 rounded-xl border text-left transition-colors ${
                            active
                              ? "bg-[#18181B] border-white/[0.18] text-[#F4F4F5]"
                              : "bg-[#09090B] border-white/[0.08] text-[#9CA3AF] hover:border-white/[0.16]"
                          }`}
                        >
                          <div className="text-[13px] font-medium">{opt.title}</div>
                          <div className="mt-0.5 text-[12.5px] text-[#9CA3AF] leading-relaxed">{opt.desc}</div>
                        </button>
                      );
                    })}
                  </div>

                  <p className="text-[12.5px] text-[#9CA3AF] leading-relaxed">
                    Залипалка работает в раскладках «Весь кадр + залипалка» и «Вебка + залипалка». Выбрать
                    раскладку можно на шаге 1.
                  </p>

                  {draft.retention_enabled !== false && (
                    <>
                      <RetentionVideoControls
                        retentionVideo={draft.retention_video || ""}
                        retentionVideos={draft.retention_videos}
                        retentionPreset={String(draft.retention_preset || "")}
                        retentionHeightPct={draft.retention_height_pct ?? 50}
                        retentions={retentionsList}
                        presets={assets?.retention_presets || []}
                        previewKey={activePreviewRetention}
                        onPreviewChange={setPreviewRetention}
                        cropMode={draft.crop_mode}
                        retentionEnabled
                        onChange={patch}
                        onRetentionsUpdated={setLocalRetentions}
                      />
                      <label className="flex items-start gap-2.5 p-3 rounded-xl bg-[#09090B] border border-white/[0.08] cursor-pointer">
                        <input
                          type="checkbox"
                          checked={draft.retention_random_start === true}
                          onChange={(e) => patch({ retention_random_start: e.target.checked })}
                          className="mt-0.5 rounded accent-[#E4E4E7]"
                        />
                        <span>
                          <span className="block text-[13px] font-medium text-[#F4F4F5]">
                            Случайный старт залипалки
                          </span>
                          <span className="block mt-0.5 text-[12.5px] text-[#9CA3AF] leading-relaxed">
                            Выкл: залипалка всегда стартует с 0:00 и зацикливается с начала.
                            Вкл: для длинного геймплея берётся случайный момент старта.
                          </span>
                        </span>
                      </label>
                    </>
                  )}

                  {draft.retention_enabled === false && (
                    <div className="rounded-xl border border-white/[0.08] bg-[#09090B] p-4 text-[13px] text-[#9CA3AF] leading-relaxed">
                      Залипалка выключена. Ничего не отмечено и в рендер не попадёт. Включите «Да», чтобы выбрать
                      стиль или загрузить своё видео.
                    </div>
                  )}
                </div>
              )}

              {step === "subs" && (
                <>
                  <div>
                    <label className="block text-[13px] text-[#9CA3AF] mb-2">Режим субтитров</label>
                    <div className="grid grid-cols-3 gap-2">
                      {(["Караоке", "Фразы", "Выкл"] as const).map((st) => (
                        <button
                          key={st}
                          type="button"
                          onClick={() => patch({ sub_style: st })}
                          className={`px-3 py-2.5 rounded-xl border text-[13px] font-medium transition-colors ${
                            draft.sub_style === st
                              ? "bg-[#18181B] border-white/[0.16] text-[#F3F4F6]"
                              : "bg-[#09090B] border-white/[0.08] text-[#9CA3AF] hover:text-[#F3F4F6]"
                          }`}
                        >
                          {st}
                        </button>
                      ))}
                    </div>
                  </div>

                  {draft.sub_style !== "Выкл" && (
                    <div className="grid grid-cols-2 gap-4">
                      <div>
                        <label className="block text-[13px] text-[#9CA3AF] mb-1.5">Шрифт</label>
                        <select
                          value={draft.sub_font}
                          onChange={(e) => patch({ sub_font: e.target.value })}
                          className="w-full bg-[#09090B] border border-white/[0.08] rounded-lg px-3 py-2 text-[13px] text-[#F3F4F6]"
                        >
                          {fonts.map((f) => (
                            <option key={f} value={f}>
                              {f}
                            </option>
                          ))}
                        </select>
                      </div>

                      <div>
                        <label className="block text-[13px] text-[#9CA3AF] mb-1.5">Модель Whisper</label>
                        <select
                          value={draft.sub_model}
                          onChange={(e) => patch({ sub_model: e.target.value })}
                          className="w-full bg-[#09090B] border border-white/[0.08] rounded-lg px-3 py-2 text-[13px] text-[#F3F4F6]"
                        >
                          <option value="auto">auto (рекомендуется)</option>
                          <option value="small">small (быстрее)</option>
                          <option value="medium">medium</option>
                          <option value="large-v3-turbo">large-v3-turbo (точнее)</option>
                        </select>
                      </div>

                      <div>
                        <div className="flex justify-between text-[13px] mb-1">
                          <span className="text-[#9CA3AF]">Размер шрифта</span>
                          <span className="text-[#F3F4F6] tabular-nums">{draft.sub_size} px</span>
                        </div>
                        <input
                          type="range"
                          min={56}
                          max={136}
                          step={2}
                          value={draft.sub_size}
                          onChange={(e) => patch({ sub_size: Number(e.target.value) })}
                          className="w-full"
                        />
                      </div>

                      <div>
                        <div className="flex justify-between text-[13px] mb-1">
                          <span className="text-[#9CA3AF]">Позиция субтитров</span>
                          <span className="text-[#F3F4F6] tabular-nums">
                            {draft.subtitle_y_pct == null ? "Авто" : `${Math.round(draft.subtitle_y_pct)}%`}
                          </span>
                        </div>
                        <div className="flex flex-wrap items-center gap-1.5 mb-1.5">
                          {([
                            ["Авто", null],
                            ["Сверху", 22],
                            ["Центр", 50],
                            ["Снизу", 78],
                          ] as const).map(([label, value]) => (
                            <button
                              key={label}
                              type="button"
                              onClick={() => patch({ subtitle_y_pct: value })}
                              className={`px-2 py-1 rounded-lg border text-[13px] transition-colors ${
                                (draft.subtitle_y_pct ?? null) === value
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
                          value={draft.subtitle_y_pct ?? 78}
                          onChange={(e) => patch({ subtitle_y_pct: Number(e.target.value) })}
                          className="w-full"
                        />
                        <p className="text-[12.5px] text-[#9CA3AF] mt-1">
                          Можно перетащить блок субтитров прямо на превью 9:16
                        </p>
                      </div>

                      <div
                        className={draft.subtitle_y_pct != null ? "opacity-50" : ""}
                        title={
                          draft.subtitle_y_pct != null
                            ? "Отступ снизу работает, когда позиция субтитров — «Авто»"
                            : undefined
                        }
                      >
                        <div className="flex justify-between text-[13px] mb-1">
                          <span className="text-[#9CA3AF]">
                            {draft.subtitle_y_pct == null
                              ? "Отступ субтитров снизу"
                              : "Отступ снизу (сначала выберите «Авто» в позиции)"}
                          </span>
                          <span className="text-[#F3F4F6] tabular-nums">{draft.sub_margin_v} px</span>
                        </div>
                        <input
                          type="range"
                          min={120}
                          max={850}
                          step={10}
                          disabled={draft.subtitle_y_pct != null}
                          value={draft.sub_margin_v}
                          onChange={(e) => patch({ sub_margin_v: Number(e.target.value) })}
                          className="w-full disabled:cursor-not-allowed"
                        />
                      </div>

                      <div className="col-span-2 space-y-3">
                        <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-4">
                          <ColorPalettePicker
                            label="Цвет текста"
                            value={draft.sub_color || "#FFFFFF"}
                            onChange={(hex) => patch({ sub_color: hex })}
                          />
                          <div
                            className={
                              draft.sub_highlight_enabled === false || !karaokeMode ? "opacity-50" : ""
                            }
                            title={karaokeMode ? undefined : "Подсветка работает только в режиме «Караоке»"}
                          >
                            <ColorPalettePicker
                              label={karaokeMode ? "Цвет подсветки слова" : "Цвет подсветки (только караоке)"}
                              value={draft.sub_accent_color || accentFallback}
                              onChange={(hex) => patch({ sub_accent_color: hex })}
                            />
                          </div>
                          <div
                            className={
                              draft.sub_outline_enabled === false ? "opacity-65" : ""
                            }
                          >
                            <ColorPalettePicker
                              label="Цвет обводки"
                              value={draft.sub_outline_color || "#000000"}
                              onChange={(hex) => patch({ sub_outline_color: hex })}
                            />
                          </div>
                        </div>
                        <p className="text-[12px] text-[#9CA3AF]">
                          Цвета можно менять в любой момент: выбранные значения сохранятся, даже если эффект
                          временно выключен. Подсветка и заглавные буквы работают в режиме «Караоке».
                        </p>
                        <div className="flex flex-wrap items-center gap-4">
                          <label className="inline-flex items-center gap-2 text-[13px] text-[#D1D5DB] cursor-pointer">
                            <input
                              type="checkbox"
                              checked={draft.sub_outline_enabled !== false}
                              onChange={(e) => patch({ sub_outline_enabled: e.target.checked })}
                              className="rounded accent-[#E4E4E7]"
                            />
                            Обводка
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
                              checked={draft.sub_highlight_enabled !== false}
                              onChange={(e) => patch({ sub_highlight_enabled: e.target.checked })}
                              className="rounded accent-[#E4E4E7] disabled:opacity-40"
                            />
                            Подсветка слова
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
                              checked={draft.sub_caps}
                              onChange={(e) => patch({ sub_caps: e.target.checked })}
                              className="rounded accent-[#E4E4E7] disabled:opacity-40"
                            />
                            Заглавные буквы (CAPS)
                          </label>
                        </div>
                      </div>
                    </div>
                  )}

                  <label
                    className={`flex items-start gap-2.5 p-3 rounded-xl bg-[#09090B] border border-white/[0.08] ${
                      draft.sub_style === "Выкл" ? "opacity-55" : "cursor-pointer"
                    }`}
                    title={draft.sub_style === "Выкл" ? "Сначала включите субтитры" : undefined}
                  >
                    <input
                      type="checkbox"
                      disabled={draft.sub_style === "Выкл"}
                      checked={draft.randomize_style_per_clip === true}
                      onChange={(e) => patch({ randomize_style_per_clip: e.target.checked })}
                      className="mt-0.5 rounded accent-[#E4E4E7] disabled:opacity-40"
                    />
                    <span>
                      <span className="block text-[13px] font-medium text-[#F4F4F5]">
                        Каждому клипу — свой случайный стиль субтитров
                      </span>
                      <span className="block mt-0.5 text-[12.5px] text-[#9CA3AF] leading-relaxed">
                        При запуске каждый клип получит свой набор шрифта, цветов, обводки, размера и позиции.
                        Настройки субтитров ниже будут заменены для каждого клипа.
                      </span>
                    </span>
                  </label>

                  <HyperframesControls
                    value={draft}
                    fallback={draft}
                    onChange={patch}
                  />

                  <HookControls
                    mode="wizard"
                    value={draft}
                    fonts={fonts}
                    sampleText={sampleHookText}
                    onSampleTextChange={setSampleHookText}
                    onChange={patch}
                  />

                  <BannerControls
                    value={draft}
                    fallback={draft}
                    banners={assets?.banners || []}
                    onChange={patch}
                    onUploadBanner={onUploadBanner}
                  />
                </>
              )}

              {step === "slicing" && (
                <div className="space-y-4">
                  <div className="rounded-xl border border-white/[0.08] bg-[#09090B] p-3.5 space-y-2">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[13px] font-medium text-[#F4F4F5]">Диапазон нарезки</span>
                      <span className="text-[12.5px] text-[#9CA3AF]">Пусто - всё видео</span>
                    </div>
                    <div className="grid grid-cols-2 gap-2">
                      <label className="space-y-1">
                        <span className="block text-[12.5px] text-[#9CA3AF]">Начало</span>
                        <input
                          type="text"
                          inputMode="numeric"
                          value={String(draft.range_start ?? "")}
                          placeholder="00:00:00"
                          onChange={(e) => patch({ range_start: e.target.value })}
                          className="w-full bg-[#111113] border border-white/[0.08] rounded-lg px-3 py-2 text-[13px] text-[#F4F4F5] tabular-nums placeholder:text-[#9CA3AF]"
                        />
                      </label>
                      <label className="space-y-1">
                        <span className="block text-[12.5px] text-[#9CA3AF]">Конец</span>
                        <input
                          type="text"
                          inputMode="numeric"
                          value={String(draft.range_end ?? "")}
                          placeholder="01:00:00"
                          onChange={(e) => patch({ range_end: e.target.value })}
                          className="w-full bg-[#111113] border border-white/[0.08] rounded-lg px-3 py-2 text-[13px] text-[#F4F4F5] tabular-nums placeholder:text-[#9CA3AF]"
                        />
                      </label>
                    </div>
                    <p className="text-[12.5px] text-[#9CA3AF] leading-relaxed">
                      Обрабатывается только этот отрезок: Whisper, AI/E5 и рендер работают быстрее.
                      Формат ЧЧ:ММ:СС, ММ:СС или секунды.
                    </p>
                    {validateTimeRange(draft.range_start, draft.range_end) && (
                      <p className="text-[12.5px] text-[#E57373]">
                        {validateTimeRange(draft.range_start, draft.range_end)}
                      </p>
                    )}
                  </div>

                  {draft.source_mode === "movies" ? (
                    <div className="grid grid-cols-2 gap-4">
                      <div className="col-span-2 flex gap-2">
                        {(
                          [
                            ["parts", "Последовательно на части"],
                            ["highlights", "Автопоиск моментов"],
                          ] as const
                        ).map(([m, label]) => (
                          <button
                            key={m}
                            type="button"
                            onClick={() => patch({ movie_split_mode: m })}
                            className={`flex-1 px-3 py-2 rounded-xl border text-[13px] font-medium ${
                              (draft.movie_split_mode || "parts") === m
                                ? "bg-[#18181B] border-white/[0.16] text-[#F3F4F6]"
                                : "bg-[#09090B] border-white/[0.08] text-[#9CA3AF]"
                            }`}
                          >
                            {label}
                          </button>
                        ))}
                      </div>
                      <div>
                        <label className="block text-[13px] text-[#9CA3AF] mb-1">Длина части (сек)</label>
                        <input
                          type="number"
                          min={20}
                          max={draft.music_file ? 59 : 300}
                          value={draft.movie_part_len ?? 75}
                          onChange={(e) => {
                            const raw = Number(e.target.value);
                            if (Number.isFinite(raw) && raw > 0) {
                              const limited = draft.music_file ? Math.min(raw, 59) : raw;
                              patch({ movie_part_len: limited, clip_len: limited });
                            }
                          }}
                          className="w-full bg-[#09090B] border border-white/[0.08] rounded-lg px-3 py-2 text-[13px] text-[#F3F4F6] tabular-nums"
                        />
                      </div>
                      <div>
                        <label className="block text-[13px] text-[#9CA3AF] mb-1">Начать с части №</label>
                        <input
                          type="number"
                          min={1}
                          value={draft.part_start_number ?? draft.movie_start_part ?? 1}
                          onChange={(e) => {
                            const num = Math.max(1, Number(e.target.value) || 1);
                            patch({ part_start_number: num, movie_start_part: num });
                          }}
                          className="w-full bg-[#09090B] border border-white/[0.08] rounded-lg px-3 py-2 text-[13px] text-[#F3F4F6] tabular-nums"
                        />
                      </div>
                    </div>
                  ) : (
                    <>
                      <div>
                        <label className="block text-[13px] text-[#9CA3AF] mb-2">Поиск моментов</label>
                        <div className="grid grid-cols-2 gap-2">
                          {(
                            [
                              ["local", "Автопоиск моментов", "Энергия звука, пики речи и ключевые фразы"],
                              ["duration", "Равномерно по длине", "Для фильмов, сериалов и подкастов"],
                              ["timecodes", "Свои таймкоды", "Ручной список интервалов"],
                            ] as const
                          ).map(([val, title, desc]) => {
                            const effectiveMode = draft.mode === "ai" ? "local" : draft.mode;
                            return (
                            <button
                              key={val}
                              type="button"
                              onClick={() => patch({ mode: val })}
                              className={`p-3 rounded-xl border text-left transition-colors ${
                                effectiveMode === val
                                  ? "bg-[#18181B] border-white/[0.16] text-[#F3F4F6]"
                                  : "bg-[#09090B] border-white/[0.08] text-[#9CA3AF]"
                              }`}
                            >
                              <div className="text-[13px] font-medium text-[#F3F4F6] inline-flex items-center gap-1.5">
                                {title}
                              </div>
                              <div className="text-[13px] text-[#9CA3AF] mt-0.5">{desc}</div>
                            </button>
                            );
                          })}
                        </div>
                      </div>

                      {(draft.mode === "local" || draft.mode === "ai") && (
                        <div className="p-3 rounded-xl bg-[#09090B] border border-white/[0.08] space-y-2">
                          <div className="text-[13px] text-[#9CA3AF]">Движок автопоиска</div>
                          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                            {(
                              [
                                [
                                  "smart",
                                  "Умный поиск (E5)",
                                  "Смысл и хуки, чистые границы. E5 (~120 МБ скачается один раз)",
                                ],
                                [
                                  "ai",
                                  "AI-отбор (Gemini)",
                                  "Понимает смысл, шутки и эмоции, сам ставит ровные границы и хуки · лимит 12/час",
                                ],
                                [
                                  "fast",
                                  "Быстрый поиск",
                                  "Классический поиск по пикам звука и речи без доп. моделей",
                                ],
                              ] as const
                            ).map(([eng, title, desc]) => {
                              const active = (draft.search_engine || "smart") === eng;
                              return (
                                <button
                                  key={eng}
                                  type="button"
                                  onClick={() => patch({ search_engine: eng })}
                                  className={`p-2.5 rounded-lg border text-left transition-colors ${
                                    active
                                      ? "bg-[#18181B] border-white/[0.16] text-[#F3F4F6]"
                                      : "bg-[#111113] border-white/[0.06] text-[#9CA3AF]"
                                  }`}
                                >
                                  <div className="text-[13px] font-medium text-[#F3F4F6] inline-flex items-center gap-1.5">
                                    {eng === "ai" && <Sparkles className="w-3.5 h-3.5 text-[#F4F4F5]" />}
                                    {title}
                                  </div>
                                  <div className="text-[12.5px] text-[#9CA3AF] mt-0.5 leading-snug">{desc}</div>
                                </button>
                              );
                            })}
                          </div>

                          {(draft.search_engine || "smart") === "ai" && (
                            <div className="text-[12.5px] text-[#9CA3AF] leading-relaxed">
                              AI-отбор не откатывается на локальный поиск: при лимите или ошибке задача
                              остановится с понятным сообщением. Лимит — 12 запросов в час.
                            </div>
                          )}

                          {(draft.search_engine || "smart") === "smart" && (
                            <div className="pt-2 border-t border-white/[0.06] space-y-2">
                              <div className="text-[13px] text-[#9CA3AF]">Стратегия отбора</div>
                              <div className="grid grid-cols-2 gap-2">
                                {(
                                  [
                                    ["strict", "Только сильные"],
                                    ["fill", "Добирать до лимита"],
                                  ] as const
                                ).map(([fm, label]) => {
                                  const active = (draft.smart_fill_mode || "strict") === fm;
                                  return (
                                    <button
                                      key={fm}
                                      type="button"
                                      onClick={() => patch({ smart_fill_mode: fm })}
                                      className={`px-3 py-1.5 rounded-lg border text-[13px] font-medium transition-colors ${
                                        active
                                          ? "bg-[#18181B] border-white/[0.16] text-[#F3F4F6]"
                                          : "bg-[#111113] border-white/[0.06] text-[#9CA3AF]"
                                      }`}
                                    >
                                      {label}
                                    </button>
                                  );
                                })}
                              </div>
                              <div className="text-[13px] text-[#A1A1AA] leading-snug">
                                {(draft.smart_fill_mode || "strict") === "strict"
                                  ? "Предпочитает сильное начало и законченную мысль. Длина клипа примерная, клипов может быть меньше лимита."
                                  : "Добавляет более спокойные фрагменты до лимита. Пропускает повторы и явную рекламу."}
                              </div>
                            </div>
                          )}
                        </div>
                      )}

                      {draft.mode === "timecodes" ? (
                        <div>
                          <label className="block text-[13px] text-[#9CA3AF] mb-1.5">
                            Таймкоды (каждый интервал с новой строки)
                          </label>
                          <textarea
                            rows={4}
                            value={draft.timecodes}
                            onChange={(e) => patch({ timecodes: e.target.value })}
                            className="w-full bg-[#09090B] border border-white/[0.08] rounded-lg px-3 py-2 text-[13px] text-[#F3F4F6] font-mono"
                          />
                        </div>
                      ) : (
                        <div className="grid grid-cols-2 gap-4">
                          <div>
                            <div className="flex items-center justify-between gap-2 text-[13px] mb-1">
                              <span className="text-[#9CA3AF]">
                                {(draft.mode === "local" || draft.mode === "ai") &&
                                (draft.search_engine || "smart") === "smart"
                                  ? (draft.smart_fill_mode || "strict") === "strict"
                                    ? "Максимум клипов (потолок)"
                                    : "Сколько клипов нарезать"
                                  : "Количество клипов"}
                              </span>
                              <input
                                type="number"
                                min={1}
                                max={50}
                                value={draft.ai_count}
                                onChange={(e) => {
                                  const n = Math.max(1, Math.min(50, Number(e.target.value) || 1));
                                  patch({ ai_count: n });
                                }}
                                className="w-14 px-1.5 py-0.5 rounded bg-[#09090B] border border-white/[0.1] text-right text-[13px] text-[#F3F4F6] tabular-nums"
                              />
                            </div>
                            <input
                              type="range"
                              min={1}
                              max={50}
                              value={Math.min(50, Math.max(1, draft.ai_count))}
                              onChange={(e) => patch({ ai_count: Number(e.target.value) })}
                              className="w-full"
                            />
                          </div>
                          <div>
                            <div className="flex justify-between text-[13px] mb-1">
                              <span className="text-[#9CA3AF]">Целевая длина клипа</span>
                              <span className="text-[#F3F4F6] tabular-nums">{draft.clip_len} сек</span>
                            </div>
                            <input
                              type="range"
                              min={15}
                              max={draft.music_file ? 59 : 120}
                              step={5}
                              value={Math.min(draft.clip_len, draft.music_file ? 59 : 120)}
                              onChange={(e) => patch({ clip_len: Number(e.target.value) })}
                              className="w-full"
                            />
                          </div>
                        </div>
                      )}
                    </>
                  )}

                  <MusicControls
                    value={draft}
                    fallback={draft}
                    music={assets?.music}
                    onChange={patch}
                    onMusicUpdated={onMusicUpdated}
                    onError={(message) => setLaunchError(message)}
                  />

                  <div className="rounded-xl border border-white/[0.08] bg-[#09090B]">
                    <button
                      type="button"
                      onClick={() => setShowAdvanced((v) => !v)}
                      className="w-full flex items-center justify-between gap-2 px-4 py-3 text-[13px] font-medium text-[#D4D4D8] hover:text-[#F4F4F5] transition-colors"
                      aria-expanded={showAdvanced}
                    >
                      <span>Расширенные параметры</span>
                      {showAdvanced ? (
                        <ChevronUp className="w-4 h-4 text-[#9CA3AF]" />
                      ) : (
                        <ChevronDown className="w-4 h-4 text-[#9CA3AF]" />
                      )}
                    </button>

                    {showAdvanced && (
                      <div className="px-4 pb-4 space-y-4 border-t border-white/[0.06] pt-4">
                        <div>
                          <div className="text-[13px] text-[#A1A1AA] mb-2">Качество скачивания исходника</div>
                          <div className="grid grid-cols-3 gap-2">
                            {(["720p", "1080p", "max"] as const).map((q) => (
                              <button
                                key={q}
                                type="button"
                                onClick={() => patch({ max_quality: q })}
                                className={`px-3 py-2 rounded-lg border text-[13px] font-medium ${
                                  (draft.max_quality || "1080p") === q
                                    ? "bg-[#18181B] border-white/[0.16] text-[#F4F4F5]"
                                    : "bg-[#111113] border-white/[0.08] text-[#A1A1AA]"
                                }`}
                              >
                                {q === "max" ? "Максимум" : q}
                              </button>
                            ))}
                          </div>
                        </div>

                        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                          <div>
                            <div className="text-[13px] text-[#A1A1AA] mb-2">Лимит клипов за запуск</div>
                            <div className="grid grid-cols-4 gap-1.5">
                              {([
                                { v: null, label: "Все" },
                                { v: 10, label: "10" },
                                { v: 20, label: "20" },
                                { v: 50, label: "50" },
                              ] as const).map((opt) => {
                                const cur = draft.max_clips ?? null;
                                return (
                                  <button
                                    key={String(opt.v)}
                                    type="button"
                                    onClick={() => patch({ max_clips: opt.v })}
                                    className={`px-2 py-2 rounded-lg border text-[13px] font-medium ${
                                      cur === opt.v
                                        ? "bg-[#18181B] border-white/[0.16] text-[#F4F4F5]"
                                        : "bg-[#111113] border-white/[0.08] text-[#A1A1AA]"
                                    }`}
                                  >
                                    {opt.label}
                                  </button>
                                );
                              })}
                            </div>
                          </div>

                          <div>
                            <div className="text-[13px] text-[#A1A1AA] mb-2">Потоки рендера</div>
                            <div className="grid grid-cols-2 gap-1.5">
                              {([
                                { v: 1, label: "1 (стабильно)" },
                                { v: 2, label: "2 (мощный ПК)" },
                              ] as const).map((opt) => {
                                const cur = draft.render_workers ?? 1;
                                return (
                                  <button
                                    key={opt.v}
                                    type="button"
                                    onClick={() => patch({ render_workers: opt.v })}
                                    className={`px-2 py-2 rounded-lg border text-[13px] font-medium ${
                                      cur === opt.v
                                        ? "bg-[#18181B] border-white/[0.16] text-[#F4F4F5]"
                                        : "bg-[#111113] border-white/[0.08] text-[#A1A1AA]"
                                    }`}
                                  >
                                    {opt.label}
                                  </button>
                                );
                              })}
                            </div>
                          </div>
                        </div>
                      </div>
                    )}
                  </div>
                </div>
              )}

              {step === "uniquify" && (
                <div className="space-y-5">
                  <div>
                    <div className="text-[13px] font-medium text-[#F4F4F5]">Как обработать клипы перед публикацией?</div>
                    <p className="mt-1 text-[13px] text-[#9CA3AF] leading-relaxed max-w-[65ch]">
                      Уникализация меняет технические параметры файла, чтобы он меньше походил на исходный рендер.
                      Всё считается за один проход и почти не нагружает ПК.
                    </p>
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                    {(
                      [
                        {
                          mode: "off",
                          icon: <Ban className="w-4 h-4" />,
                          title: "Выкл",
                          badge: "",
                          desc: "Оригинальный рендер без изменений.",
                          bullets: ["Максимальная скорость", "Файл остаётся как есть"],
                        },
                        {
                          mode: "light",
                          icon: <ZoomIn className="w-4 h-4" />,
                          title: "Лёгкая (авто-зум)",
                          badge: "Рекомендуем",
                          desc: "Мягкие изменения картинки и звука плюс микрозум.",
                          bullets: [
                            "Метаданные смартфона",
                            "Микро-скорость, цвет и звук",
                            "Микрозум в один проход",
                          ],
                        },
                        {
                          mode: "light_no_zoom",
                          icon: <Crop className="w-4 h-4" />,
                          title: "Лёгкая (без зума)",
                          badge: "",
                          desc: "То же самое, но рамка кадра и вебки остаётся точной.",
                          bullets: [
                            "Те же метаданные и звук",
                            "Без зума: кадр не сдвигается",
                            "Один проход",
                          ],
                        },
                      ] as const
                    ).map((opt) => {
                      const active = (draft.uniquify_mode || "off") === opt.mode;
                      return (
                        <button
                          key={opt.mode}
                          type="button"
                          onClick={() =>
                            patch({ uniquify_mode: opt.mode as StudioConfig["uniquify_mode"] })
                          }
                          className={`p-3 rounded-xl border text-left transition-colors ${
                            active
                              ? "bg-[#18181B] border-white/[0.2]"
                              : "bg-[#09090B] border-white/[0.08] hover:border-white/[0.16]"
                          }`}
                          aria-pressed={active}
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className={active ? "text-[#F4F4F5]" : "text-[#A1A1AA]"}>{opt.icon}</span>
                            {opt.badge && (
                              <span className="px-2 py-0.5 rounded-md bg-[#FAFAFA] text-[#09090B] text-[12.5px] font-medium">
                                {opt.badge}
                              </span>
                            )}
                          </div>
                          <div className="mt-2 text-[13px] font-medium text-[#F4F4F5]">{opt.title}</div>
                          <div className="mt-1 text-[12.5px] text-[#9CA3AF] leading-relaxed">{opt.desc}</div>
                          <ul className="mt-2 space-y-1">
                            {opt.bullets.map((b) => (
                              <li key={b} className="flex items-start gap-1.5 text-[12.5px] text-[#A1A1AA] leading-relaxed">
                                <Check className="w-3.5 h-3.5 mt-0.5 shrink-0 text-[#9CA3AF]" />
                                <span>{b}</span>
                              </li>
                            ))}
                          </ul>
                        </button>
                      );
                    })}
                  </div>

                  <div className="rounded-xl border border-white/[0.08] bg-[#09090B] p-4">
                    <div className="text-[13px] font-medium text-[#F4F4F5]">Перед запуском</div>
                    <dl className="mt-3 grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-2">
                      {(
                        [
                          ["Кадр", cropModeLabel(draft.crop_mode)],
                          ["Диапазон", rangeSummary(draft.range_start, draft.range_end)],
                          ["Моменты", momentsSummary],
                          ["Залипалка", retentionSummary(draft)],
                          ["Субтитры", draft.sub_style || "Выкл"],
                          ["Уникализация", uniquifyLabel(draft.uniquify_mode || "off")],
                        ] as const
                      ).map(([label, value]) => (
                        <div key={label} className="flex items-baseline justify-between gap-3 border-b border-white/[0.06] pb-2 last:border-0 sm:last:border-0">
                          <dt className="text-[13px] text-[#9CA3AF]">{label}</dt>
                          <dd className="text-[13px] text-[#F4F4F5] text-right">{value}</dd>
                        </div>
                      ))}
                    </dl>

                    <button
                      type="button"
                      disabled={launching}
                      onClick={() => void handleLaunch()}
                      className="mt-4 w-full px-5 py-3 rounded-xl bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-[14px] font-semibold inline-flex items-center justify-center gap-2 transition-colors disabled:opacity-60"
                    >
                      {launching ? (
                        <Loader2 className="w-4 h-4 animate-spin" />
                      ) : isRerender ? (
                        <RefreshCw className="w-4 h-4" />
                      ) : (
                        <Play className="w-4 h-4 fill-current" />
                      )}
                      {isRerender
                        ? `Пересобрать клипы (${targetClipCount})`
                        : "Запустить нарезку"}
                    </button>
                    {launchError && (
                      <div className="mt-2 text-[13px] text-[#E5484D] leading-relaxed">{launchError}</div>
                    )}
                  </div>
                </div>
              )}
            </div>
          </div>

          {/* Right: Live 9:16 Preview */}
          <div className="p-5 bg-[#09090B] flex flex-col items-center justify-start min-h-0 min-w-0 overflow-y-auto">
            <div className="text-[13px] font-medium text-[#9CA3AF] mb-3">Предпросмотр макета 9:16</div>
            <ClipLivePreview
              config={draft}
              assets={effectiveAssets}
              sampleHookText={sampleHookText}
              previewRetention={previewRetention || undefined}
              onChange={patch}
            />
          </div>
        </div>

        {/* Footer */}
        <div className="modal-compact-foot px-6 py-4 border-t border-white/[0.08] bg-[#111113] flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={handleApplyRandomPreset}
              className="px-3 py-2 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.12] text-[13px] font-medium text-[#F3F4F6] inline-flex items-center gap-1.5 transition-colors"
              title="Случайно выбрать режим кадра, позицию вебки, cam_top, залипалку и стиль текста"
            >
              Случайный пресет
            </button>
            <button
              type="button"
              onClick={handleApplyRandomTextStyle}
              className="px-3 py-2 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[13px] font-medium text-[#F3F4F6] inline-flex items-center gap-1.5 transition-colors"
              title="Случайно выбрать только шрифт, цвета, обводку/подсветку, размер и позицию субтитров"
            >
              Случайный стиль текста
            </button>
            {savingPreset ? (
              <div className="flex items-center gap-2">
                <input
                  type="text"
                  value={presetName}
                  onChange={(e) => setPresetName(e.target.value)}
                  placeholder="Название пресета"
                  className="bg-[#09090B] border border-white/[0.12] rounded-lg px-3 py-1.5 text-[13px] text-[#F3F4F6] w-48"
                  autoFocus
                />
                <button
                  type="button"
                  onClick={() => void handleSavePreset()}
                  className="px-3 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.16] text-[13px] text-[#F3F4F6] inline-flex items-center gap-1"
                >
                  <Check className="w-3.5 h-3.5 text-[#F4F4F5]" />
                  Сохранить
                </button>
                <button
                  type="button"
                  onClick={() => setSavingPreset(false)}
                  className="px-2 py-1.5 text-[13px] text-[#9CA3AF] hover:text-[#F3F4F6]"
                >
                  Отмена
                </button>
              </div>
            ) : (
              <button
                type="button"
                onClick={() => setSavingPreset(true)}
                className="px-3.5 py-2 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[13px] font-medium text-[#F3F4F6] inline-flex items-center gap-1.5 transition-colors"
              >
                <BookmarkPlus className="w-3.5 h-3.5 text-[#F4F4F5]" />
                Сохранить как пресет
              </button>
            )}

            {presets.length > 0 && (() => {
              const activePreset = presets.find((p) => p.id === localActivePresetId);
              const userPresets = presets.filter((p) => !p.builtin);
              const builtinPresets = presets.filter((p) => p.builtin);
              return (
                <div ref={presetMenuRef} className="relative">
                  <button
                    type="button"
                    onClick={() => setPresetMenuOpen((v) => !v)}
                    className="px-3 py-2 rounded-lg bg-[#09090B] hover:bg-[#18181B] border border-white/[0.12] text-[13px] text-[#E4E4E7] inline-flex items-center gap-1.5 max-w-[200px] transition-colors"
                    title="Выбрать сохранённый или базовый пресет"
                  >
                    <span className="truncate">{activePreset ? activePreset.name : "Выбрать пресет"}</span>
                    {presetMenuOpen ? (
                      <ChevronUp className="w-3.5 h-3.5 shrink-0 text-[#9CA3AF]" />
                    ) : (
                      <ChevronDown className="w-3.5 h-3.5 shrink-0 text-[#9CA3AF]" />
                    )}
                  </button>

                  {presetMenuOpen && (
                    <div className="absolute bottom-full left-0 mb-2 z-50 w-64 max-h-64 overflow-y-auto rounded-xl bg-[#141418] border border-white/[0.14] shadow-2xl p-1.5 space-y-1">
                      {userPresets.length > 0 && (
                        <>
                          <div className="px-2 py-0.5 text-[12.5px] uppercase tracking-wider text-[#A1A1AA]">
                            Мои пресеты
                          </div>
                          {userPresets.map((p) => {
                            const selected = p.id === localActivePresetId;
                            return (
                              <button
                                key={p.id}
                                type="button"
                                onClick={() => handleApplyPreset(p)}
                                className={`w-full px-2.5 py-1.5 rounded-lg text-left text-[13px] flex items-center justify-between gap-2 transition-colors ${
                                  selected
                                    ? "bg-[#222228] text-white font-medium"
                                    : "text-[#D4D4D8] hover:bg-white/[0.06]"
                                }`}
                              >
                                <span className="truncate">{p.name}</span>
                                {selected && <Check className="w-3.5 h-3.5 shrink-0 text-[#FAFAFA]" />}
                              </button>
                            );
                          })}
                        </>
                      )}
                      {builtinPresets.length > 0 && (
                        <>
                          <div className="px-2 py-0.5 text-[12.5px] uppercase tracking-wider text-[#A1A1AA]">
                            Базовые пресеты
                          </div>
                          {builtinPresets.map((p) => {
                            const selected = p.id === localActivePresetId;
                            return (
                              <button
                                key={p.id}
                                type="button"
                                onClick={() => handleApplyPreset(p)}
                                className={`w-full px-2.5 py-1.5 rounded-lg text-left text-[13px] flex items-center justify-between gap-2 transition-colors ${
                                  selected
                                    ? "bg-[#222228] text-white font-medium"
                                    : "text-[#D4D4D8] hover:bg-white/[0.06]"
                                }`}
                              >
                                <span className="truncate">{p.name}</span>
                                {selected && <Check className="w-3.5 h-3.5 shrink-0 text-[#FAFAFA]" />}
                              </button>
                            );
                          })}
                        </>
                      )}
                    </div>
                  )}
                </div>
              );
            })()}

            {presetSavedMsg && (
              <span className="text-[13px] text-[#4CC38A]">{presetSavedMsg}</span>
            )}
            {launchError && <span className="text-[13px] text-[#E5484D]">{launchError}</span>}
          </div>

          <div className="flex items-center gap-2">
            <span className="mr-1 text-[12.5px] text-[#9CA3AF] tabular-nums">
              {stepIndex >= 0 ? `Шаг ${stepIndex + 1} из ${visibleSteps.length}` : ""}
            </span>
            {stepIndex > 0 && (
              <button
                type="button"
                onClick={() => setStep(visibleSteps[stepIndex - 1].id)}
                className="px-3.5 py-2 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[13px] font-medium text-[#E4E4E7] inline-flex items-center gap-1.5 transition-colors"
              >
                <ChevronRight className="w-4 h-4 rotate-180" />
                Назад
              </button>
            )}
            {stepIndex >= 0 && !isLastStep && (
              <button
                type="button"
                onClick={() => setStep(visibleSteps[stepIndex + 1].id)}
                className="px-5 py-2.5 rounded-xl bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-[13px] font-semibold inline-flex items-center gap-1.5 transition-colors"
              >
                Далее
                <ChevronRight className="w-4 h-4" />
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
};
