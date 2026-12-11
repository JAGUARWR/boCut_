import React, { useEffect, useRef, useState } from "react";
import {
  BookmarkPlus,
  Check,
  ChevronDown,
  ChevronUp,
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
} from "lucide-react";
import { api } from "../api";
import type { AssetsInfo, Preset, RetentionVideoItem, StudioConfig } from "../types";
import {
  EMPTY_RETENTION,
  isRetentionMode,
  normalizeStudioConfig,
  retentionPatchFromPreset,
  safeNum,
} from "../utils/configNorm";
import { BannerControls } from "./BannerControls";
import { ClipLivePreview } from "./ClipLivePreview";
import { HookControls } from "./HookControls";
import { RetentionVideoControls } from "./RetentionVideoControls";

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
  onOpenWebcamPicker: () => void;
  onUploadBanner: (file: File) => Promise<string | void>;
  onSavePreset: (name: string, config: StudioConfig) => Promise<Preset | void>;
  onLaunch: (config: StudioConfig) => Promise<void>;
}

type WizardStep = "frame" | "subs" | "overlay" | "slicing";

const STEPS: Array<{ id: WizardStep; label: string; icon: React.ReactNode }> = [
  { id: "frame", label: "Формат и кадр", icon: <Film className="w-4 h-4" /> },
  { id: "subs", label: "Субтитры", icon: <Type className="w-4 h-4" /> },
  { id: "overlay", label: "Залипалка и баннер", icon: <Layers className="w-4 h-4" /> },
  { id: "slicing", label: "Нарезка", icon: <Scissors className="w-4 h-4" /> },
];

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
}) => {
  const isRerender = mode === "rerender";
  const visibleSteps = isRerender ? STEPS.filter((s) => s.id !== "slicing") : STEPS;
  const [step, setStep] = useState<WizardStep>("frame");
  const [draft, setDraft] = useState<StudioConfig>(() => normalizeStudioConfig(initialConfig));
  const [launching, setLaunching] = useState(false);
  const [launchError, setLaunchError] = useState("");
  const [cacheInfo, setCacheInfo] = useState<{ cached: boolean; height: number } | null>(null);

  const [savingPreset, setSavingPreset] = useState(false);
  const [presetName, setPresetName] = useState("");
  const [presetSavedMsg, setPresetSavedMsg] = useState("");
  const [sampleHookText, setSampleHookText] = useState("Почему этот момент все пересматривают?");
  const [localRetentions, setLocalRetentions] = useState<RetentionVideoItem[] | null>(null);
  const [previewRetention, setPreviewRetention] = useState<string>("");
  const [presetMenuOpen, setPresetMenuOpen] = useState(false);
  const [localActivePresetId, setLocalActivePresetId] = useState<string>("");
  const presetMenuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open) return;
    const norm = normalizeStudioConfig(initialConfig);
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
    if (!open || !initialConfig?.webcam_locked) return;
    setDraft((prev) => ({
      ...prev,
      webcam_region: Array.isArray(initialConfig.webcam_region) && initialConfig.webcam_region.length === 4
        ? initialConfig.webcam_region
        : prev.webcam_region,
      webcam_locked: true,
    }));
  }, [open, initialConfig?.webcam_locked, initialConfig?.webcam_region]);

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

  if (!open) return null;

  const patch = (p: Partial<StudioConfig>) => {
    setDraft((prev) => {
      const next = { ...prev, ...p };
      if (p.source_mode === "movies") {
        if (next.crop_mode === "split") next.crop_mode = "blur";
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

  const handleApplyPreset = (preset: Preset) => {
    // Пресет без залипалки обязан её погасить, а не унаследовать прошлый выбор.
    const next = normalizeStudioConfig({
      ...draft,
      ...preset.config,
      ...retentionPatchFromPreset(preset.config),
      // Пресет без uniquify_mode не должен сбрасывать текущий выбор.
      uniquify_mode: preset.config.uniquify_mode ?? draft.uniquify_mode,
    });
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
    setLaunching(true);
    try {
      const payload: StudioConfig = { ...draft };
      if (payload.source_mode === "movies" && (payload.movie_split_mode || "parts") === "parts") {
        const partLen = Math.max(20, Math.min(300, Number(payload.movie_part_len) || 75));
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

  const retentionList = Array.isArray(assets?.retention_presets) ? assets.retention_presets : [];
  const retentionVer = assets?.retention_preview_version || "1";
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
    : ["Montserrat ExtraBold", "Montserrat Bold", "Inter Bold", "Roboto Bold"];
  const accents = Array.isArray(assets?.accents) && assets.accents.length > 0
    ? assets.accents
    : [
    { name: "Жёлтый", hex: "#FACC15" },
    { name: "Белый", hex: "#FFFFFF" },
    { name: "Голубой", hex: "#38BDF8" },
    { name: "Зелёный", hex: "#4ADE80" },
    { name: "Оранжевый", hex: "#FB923C" },
  ];

  return (
    <div className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4">
      <div className="w-full max-w-5xl rounded-2xl bg-[#111113] border border-white/[0.08] flex flex-col overflow-hidden max-h-[92vh]">
        {/* Header */}
        <div className="px-6 py-4 border-b border-white/[0.08] flex items-center justify-between gap-4">
          <div className="min-w-0">
            <h2 className="text-base font-medium text-[#F3F4F6] flex items-center gap-2">
              <Sliders className="w-4 h-4 text-[#F4F4F5]" />
              {isRerender
                ? `Настройка перерендера клипов (${targetClipCount})`
                : "Настройка проекта перед запуском"}
            </h2>
            <div className="text-xs text-[#9CA3AF] truncate mt-0.5">{source}</div>
          </div>

          <div className="flex items-center gap-3 shrink-0">
            {cacheInfo?.cached && (
              <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-[#4CC38A]/12 border border-[#4CC38A]/30 text-xs text-[#4CC38A]">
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
          {/* Left: 4 Steps */}
          <div className="flex flex-col min-h-0 border-r border-white/[0.08]">
            {/* Step Tabs */}
            <div className="px-6 pt-4 pb-3 border-b border-white/[0.08] flex flex-wrap gap-2">
              {visibleSteps.map((s, idx) => {
                const active = step === s.id;
                return (
                  <button
                    key={s.id}
                    type="button"
                    onClick={() => setStep(s.id)}
                    className={`px-3 py-2 rounded-lg text-xs font-medium inline-flex items-center gap-2 border transition-colors ${
                      active
                        ? "bg-[#18181B] border-white/[0.16] text-[#F3F4F6]"
                        : "bg-transparent border-white/[0.06] text-[#9CA3AF] hover:text-[#F3F4F6] hover:bg-white/[0.04]"
                    }`}
                  >
                    <span className={active ? "text-[#F4F4F5]" : "text-[#6B7280]"}>
                      {idx + 1}.
                    </span>
                    {s.icon}
                    <span>{s.label}</span>
                  </button>
                );
              })}
            </div>

            {/* Step Content */}
            <div className="flex-1 overflow-y-auto p-6 space-y-5">
              {step === "frame" && (
                <>
                  <div>
                    <label className="block text-xs text-[#9CA3AF] mb-2">Тип контента</label>
                    <div className="grid grid-cols-3 gap-2">
                      {(
                        [
                          ["video", "Обычное видео"],
                          ["stream_vod", "Стрим / VOD"],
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
                          className={`px-3 py-2.5 rounded-xl border text-xs font-medium transition-colors ${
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
                    <label className="block text-xs text-[#9CA3AF] mb-2">Режим кадра 9:16</label>
                    <div className="grid grid-cols-2 gap-2">
                      {(
                        [
                          ["auto", "Умный кроп (трекинг лица)", "Камера следует за спикером"],
                          ["blur", "16:9 на размытом фоне", "Сохраняет весь широкий кадр"],
                          ["center", "Центральный кроп", "Быстрая обрезка по центру"],
                          ["full_retention", "Фулл + Залипалка", "Сверху ролик целиком, снизу залипалка"],
                          ...(draft.source_mode !== "movies"
                            ? ([["split", "Вебка + экран", "Отдельная зона веб-камеры"]] as const)
                            : []),
                        ] as const
                      ).map(([val, title, desc]) => (
                        <button
                          key={val}
                          type="button"
                          onClick={() => {
                            patch({
                              crop_mode: val,
                              ...(isRetentionMode(val) ? {} : EMPTY_RETENTION),
                            });
                            if (!isRetentionMode(val)) setPreviewRetention("");
                          }}
                          className={`p-3 rounded-xl border text-left transition-colors ${
                            draft.crop_mode === val
                              ? "bg-[#18181B] border-white/[0.16] text-[#F3F4F6]"
                              : "bg-[#09090B] border-white/[0.08] text-[#9CA3AF] hover:text-[#F3F4F6]"
                          }`}
                        >
                          <div className="text-xs font-medium text-[#F3F4F6]">{title}</div>
                          <div className="text-[11px] text-[#6B7280] mt-0.5">{desc}</div>
                        </button>
                      ))}
                    </div>
                  </div>

                  {isRetentionMode(draft.crop_mode) && (
                    <RetentionVideoControls
                      retentionVideo={draft.retention_video || "random"}
                      retentionVideos={draft.retention_videos}
                      retentionHeightPct={draft.retention_height_pct ?? 50}
                      retentions={retentionsList}
                      presets={assets?.retention_presets || []}
                      previewKey={activePreviewRetention}
                      onPreviewChange={setPreviewRetention}
                      cropMode={draft.crop_mode}
                      retentionEnabled={draft.retention_enabled !== false}
                      onChange={patch}
                      onRetentionsUpdated={setLocalRetentions}
                    />
                  )}

                  {draft.crop_mode === "split" && draft.source_mode !== "movies" && (
                    <div className="p-4 rounded-xl bg-[#09090B] border border-white/[0.08] space-y-3">
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-xs font-medium text-[#F3F4F6]">Зона веб-камеры</span>
                        <button
                          type="button"
                          onClick={onOpenWebcamPicker}
                          className="px-2.5 py-1 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-xs text-[#F3F4F6]"
                        >
                          Выбрать на кадре / по скриншоту (Ctrl+V)
                        </button>
                      </div>
                      <div>
                        <div className="text-[11px] text-[#9CA3AF] mb-1.5">Быстрый выбор угла (работает до скачивания видео)</div>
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
                                    crop_mode: "split",
                                    webcam_locked: preset.locked,
                                    webcam_region: preset.region,
                                  })
                                }
                                className={`px-2 py-1.5 rounded-lg border text-[11px] font-medium transition-colors ${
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
                        <label className="inline-flex items-center gap-2 text-xs text-[#D1D5DB] cursor-pointer">
                          <input
                            type="checkbox"
                            checked={draft.cam_top}
                            onChange={(e) => patch({ cam_top: e.target.checked })}
                            className="rounded accent-[#E4E4E7]"
                          />
                          Вебка сверху
                        </label>
                        <div className="flex-1 flex items-center gap-2">
                          <span className="text-xs text-[#9CA3AF] shrink-0">Доля вебки:</span>
                          <input
                            type="range"
                            min={20}
                            max={55}
                            value={draft.cam_pct}
                            onChange={(e) => patch({ cam_pct: Number(e.target.value) })}
                            className="flex-1"
                          />
                          <span className="text-xs text-[#F3F4F6] tabular-nums w-9 text-right">
                            {draft.cam_pct}%
                          </span>
                        </div>
                      </div>
                    </div>
                  )}

                  {draft.source_mode === "movies" && (
                    <div className="space-y-3">
                      <label className="inline-flex items-center gap-2 text-xs text-[#D1D5DB] cursor-pointer">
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
                          <span className="text-xs font-medium text-[#F4F4F5]">Плашка номера части</span>
                          <label className="inline-flex items-center gap-2 text-xs text-[#D1D5DB] cursor-pointer">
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
                                <label className="block text-[11px] text-[#9CA3AF] mb-1">Текст</label>
                                <input
                                  type="text"
                                  value={draft.part_badge_prefix ?? "Часть"}
                                  onChange={(e) => patch({ part_badge_prefix: e.target.value })}
                                  placeholder="Часть"
                                  className="w-full bg-[#111113] border border-white/[0.08] rounded-lg px-2.5 py-1.5 text-xs text-[#F4F4F5]"
                                />
                              </div>
                              <div>
                                <label className="block text-[11px] text-[#9CA3AF] mb-1">Начать с №</label>
                                <input
                                  type="number"
                                  min={1}
                                  value={draft.part_start_number ?? draft.movie_start_part ?? 1}
                                  onChange={(e) => {
                                    const num = Math.max(1, Number(e.target.value) || 1);
                                    patch({ part_start_number: num, movie_start_part: num });
                                  }}
                                  className="w-full bg-[#111113] border border-white/[0.08] rounded-lg px-2.5 py-1.5 text-xs text-[#F4F4F5] tabular-nums"
                                />
                              </div>
                            </div>

                            <div>
                              <div className="flex justify-between text-[11px] mb-1 tabular-nums">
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
                              <label className="block text-[11px] text-[#9CA3AF] mb-1">Выравнивание по горизонтали</label>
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
                                    className={`px-2 py-1.5 rounded-lg border text-xs transition-colors ${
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

                  <HookControls
                    mode="wizard"
                    value={draft}
                    fonts={fonts}
                    sampleText={sampleHookText}
                    onSampleTextChange={setSampleHookText}
                    onChange={patch}
                  />
                </>
              )}

              {step === "subs" && (
                <>
                  <div>
                    <label className="block text-xs text-[#9CA3AF] mb-2">Режим субтитров</label>
                    <div className="grid grid-cols-3 gap-2">
                      {(["Караоке", "Фразы", "Выкл"] as const).map((st) => (
                        <button
                          key={st}
                          type="button"
                          onClick={() => patch({ sub_style: st })}
                          className={`px-3 py-2.5 rounded-xl border text-xs font-medium transition-colors ${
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
                        <label className="block text-xs text-[#9CA3AF] mb-1.5">Шрифт</label>
                        <select
                          value={draft.sub_font}
                          onChange={(e) => patch({ sub_font: e.target.value })}
                          className="w-full bg-[#09090B] border border-white/[0.08] rounded-lg px-3 py-2 text-xs text-[#F3F4F6]"
                        >
                          {fonts.map((f) => (
                            <option key={f} value={f}>
                              {f}
                            </option>
                          ))}
                        </select>
                      </div>

                      <div>
                        <label className="block text-xs text-[#9CA3AF] mb-1.5">Модель Whisper</label>
                        <select
                          value={draft.sub_model}
                          onChange={(e) => patch({ sub_model: e.target.value })}
                          className="w-full bg-[#09090B] border border-white/[0.08] rounded-lg px-3 py-2 text-xs text-[#F3F4F6]"
                        >
                          <option value="auto">auto (рекомендуется)</option>
                          <option value="small">small (быстрее)</option>
                          <option value="medium">medium</option>
                          <option value="large-v3-turbo">large-v3-turbo (точнее)</option>
                        </select>
                      </div>

                      <div>
                        <div className="flex justify-between text-xs mb-1">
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
                        <div className="flex justify-between text-xs mb-1">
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
                              className={`px-2 py-1 rounded-lg border text-[11px] transition-colors ${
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
                        <p className="text-[10px] text-[#6B7280] mt-1">
                          Можно перетащить блок субтитров прямо на превью 9:16
                        </p>
                      </div>

                      <div>
                        <div className="flex justify-between text-xs mb-1">
                          <span className="text-[#9CA3AF]">Высота по вертикали (safe zone)</span>
                          <span className="text-[#F3F4F6] tabular-nums">{draft.sub_margin_v} px</span>
                        </div>
                        <input
                          type="range"
                          min={120}
                          max={850}
                          step={10}
                          value={draft.sub_margin_v}
                          onChange={(e) => patch({ sub_margin_v: Number(e.target.value) })}
                          className="w-full"
                        />
                      </div>

                      <div className="col-span-2">
                        <label className="block text-xs text-[#9CA3AF] mb-2">Подсветка активного слова</label>
                        <div className="flex flex-wrap items-center gap-2">
                          {accents.map((a) => (
                            <button
                              key={a.name}
                              type="button"
                              onClick={() => patch({ sub_accent: a.name })}
                              className={`px-3 py-1.5 rounded-lg border text-xs inline-flex items-center gap-2 transition-colors ${
                                draft.sub_accent === a.name
                                  ? "bg-[#18181B] border-white/[0.16] text-[#F3F4F6]"
                                  : "bg-[#09090B] border-white/[0.08] text-[#9CA3AF]"
                              }`}
                            >
                              <span
                                className="w-3 h-3 rounded-full border border-white/20"
                                style={{ backgroundColor: a.hex }}
                              />
                              {a.name}
                            </button>
                          ))}
                          <label className="ml-auto inline-flex items-center gap-2 text-xs text-[#D1D5DB] cursor-pointer">
                            <input
                              type="checkbox"
                              checked={draft.sub_caps}
                              onChange={(e) => patch({ sub_caps: e.target.checked })}
                              className="rounded accent-[#E4E4E7]"
                            />
                            Заглавные (CAPS)
                          </label>
                        </div>
                      </div>
                    </div>
                  )}

                  <HookControls
                    mode="wizard"
                    value={draft}
                    fonts={fonts}
                    sampleText={sampleHookText}
                    onSampleTextChange={setSampleHookText}
                    onChange={patch}
                  />
                </>
              )}

              {step === "overlay" && (
                <>
                  <div>
                    <div className="flex items-center justify-between mb-2">
                      <label className="text-xs text-[#9CA3AF]">Залипалка снизу (Retention)</label>
                      {draft.retention_preset && (
                        <button
                          type="button"
                          onClick={() => {
                            patch({ ...EMPTY_RETENTION });
                            setPreviewRetention("");
                          }}
                          className="text-xs text-[#9CA3AF] hover:text-[#F3F4F6]"
                        >
                          Выключить
                        </button>
                      )}
                    </div>
                    <div className="grid grid-cols-3 sm:grid-cols-4 gap-2">
                      <button
                        type="button"
                        onClick={() => {
                          patch({ ...EMPTY_RETENTION });
                          setPreviewRetention("");
                        }}
                        className={`p-2 rounded-xl border text-center text-xs transition-colors ${
                          !draft.retention_preset
                            ? "bg-[#18181B] border-white/[0.16] text-[#F3F4F6]"
                            : "bg-[#09090B] border-white/[0.08] text-[#9CA3AF]"
                        }`}
                      >
                        <div className="h-12 rounded-lg bg-white/[0.04] flex items-center justify-center text-[11px] mb-1.5">
                          Без залипалки
                        </div>
                        Выкл
                      </button>
                      {retentionList.map((rp) => (
                        <button
                          key={rp.id}
                          type="button"
                          onClick={() => {
                            patch({
                              retention_preset: rp.id,
                              retention_videos: [],
                              retention_video: "",
                              retention_enabled: true,
                            });
                            setPreviewRetention(rp.id);
                          }}
                          className={`p-2 rounded-xl border text-left transition-colors ${
                            draft.retention_preset === rp.id
                              ? "bg-[#18181B] border-white/[0.16] text-[#F3F4F6]"
                              : "bg-[#09090B] border-white/[0.08] text-[#9CA3AF]"
                          }`}
                        >
                          <div className="h-12 rounded-lg overflow-hidden bg-[#0A0C10] mb-1.5 flex items-center justify-center">
                            <img
                              src={`/api/retention/preview/${encodeURIComponent(rp.id)}?v=${retentionVer}`}
                              alt={rp.name}
                              className="w-full h-full object-contain"
                            />
                          </div>
                          <div className="text-[11px] font-medium truncate text-[#F3F4F6]">{rp.name}</div>
                        </button>
                      ))}
                    </div>
                    {(Boolean(draft.retention_preset) ||
                      (Array.isArray(draft.retention_videos) && draft.retention_videos.length > 0) ||
                      draft.crop_mode === "full_retention") && (() => {
                      const pct = Math.max(35, Math.min(65, Math.round(safeNum(draft.retention_height_pct, 50))));
                      return (
                        <div className="mt-3 p-3 rounded-xl bg-[#09090B] border border-white/[0.08] space-y-1">
                          <div className="flex items-center justify-between text-[11px] text-[#9CA3AF]">
                            <span>Высота залипалки</span>
                            <span className="tabular-nums text-[#F3F4F6]">{pct}%</span>
                          </div>
                          <input
                            type="range"
                            min={35}
                            max={65}
                            step={1}
                            value={pct}
                            onChange={(e) => patch({ retention_height_pct: Number(e.target.value) })}
                            className="w-full accent-[#F3F4F6]"
                          />
                        </div>
                      );
                    })()}
                  </div>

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
                            className={`flex-1 px-3 py-2 rounded-xl border text-xs font-medium ${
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
                        <label className="block text-xs text-[#9CA3AF] mb-1">Длина части (сек)</label>
                        <input
                          type="number"
                          min={20}
                          max={300}
                          value={draft.movie_part_len ?? 75}
                          onChange={(e) => {
                            const raw = Number(e.target.value);
                            if (Number.isFinite(raw) && raw > 0) {
                              patch({ movie_part_len: raw, clip_len: raw });
                            }
                          }}
                          className="w-full bg-[#09090B] border border-white/[0.08] rounded-lg px-3 py-2 text-xs text-[#F3F4F6] tabular-nums"
                        />
                      </div>
                      <div>
                        <label className="block text-xs text-[#9CA3AF] mb-1">Начать с части №</label>
                        <input
                          type="number"
                          min={1}
                          value={draft.movie_start_part ?? 1}
                          onChange={(e) => patch({ movie_start_part: Math.max(1, Number(e.target.value) || 1) })}
                          className="w-full bg-[#09090B] border border-white/[0.08] rounded-lg px-3 py-2 text-xs text-[#F3F4F6] tabular-nums"
                        />
                      </div>
                    </div>
                  ) : (
                    <>
                      <div>
                        <label className="block text-xs text-[#9CA3AF] mb-2">Поиск моментов</label>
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
                              <div className="text-xs font-medium text-[#F3F4F6] inline-flex items-center gap-1.5">
                                {title}
                              </div>
                              <div className="text-[11px] text-[#6B7280] mt-0.5">{desc}</div>
                            </button>
                            );
                          })}
                        </div>
                      </div>

                      {(draft.mode === "local" || draft.mode === "ai") && (
                        <div className="p-3 rounded-xl bg-[#09090B] border border-white/[0.08] space-y-2">
                          <div className="text-xs text-[#9CA3AF]">Движок автопоиска</div>
                          <div className="grid grid-cols-2 gap-2">
                            {(
                              [
                                [
                                  "smart",
                                  "Умный поиск (смысл и хуки)",
                                  "Находит цельные истории, сильное начало и чистые границы (E5, ~120 МБ скачается один раз)",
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
                                  <div className="text-xs font-medium text-[#F3F4F6]">{title}</div>
                                  <div className="text-[11px] text-[#6B7280] mt-0.5 leading-snug">{desc}</div>
                                </button>
                              );
                            })}
                          </div>

                          {(draft.search_engine || "smart") === "smart" && (
                            <div className="pt-2 border-t border-white/[0.06] space-y-2">
                              <div className="text-xs text-[#9CA3AF]">Стратегия отбора</div>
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
                                      className={`px-3 py-1.5 rounded-lg border text-xs font-medium transition-colors ${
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
                              <div className="text-[11px] text-[#71717A] leading-snug">
                                {(draft.smart_fill_mode || "strict") === "strict"
                                  ? "Берёт только цепляющие моменты с хорошим хуком и концовкой. Клипов может получиться меньше лимита, зато без воды."
                                  : "Старается набрать ровно столько клипов, сколько указано в лимите — подключит даже спокойные моменты, если ярких не хватило."}
                              </div>
                            </div>
                          )}
                        </div>
                      )}

                      {draft.mode === "timecodes" ? (
                        <div>
                          <label className="block text-xs text-[#9CA3AF] mb-1.5">
                            Таймкоды (каждый интервал с новой строки)
                          </label>
                          <textarea
                            rows={4}
                            value={draft.timecodes}
                            onChange={(e) => patch({ timecodes: e.target.value })}
                            className="w-full bg-[#09090B] border border-white/[0.08] rounded-lg px-3 py-2 text-xs text-[#F3F4F6] font-mono"
                          />
                        </div>
                      ) : (
                        <div className="grid grid-cols-2 gap-4">
                          <div>
                            <div className="flex items-center justify-between gap-2 text-xs mb-1">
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
                                className="w-14 px-1.5 py-0.5 rounded bg-[#09090B] border border-white/[0.1] text-right text-xs text-[#F3F4F6] tabular-nums"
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
                            <div className="flex justify-between text-xs mb-1">
                              <span className="text-[#9CA3AF]">Целевая длина клипа</span>
                              <span className="text-[#F3F4F6] tabular-nums">{draft.clip_len} сек</span>
                            </div>
                            <input
                              type="range"
                              min={15}
                              max={120}
                              step={5}
                              value={draft.clip_len}
                              onChange={(e) => patch({ clip_len: Number(e.target.value) })}
                              className="w-full"
                            />
                          </div>
                        </div>
                      )}
                    </>
                  )}

                  <div>
                    <label className="block text-xs text-[#9CA3AF] mb-1.5">Уникализация клипов</label>
                    <select
                      value={draft.uniquify_mode || "off"}
                      onChange={(e) =>
                        patch({
                          uniquify_mode: e.target.value as StudioConfig["uniquify_mode"],
                        })
                      }
                      className="w-full px-3 py-2 rounded-lg bg-[#09090B] border border-white/[0.08] text-xs text-[#F3F4F6]"
                    >
                      <option value="off">Выкл</option>
                      <option value="light">Лёгкая (с авто-зумом)</option>
                      <option value="light_no_zoom">Лёгкая (без зума)</option>
                    </select>
                    <p className="mt-1 text-[11px] text-[#6B7280] leading-snug">
                      Меняет метаданные под смартфон, микро-скорость, цвет и звук в один проход — почти не нагружает ПК
                    </p>
                  </div>

                  <div>
                    <label className="block text-xs text-[#9CA3AF] mb-1.5">Качество скачивания исходника</label>
                    <div className="grid grid-cols-3 gap-2">
                      {(["720p", "1080p", "max"] as const).map((q) => (
                        <button
                          key={q}
                          type="button"
                          onClick={() => patch({ max_quality: q })}
                          className={`px-3 py-2 rounded-lg border text-xs font-medium ${
                            (draft.max_quality || "1080p") === q
                              ? "bg-[#18181B] border-white/[0.16] text-[#F3F4F6]"
                              : "bg-[#09090B] border-white/[0.08] text-[#9CA3AF]"
                          }`}
                        >
                          {q === "max" ? "Максимум" : q}
                        </button>
                      ))}
                    </div>
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-1">
                    <div>
                      <div className="text-xs font-medium text-[#9CA3AF] mb-2">Лимит клипов за запуск</div>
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
                              className={`px-2 py-2 rounded-lg border text-xs font-medium ${
                                cur === opt.v
                                  ? "bg-[#18181B] border-white/[0.16] text-[#F3F4F6]"
                                  : "bg-[#09090B] border-white/[0.08] text-[#9CA3AF]"
                              }`}
                            >
                              {opt.label}
                            </button>
                          );
                        })}
                      </div>
                    </div>

                    <div>
                      <div className="text-xs font-medium text-[#9CA3AF] mb-2">Потоки рендера</div>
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
                              className={`px-2 py-2 rounded-lg border text-xs font-medium ${
                                cur === opt.v
                                  ? "bg-[#18181B] border-white/[0.16] text-[#F3F4F6]"
                                  : "bg-[#09090B] border-white/[0.08] text-[#9CA3AF]"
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

          {/* Right: Live 9:16 Preview */}
          <div className="p-6 bg-[#09090B] flex flex-col items-center justify-center">
            <div className="text-xs font-medium text-[#9CA3AF] mb-3">Предпросмотр макета 9:16</div>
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
        <div className="px-6 py-4 border-t border-white/[0.08] bg-[#111113] flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            {savingPreset ? (
              <div className="flex items-center gap-2">
                <input
                  type="text"
                  value={presetName}
                  onChange={(e) => setPresetName(e.target.value)}
                  placeholder="Название пресета"
                  className="bg-[#09090B] border border-white/[0.12] rounded-lg px-3 py-1.5 text-xs text-[#F3F4F6] w-48"
                  autoFocus
                />
                <button
                  type="button"
                  onClick={() => void handleSavePreset()}
                  className="px-3 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.16] text-xs text-[#F3F4F6] inline-flex items-center gap-1"
                >
                  <Check className="w-3.5 h-3.5 text-[#F4F4F5]" />
                  Сохранить
                </button>
                <button
                  type="button"
                  onClick={() => setSavingPreset(false)}
                  className="px-2 py-1.5 text-xs text-[#9CA3AF] hover:text-[#F3F4F6]"
                >
                  Отмена
                </button>
              </div>
            ) : (
              <button
                type="button"
                onClick={() => setSavingPreset(true)}
                className="px-3.5 py-2 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-xs font-medium text-[#F3F4F6] inline-flex items-center gap-1.5 transition-colors"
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
                    className="px-3 py-2 rounded-lg bg-[#09090B] hover:bg-[#18181B] border border-white/[0.12] text-xs text-[#E4E4E7] inline-flex items-center gap-1.5 max-w-[200px] transition-colors"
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
                          <div className="px-2 py-0.5 text-[10px] uppercase tracking-wider text-[#71717A]">
                            Мои пресеты
                          </div>
                          {userPresets.map((p) => {
                            const selected = p.id === localActivePresetId;
                            return (
                              <button
                                key={p.id}
                                type="button"
                                onClick={() => handleApplyPreset(p)}
                                className={`w-full px-2.5 py-1.5 rounded-lg text-left text-xs flex items-center justify-between gap-2 transition-colors ${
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
                          <div className="px-2 py-0.5 text-[10px] uppercase tracking-wider text-[#71717A]">
                            Базовые пресеты
                          </div>
                          {builtinPresets.map((p) => {
                            const selected = p.id === localActivePresetId;
                            return (
                              <button
                                key={p.id}
                                type="button"
                                onClick={() => handleApplyPreset(p)}
                                className={`w-full px-2.5 py-1.5 rounded-lg text-left text-xs flex items-center justify-between gap-2 transition-colors ${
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
              <span className="text-xs text-[#4CC38A]">{presetSavedMsg}</span>
            )}
            {launchError && <span className="text-xs text-[#E5484D]">{launchError}</span>}
          </div>

          <button
            type="button"
            disabled={launching}
            onClick={() => void handleLaunch()}
            className="px-5 py-2.5 rounded-xl bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-xs font-semibold inline-flex items-center gap-2 transition-colors disabled:opacity-60"
          >
            {launching ? (
              <Loader2 className="w-4 h-4 animate-spin" />
            ) : isRerender ? (
              <RefreshCw className="w-4 h-4" />
            ) : (
              <Play className="w-4 h-4 fill-current" />
            )}
            {isRerender
              ? `Перерендерить клипы (${targetClipCount})`
              : "Запустить скачивание и нарезку"}
          </button>
        </div>
      </div>
    </div>
  );
};
