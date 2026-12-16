import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Check,
  CircleDot,
  Disc3,
  Dices,
  Grid3x3,
  Loader2,
  Orbit,
  Sparkles,
  Square,
  Volume2,
  VolumeX,
  Waves,
  X,
} from "lucide-react";
import { api } from "../api";
import type {
  RetentionGeneratorMeta,
  RetentionGeneratorScene,
  RetentionGeneratorStatus,
  RetentionVideoItem,
} from "../types";

interface Props {
  open: boolean;
  onClose: () => void;
  onGenerated?: (
    item: RetentionVideoItem,
    all: RetentionVideoItem[],
    status: RetentionGeneratorStatus,
  ) => void;
  onUse?: (item: RetentionVideoItem, all: RetentionVideoItem[]) => void;
}

const SCENE_ICONS: Record<string, React.ReactNode> = {
  ring_escape: <Orbit className="w-4 h-4" />,
  growing_bounce: <Disc3 className="w-4 h-4" />,
  territory_clash: <Grid3x3 className="w-4 h-4" />,
  pendulum_wave: <Waves className="w-4 h-4" />,
  marble_cascade: <CircleDot className="w-4 h-4" />,
};

const DURATIONS = [15, 30, 45, 60];
const FALLBACK_SCENES: RetentionGeneratorScene[] = [
  { id: "ring_escape", name: "Побег из колец", description: "Шар пробивает вращающиеся неоновые кольца" },
  { id: "growing_bounce", name: "Растущий отскок", description: "Шар растёт и играет ноты на каждом отскоке" },
  { id: "territory_clash", name: "Схватка за территорию", description: "Шары захватывают клетки на тёмной сетке" },
  { id: "pendulum_wave", name: "Волна маятников", description: "15 маятников рисуют плавные неоновые дуги" },
  { id: "marble_cascade", name: "Каскад шаров", description: "Шары падают через сетку неоновых пинов" },
];

function randomSeed(): number {
  return Math.floor(1000 + Math.random() * 899000);
}

function itemFromStatus(status: RetentionGeneratorStatus): RetentionVideoItem {
  const known = (status.retentions || []).find((r) => r.name === status.name);
  if (known) return known;
  return {
    name: status.name,
    ext: "mp4",
    size: 0,
    path: status.path,
    url: status.url || `/api/retentions/${encodeURIComponent(status.name)}`,
  };
}

export const RetentionGeneratorModal: React.FC<Props> = ({ open, onClose, onGenerated, onUse }) => {
  const [meta, setMeta] = useState<RetentionGeneratorMeta | null>(null);
  const [metaLoading, setMetaLoading] = useState(false);
  const [metaError, setMetaError] = useState("");

  const [scene, setScene] = useState("ring_escape");
  const [palette, setPalette] = useState("cyberpunk");
  const [duration, setDuration] = useState(30);
  const [fps, setFps] = useState(30);
  const [speed, setSpeed] = useState("normal");
  const [aspect, setAspect] = useState("half");
  const [soundEnabled, setSoundEnabled] = useState(true);
  const [soundVolume, setSoundVolume] = useState(0.35);
  const [seedText, setSeedText] = useState(() => String(randomSeed()));
  const [name, setName] = useState("");

  const [jobId, setJobId] = useState<string | null>(null);
  const [jobState, setJobState] = useState<"idle" | "running" | "done" | "error" | "cancelled">("idle");
  const [progress, setProgress] = useState(0);
  const [cancelling, setCancelling] = useState(false);
  const [jobError, setJobError] = useState("");
  const [result, setResult] = useState<RetentionGeneratorStatus | null>(null);
  const [resultAll, setResultAll] = useState<RetentionVideoItem[]>([]);
  const [previewError, setPreviewError] = useState(false);
  const [previewLoading, setPreviewLoading] = useState(true);
  const onGeneratedRef = useRef(onGenerated);
  onGeneratedRef.current = onGenerated;

  const previewSeed = useMemo(() => {
    const parsed = Number.parseInt(seedText.trim(), 10);
    return Number.isFinite(parsed) ? parsed : 42;
  }, [seedText]);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setMetaLoading(true);
    setMetaError("");
    api
      .getRetentionGeneratorMeta()
      .then((res) => {
        if (cancelled) return;
        setMeta(res);
        const defDuration = res.params?.duration_sec?.default;
        if (typeof defDuration === "number" && DURATIONS.includes(defDuration)) setDuration(defDuration);
        const defFps = res.params?.fps?.default;
        if (typeof defFps === "number") setFps(defFps);
        const defSpeed = res.params?.speed?.default;
        if (typeof defSpeed === "string") setSpeed(defSpeed);
        const defAspect = res.params?.aspect?.default;
        if (typeof defAspect === "string") setAspect(defAspect);
        const defSound = res.params?.sound_enabled?.default;
        if (typeof defSound === "boolean") setSoundEnabled(defSound);
        const defVol = res.params?.sound_volume?.default;
        if (typeof defVol === "number") setSoundVolume(defVol);
      })
      .catch((e) => {
        if (!cancelled) setMetaError(e instanceof Error ? e.message : String(e));
      })
      .finally(() => {
        if (!cancelled) setMetaLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    setJobId(null);
    setJobState("idle");
    setProgress(0);
    setCancelling(false);
    setJobError("");
    setResult(null);
    setResultAll([]);
    setPreviewError(false);
    setPreviewLoading(true);
    setName("");
  }, [open]);

  const handleClose = useCallback(() => {
    if (jobId && jobState === "running") {
      void api.cancelRetentionGenerator(jobId).catch(() => undefined);
    }
    onClose();
  }, [jobId, jobState, onClose]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        handleClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, handleClose]);

  const previewUrl = useMemo(
    () => api.retentionGeneratorPreviewUrl({ scene, palette, seed: previewSeed, aspect }),
    [scene, palette, previewSeed, aspect],
  );

  useEffect(() => {
    setPreviewLoading(true);
    setPreviewError(false);
  }, [previewUrl]);

  useEffect(() => {
    if (!jobId) return;
    let stopped = false;
    let finished = false;
    let timer: number | null = null;

    const stop = () => {
      if (timer !== null) {
        window.clearInterval(timer);
        timer = null;
      }
    };

    const poll = async () => {
      if (stopped || finished) return;
      try {
        const status = await api.getRetentionGeneratorStatus(jobId);
        if (stopped || finished) return;
        setProgress(Math.max(0, Math.min(100, Math.round(Number(status.progress) || 0))));
        if (status.status === "running") return;
        finished = true;
        stop();
        setJobId(null);
        if (status.status === "done") {
          const item = itemFromStatus(status);
          const all = Array.isArray(status.retentions) ? status.retentions : [item];
          setResult(status);
          setResultAll(all);
          setJobState("done");
          setProgress(100);
          setJobError("");
          onGeneratedRef.current?.(item, all, status);
        } else if (status.status === "cancelled") {
          setJobState("cancelled");
          setJobError(status.error || "Генерация отменена");
        } else {
          setJobState("error");
          setJobError(status.error || "Не удалось сгенерировать залипалку");
        }
      } catch (e) {
        if (stopped || finished) return;
        finished = true;
        stop();
        setJobId(null);
        setJobState("error");
        setJobError(e instanceof Error ? e.message : String(e));
      }
    };

    timer = window.setInterval(() => void poll(), 500);
    void poll();
    return () => {
      stopped = true;
      stop();
    };
  }, [jobId]);

  const handleStart = async () => {
    if (jobState === "running" || metaLoading) return;
    setJobError("");
    setResult(null);
    setResultAll([]);
    setProgress(0);
    setCancelling(false);
    setJobState("running");
    try {
      const res = await api.startRetentionGenerator({
        scene,
        palette,
        duration_sec: duration,
        fps,
        speed,
        aspect,
        sound_enabled: soundEnabled,
        sound_volume: soundVolume,
        seed: previewSeed,
        name: name.trim() || null,
      });
      if (typeof res.seed === "number" && Number.isFinite(res.seed)) {
        setSeedText(String(res.seed));
      }
      setJobId(res.job_id);
    } catch (e) {
      setJobState("error");
      setJobError(e instanceof Error ? e.message : String(e));
    }
  };

  const handleCancel = async () => {
    if (!jobId || cancelling) return;
    setCancelling(true);
    try {
      const status = await api.cancelRetentionGenerator(jobId);
      setProgress(Math.max(0, Math.min(100, Math.round(Number(status.progress) || 0))));
      setJobId(null);
      setJobState("cancelled");
      setJobError(status.error || "Генерация отменена");
    } catch (e) {
      setJobError(e instanceof Error ? e.message : String(e));
    } finally {
      setCancelling(false);
    }
  };

  const scenes = meta?.scenes?.length ? meta.scenes : FALLBACK_SCENES;
  const palettes = meta?.palettes || [];
  const speedOptions = meta?.params?.speed?.options || [
    { id: "slow", label: "Медленно" },
    { id: "normal", label: "Обычно" },
    { id: "fast", label: "Быстро" },
  ];
  const aspectOptions = meta?.params?.aspect?.options || [
    { id: "half", label: "Под нижнюю половину", width: 1080, height: 960 },
    { id: "full", label: "На весь экран 9:16", width: 1080, height: 1920 },
  ];
  const activeScene = scenes.find((s) => s.id === scene);
  const activePalette = palettes.find((p) => p.id === palette);
  const isRunning = jobState === "running";
  const generatedItem = result ? itemFromStatus(result) : null;
  const resultUrl = result
    ? `${generatedItem?.url || result.url || `/api/retentions/${encodeURIComponent(result.name)}`}?v=${result.finished_at || 1}`
    : "";
  const stageAspect = aspect === "full" ? "9 / 16" : "27 / 24";

  if (!open) return null;

  return (
    <div className="fixed inset-0 z-50 bg-black/80 flex items-center justify-center p-4">
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Генератор залипалок"
        className="w-full max-w-6xl max-h-[calc(var(--ui-vh)-24px)] rounded-2xl border border-[#2A3045] bg-[#111113] shadow-2xl flex flex-col overflow-hidden"
      >
        {/* Header */}
        <div className="modal-compact-head px-4 py-3 border-b border-white/[0.07] flex items-center justify-between gap-3">
          <div className="flex items-center gap-2.5 min-w-0">
            <Sparkles className="w-4 h-4 text-[#F4F4F5] shrink-0" />
            <div className="min-w-0">
              <div className="text-sm font-semibold text-white truncate">Генератор залипалок</div>
              <div className="text-[12px] text-slate-500 truncate">
                Неоновая сцена, палитра и звук — готовый ролик сразу в библиотеке
              </div>
            </div>
          </div>
          <button
            type="button"
            onClick={handleClose}
            className="p-1 rounded-lg text-slate-400 hover:text-white hover:bg-[#1E2333] transition shrink-0"
            aria-label="Закрыть генератор залипалок"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 min-h-0 overflow-y-auto lg:overflow-hidden p-4">
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 lg:h-full min-h-0">
            {/* Left: preview */}
            <div className="lg:col-span-5 flex flex-col items-center gap-3 bg-[#09090B] border border-white/[0.07] rounded-xl p-3 min-h-0 lg:overflow-y-auto">
              <div className="w-full flex items-center justify-between gap-2 text-[13px]">
                <span className="font-medium text-[#E4E4E7]">
                  {result && jobState === "done" ? "Готовый ролик" : "Превью сцены"}
                </span>
                <span className="text-[12px] text-slate-500">
                  {aspect === "full" ? "9:16 · 1080×1920" : "нижняя зона · 1080×960"}
                </span>
              </div>

              <div className="w-full max-w-[320px] flex items-center justify-center">
                <div
                  className={`relative w-full rounded-xl overflow-hidden border border-white/[0.1] bg-[#04060C] ${
                    aspect === "full" ? "max-w-[230px]" : ""
                  }`}
                  style={{ aspectRatio: stageAspect }}
                >
                  {result && jobState === "done" ? (
                    <video
                      key={resultUrl}
                      src={resultUrl}
                      controls
                      loop
                      playsInline
                      className="w-full h-full object-contain bg-black"
                    />
                  ) : (
                    <>
                      <img
                        key={previewUrl}
                        src={previewUrl}
                        alt={`Превью сцены ${activeScene?.name || scene} в палитре ${activePalette?.name || palette}`}
                        onLoad={() => {
                          setPreviewLoading(false);
                          setPreviewError(false);
                        }}
                        onError={() => {
                          setPreviewLoading(false);
                          setPreviewError(true);
                        }}
                        className="w-full h-full object-cover"
                      />
                      {previewLoading && !previewError && (
                        <div className="absolute inset-0 flex items-center justify-center bg-black/40">
                          <Loader2 className="w-5 h-5 animate-spin text-[#F4F4F5]" />
                        </div>
                      )}
                      {previewError && (
                        <div className="absolute inset-0 flex items-center justify-center p-4 text-center text-[12.5px] text-[#E57373] bg-black/60">
                          Не удалось загрузить превью сцены
                        </div>
                      )}
                      {isRunning && (
                        <div className="absolute inset-x-0 bottom-0 bg-black/65 px-3 py-2 text-[12.5px] text-[#E4E4E7] text-center tabular-nums">
                          Генерация… {progress}%
                        </div>
                      )}
                    </>
                  )}
                </div>
              </div>

              <div className="w-full space-y-1.5 text-center">
                <div className="text-[13px] font-medium text-[#F4F4F5]">
                  {activeScene?.name || scene}
                  {activePalette ? ` · ${activePalette.name}` : ""}
                </div>
                <div className="text-[12.5px] text-slate-500 leading-relaxed">
                  {activeScene?.description || "Выберите сцену и палитру справа"}
                </div>
              </div>

              {result && jobState === "done" && generatedItem && (
                <div className="w-full rounded-xl border border-white/[0.08] bg-[#111113] p-3 space-y-2.5">
                  <div className="flex items-center gap-2 text-[12.5px] text-[#D4D4D8]">
                    <Check className="w-3.5 h-3.5 shrink-0 text-[#6EE7B7]" />
                    <span className="truncate" title={result.name}>
                      Сохранено: {result.name}
                    </span>
                  </div>
                  {onUse && (
                    <button
                      type="button"
                      onClick={() => {
                        onUse(generatedItem, resultAll.length ? resultAll : [generatedItem]);
                        onClose();
                      }}
                      className="w-full px-3.5 py-2 rounded-xl bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-[13px] font-semibold inline-flex items-center justify-center gap-1.5 transition-colors"
                    >
                      <Check className="w-3.5 h-3.5" />
                      Использовать в проекте
                    </button>
                  )}
                </div>
              )}
            </div>

            {/* Right: controls */}
            <div className="lg:col-span-7 flex flex-col min-h-0 gap-3 bg-[#09090B] border border-white/[0.07] rounded-xl p-3.5 lg:overflow-y-auto lg:pr-1">
              {metaError && (
                <div className="text-[12.5px] text-[#E57373] bg-[#18181B] border border-[#E57373]/30 rounded-lg px-3 py-2">
                  {metaError}
                </div>
              )}

              <div className="space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[13px] font-medium text-[#E4E4E7]">Сцена</span>
                  {metaLoading && <Loader2 className="w-3.5 h-3.5 animate-spin text-slate-500" />}
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  {scenes.map((item) => {
                    const active = scene === item.id;
                    return (
                      <button
                        key={item.id}
                        type="button"
                        disabled={isRunning}
                        onClick={() => setScene(item.id)}
                        aria-pressed={active}
                        className={`flex items-start gap-2.5 p-2.5 rounded-xl border text-left transition-colors disabled:opacity-60 ${
                          active
                            ? "bg-[#18181B] border-white/[0.2]"
                            : "bg-[#111113] border-white/[0.07] hover:border-white/[0.16]"
                        } ${item.id === "marble_cascade" ? "sm:col-span-2" : ""}`}
                      >
                        <span
                          className={`mt-0.5 shrink-0 ${active ? "text-[#F4F4F5]" : "text-[#9CA3AF]"}`}
                        >
                          {SCENE_ICONS[item.id] || <Sparkles className="w-4 h-4" />}
                        </span>
                        <span className="min-w-0">
                          <span className="block text-[13px] font-medium text-[#F4F4F5]">{item.name}</span>
                          <span className="block mt-0.5 text-[12px] text-[#9CA3AF] leading-snug">
                            {item.description}
                          </span>
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>

              <div className="space-y-2">
                <span className="text-[13px] font-medium text-[#E4E4E7]">Палитра</span>
                <div className="flex flex-wrap gap-2">
                  {palettes.map((p) => {
                    const active = palette === p.id;
                    return (
                      <button
                        key={p.id}
                        type="button"
                        disabled={isRunning}
                        onClick={() => setPalette(p.id)}
                        aria-pressed={active}
                        title={p.description}
                        className={`inline-flex items-center gap-2 px-2.5 py-1.5 rounded-xl border text-[12.5px] transition-colors disabled:opacity-60 ${
                          active
                            ? "bg-[#18181B] border-white/[0.22] text-[#F4F4F5]"
                            : "bg-[#111113] border-white/[0.07] text-[#A1A1AA] hover:text-[#F4F4F5] hover:border-white/[0.16]"
                        }`}
                      >
                        <span className="inline-flex items-center gap-0.5">
                          {(p.preview_colors || []).slice(0, 3).map((hex) => (
                            <span
                              key={hex}
                              className="w-3.5 h-3.5 rounded-full border border-white/20"
                              style={{ backgroundColor: hex }}
                            />
                          ))}
                        </span>
                        {p.name}
                      </button>
                    );
                  })}
                </div>
              </div>

              <div className="rounded-xl border border-white/[0.07] bg-[#111113] p-3 space-y-3">
                <div className="space-y-1.5">
                  <span className="block text-[12.5px] text-[#9CA3AF]">Формат</span>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                    {aspectOptions.map((opt) => {
                      const active = aspect === opt.id;
                      return (
                        <button
                          key={opt.id}
                          type="button"
                          disabled={isRunning}
                          onClick={() => setAspect(opt.id)}
                          className={`px-2.5 py-2 rounded-lg border text-[12.5px] font-medium transition-colors disabled:opacity-60 ${
                            active
                              ? "bg-[#18181B] border-white/[0.18] text-[#F4F4F5]"
                              : "bg-[#09090B] border-white/[0.07] text-[#9CA3AF] hover:text-[#F4F4F5]"
                          }`}
                        >
                          {opt.label}
                        </button>
                      );
                    })}
                  </div>
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div className="space-y-1.5">
                    <span className="block text-[12.5px] text-[#9CA3AF]">Длительность</span>
                    <div className="flex flex-wrap gap-1.5">
                      {DURATIONS.map((d) => (
                        <button
                          key={d}
                          type="button"
                          disabled={isRunning}
                          onClick={() => setDuration(d)}
                          className={`px-2.5 py-1.5 rounded-lg border text-[12.5px] transition-colors disabled:opacity-60 ${
                            duration === d
                              ? "bg-[#18181B] border-white/[0.18] text-[#F4F4F5]"
                              : "bg-[#09090B] border-white/[0.07] text-[#9CA3AF] hover:text-[#F4F4F5]"
                          }`}
                        >
                          {d} с
                        </button>
                      ))}
                    </div>
                  </div>

                  <div className="space-y-1.5">
                    <span className="block text-[12.5px] text-[#9CA3AF]">Скорость</span>
                    <div className="flex flex-wrap gap-1.5">
                      {speedOptions.map((opt) => (
                        <button
                          key={opt.id}
                          type="button"
                          disabled={isRunning}
                          onClick={() => setSpeed(opt.id)}
                          className={`px-2.5 py-1.5 rounded-lg border text-[12.5px] transition-colors disabled:opacity-60 ${
                            speed === opt.id
                              ? "bg-[#18181B] border-white/[0.18] text-[#F4F4F5]"
                              : "bg-[#09090B] border-white/[0.07] text-[#9CA3AF] hover:text-[#F4F4F5]"
                          }`}
                        >
                          {opt.label}
                        </button>
                      ))}
                    </div>
                  </div>

                  <div className="space-y-1.5">
                    <span className="block text-[12.5px] text-[#9CA3AF]">FPS</span>
                    <div className="flex gap-1.5">
                      {[30, 60].map((value) => (
                        <button
                          key={value}
                          type="button"
                          disabled={isRunning}
                          onClick={() => setFps(value)}
                          className={`px-2.5 py-1.5 rounded-lg border text-[12.5px] transition-colors disabled:opacity-60 ${
                            fps === value
                              ? "bg-[#18181B] border-white/[0.18] text-[#F4F4F5]"
                              : "bg-[#09090B] border-white/[0.07] text-[#9CA3AF] hover:text-[#F4F4F5]"
                          }`}
                        >
                          {value}
                        </button>
                      ))}
                    </div>
                  </div>

                  <div className="space-y-1.5">
                    <span className="block text-[12.5px] text-[#9CA3AF]">Seed</span>
                    <div className="flex items-center gap-1.5">
                      <input
                        type="number"
                        value={seedText}
                        disabled={isRunning}
                        onChange={(e) => setSeedText(e.target.value)}
                        className="min-w-0 flex-1 px-2.5 py-1.5 rounded-lg bg-[#09090B] border border-white/[0.1] text-[12.5px] text-[#F4F4F5] tabular-nums disabled:opacity-60"
                        placeholder="42"
                      />
                      <button
                        type="button"
                        disabled={isRunning}
                        onClick={() => setSeedText(String(randomSeed()))}
                        className="px-2.5 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[12.5px] text-[#E4E4E7] inline-flex items-center gap-1 disabled:opacity-50"
                        title="Случайный seed"
                      >
                        <Dices className="w-3.5 h-3.5" />
                        Случайный
                      </button>
                    </div>
                  </div>
                </div>

                <div className="space-y-2 border-t border-white/[0.06] pt-2.5">
                  <label className="flex items-center justify-between gap-2 cursor-pointer">
                    <span className="inline-flex items-center gap-2 text-[13px] text-[#E4E4E7]">
                      {soundEnabled ? (
                        <Volume2 className="w-4 h-4 text-[#9CA3AF]" />
                      ) : (
                        <VolumeX className="w-4 h-4 text-[#71717A]" />
                      )}
                      Звук отскоков
                    </span>
                    <input
                      type="checkbox"
                      disabled={isRunning}
                      checked={soundEnabled}
                      onChange={(e) => setSoundEnabled(e.target.checked)}
                      className="rounded accent-[#E4E4E7] disabled:opacity-50"
                    />
                  </label>
                  <div className={soundEnabled ? "" : "opacity-50"}>
                    <div className="flex justify-between text-[12px] text-[#9CA3AF] mb-1">
                      <span>Громкость</span>
                      <span className="tabular-nums text-[#E4E4E7]">{Math.round(soundVolume * 100)}%</span>
                    </div>
                    <input
                      type="range"
                      min={0}
                      max={1}
                      step={0.05}
                      disabled={isRunning || !soundEnabled}
                      value={soundVolume}
                      onChange={(e) => setSoundVolume(Number(e.target.value))}
                      className="w-full accent-[#E4E4E7] disabled:cursor-not-allowed"
                      aria-label="Громкость звука отскоков"
                    />
                  </div>
                </div>
              </div>

              <div className="space-y-1.5">
                <label className="block text-[12.5px] text-[#9CA3AF]">Имя файла (необязательно)</label>
                <input
                  type="text"
                  value={name}
                  disabled={isRunning}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="Например, neon_arena — без имени соберётся автоматически"
                  maxLength={80}
                  className="w-full px-2.5 py-2 rounded-lg bg-[#09090B] border border-white/[0.1] text-[13px] text-[#F4F4F5] placeholder:text-[#9CA3AF] disabled:opacity-60"
                />
              </div>

              {jobError && (
                <div className="text-[12.5px] text-[#E57373] bg-[#18181B] border border-[#E57373]/30 rounded-lg px-3 py-2 leading-relaxed">
                  {jobError}
                </div>
              )}
            </div>
          </div>
        </div>

        {/* Footer */}
        <div className="modal-compact-foot px-4 py-3 border-t border-white/[0.07] bg-[#111113] space-y-2">
          {isRunning && (
            <div className="space-y-1.5">
              <div className="flex items-center justify-between text-[12.5px] text-[#D4D4D8]">
                <span>{cancelling ? "Отменяю генерацию…" : "Генерирую залипалку…"}</span>
                <span className="tabular-nums">{progress}%</span>
              </div>
              <div className="h-1.5 w-full rounded-full bg-[#27272A] overflow-hidden">
                <div
                  className="h-full bg-[#FAFAFA] transition-[width] duration-300"
                  style={{ width: `${progress}%` }}
                />
              </div>
            </div>
          )}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="text-[12.5px] text-slate-500">
              {jobState === "done" && result
                ? `Готово: ${result.name}`
                : isRunning
                ? "Ролик сохранится в библиотеку залипалок"
                : "Сцена, палитра и звук настраиваются до запуска"}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {isRunning && (
                <button
                  type="button"
                  disabled={cancelling}
                  onClick={() => void handleCancel()}
                  className="px-3.5 py-1.5 rounded-lg text-[12.5px] font-medium bg-[#18181B] hover:bg-[#222226] border border-white/[0.1] text-[#E57373] disabled:opacity-50 inline-flex items-center gap-1.5"
                >
                  {cancelling ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Square className="w-3 h-3" />}
                  Отмена
                </button>
              )}
              <button
                type="button"
                onClick={handleClose}
                className="px-3.5 py-1.5 rounded-lg text-[12.5px] font-medium bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-slate-200 transition"
              >
                Закрыть
              </button>
              <button
                type="button"
                disabled={isRunning || metaLoading}
                onClick={() => void handleStart()}
                className="px-4 py-1.5 rounded-lg text-[12.5px] font-semibold bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] disabled:opacity-40 inline-flex items-center gap-1.5 transition"
              >
                {isRunning ? (
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                ) : (
                  <Sparkles className="w-3.5 h-3.5" />
                )}
                Сгенерировать и сохранить
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
