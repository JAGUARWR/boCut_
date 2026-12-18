import { useDialog } from "../hooks/useDialog";
import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  Check,
  Clock,
  ExternalLink,
  Loader2,
  Pause,
  Pencil,
  Play,
  Plus,
  Radio,
  RefreshCw,
  Save,
  Scissors,
  Square,
  Trash2,
  Wifi,
  WifiOff,
  X,
} from "lucide-react";
import { api } from "../api";
import { isRetentionMode } from "../utils/configNorm";
import type {
  AssetsInfo,
  LiveCapture,
  Preset,
  Project,
  Streamer,
  StudioConfig,
} from "../types";

interface Props {
  presets: Preset[];
  assets: AssetsInfo | null;
  currentConfig: StudioConfig;
  onProjectQueued: (project: Project) => void;
}

const CAPTURE_MINUTES_OPTIONS = [5, 10, 15, 30];
const ACTIVE_CAPTURE_STATUSES = new Set(["starting", "recording", "finalizing"]);

const CROP_OPTIONS: { id: StudioConfig["crop_mode"]; label: string }[] = [
  { id: "split", label: "Сплит + Вебка" },
  { id: "webcam_retention", label: "Вебка + залипалка" },
  { id: "webcam_blur", label: "Вебка по центру + блюр" },
  { id: "auto", label: "Умный кроп" },
  { id: "blur", label: "Размытый фон" },
  { id: "center", label: "Центр-кроп" },
  { id: "full_retention", label: "Фулл + Залипалка" },
];

function isActiveCapture(cap?: LiveCapture | null): boolean {
  return Boolean(cap && ACTIVE_CAPTURE_STATUSES.has(cap.status));
}

function formatClock(seconds: number): string {
  const total = Math.max(0, Math.floor(seconds));
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function formatBytes(bytes: number): string {
  const value = Math.max(0, Number(bytes) || 0);
  if (value < 1024 * 1024) return `${Math.max(1, Math.round(value / 1024))} КБ`;
  return `${(value / (1024 * 1024)).toFixed(1)} МБ`;
}

function formatDate(iso?: string): string {
  if (!iso) return "—";
  try {
    return new Date(iso).toLocaleString("ru-RU");
  } catch {
    return iso;
  }
}

function looksLikeStreamerUrl(value: string): boolean {
  const raw = value.trim();
  if (!/^https?:\/\//i.test(raw)) return false;
  try {
    const parsed = new URL(raw);
    const host = parsed.hostname.toLowerCase();
    return (
      host === "youtu.be" ||
      host.endsWith("youtube.com") ||
      host.endsWith("twitch.tv")
    );
  } catch {
    return false;
  }
}

function presetConfigFor(
  rawPreset: Partial<StudioConfig> | undefined,
  fallback: StudioConfig,
): Partial<StudioConfig> {
  const p = rawPreset || {};
  return {
    ...fallback,
    ...p,
    ai_count: Number(p.ai_count) || Number(fallback.ai_count) || 5,
    crop_mode: (p.crop_mode || fallback.crop_mode || "split") as StudioConfig["crop_mode"],
    banner_file: p.banner_file || "",
    retention_preset: p.retention_preset || "",
  };
}

export const StreamersView: React.FC<Props> = ({
  presets,
  assets,
  currentConfig,
  onProjectQueued,
}) => {
  const [streamers, setStreamers] = useState<Streamer[]>([]);
  const [loading, setLoading] = useState(true);
  const [checkingAll, setCheckingAll] = useState(false);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [filter, setFilter] = useState<"all" | "live">("all");
  const [captures, setCaptures] = useState<LiveCapture[]>([]);
  const [captureBusy, setCaptureBusy] = useState<Record<string, boolean>>({});
  const [captureMinutes, setCaptureMinutes] = useState<Record<string, number>>({});
  const [deleteConfirmId, setDeleteConfirmId] = useState<string | null>(null);
  const [, setClockTick] = useState(0);

  const onProjectQueuedRef = useRef(onProjectQueued);
  onProjectQueuedRef.current = onProjectQueued;
  const seenActiveCapturesRef = useRef<Set<string>>(new Set());
  const handledCapturesRef = useRef<Set<string>>(new Set());
  const capturesFetchedAtRef = useRef<number>(Date.now());

  // Add streamer form
  const [url, setUrl] = useState("");
  const [name, setName] = useState("");
  const [intervalMin, setIntervalMin] = useState(30);
  const [autoStart, setAutoStart] = useState(true);
  const [selectedPresetId, setSelectedPresetId] = useState("__current__");
  const [clipCount, setClipCount] = useState<number>(currentConfig.ai_count || 5);
  const [cropMode, setCropMode] = useState<StudioConfig["crop_mode"]>(
    currentConfig.crop_mode || "split",
  );
  const [bannerFile, setBannerFile] = useState<string>(currentConfig.banner_file || "");
  const [retentionPreset, setRetentionPreset] = useState<string>(
    currentConfig.retention_preset || "",
  );
  const [liveCaptureMinutes, setLiveCaptureMinutes] = useState(10);
  const [notifyLive, setNotifyLive] = useState(true);
  const [autoCaptureLive, setAutoCaptureLive] = useState(false);
  const [adding, setAdding] = useState(false);
  const [formError, setFormError] = useState("");

  // Edit modal
  const [editing, setEditing] = useState<Streamer | null>(null);
  const dialogRef = useDialog(Boolean(editing), () => setEditing(null));
  const [editPresetId, setEditPresetId] = useState("__custom__");
  const [editClipCount, setEditClipCount] = useState(5);
  const [editCropMode, setEditCropMode] = useState<StudioConfig["crop_mode"]>("split");
  const [editBannerFile, setEditBannerFile] = useState("");
  const [editRetentionPreset, setEditRetentionPreset] = useState("");
  const [editIntervalMin, setEditIntervalMin] = useState(30);
  const [editAutoStart, setEditAutoStart] = useState(true);
  const [editLiveMinutes, setEditLiveMinutes] = useState(10);
  const [editNotifyLive, setEditNotifyLive] = useState(true);
  const [editAutoCaptureLive, setEditAutoCaptureLive] = useState(false);
  const [editEnabled, setEditEnabled] = useState(true);
  const [editSaving, setEditSaving] = useState(false);
  const [editError, setEditError] = useState("");

  const loadStreamers = async () => {
    setLoading(true);
    try {
      const res = await api.streamers();
      setStreamers(res.streamers || []);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadStreamers();
  }, []);

  const openProjectById = async (projectId: string) => {
    if (!projectId) return;
    try {
      const res = await api.getProject(projectId);
      if (res.project) {
        onProjectQueuedRef.current(res.project);
      }
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  const openProjectForCapture = async (cap: LiveCapture, announce = true) => {
    if (!cap.project_id) return;
    if (handledCapturesRef.current.has(cap.capture_id)) return;
    handledCapturesRef.current.add(cap.capture_id);
    if (announce) {
      setNotice(
        `Эфир нарезан: проект «${cap.project_title || cap.project_id}» поставлен в очередь.`,
      );
    }
    await openProjectById(cap.project_id);
  };

  const applyCaptures = (list: LiveCapture[]) => {
    capturesFetchedAtRef.current = Date.now();
    setCaptures(list);
    for (const cap of list) {
      if (isActiveCapture(cap)) {
        seenActiveCapturesRef.current.add(cap.capture_id);
        continue;
      }
      if (
        seenActiveCapturesRef.current.has(cap.capture_id) &&
        !handledCapturesRef.current.has(cap.capture_id)
      ) {
        if ((cap.status === "queued" || cap.status === "done") && cap.project_id) {
          void openProjectForCapture(cap);
        } else if (cap.status === "error") {
          handledCapturesRef.current.add(cap.capture_id);
          setError(`Захват завершился ошибкой: ${cap.error || "неизвестная ошибка"}`);
        } else if (cap.status === "cancelled") {
          handledCapturesRef.current.add(cap.capture_id);
        }
      }
    }
  };

  // Поллинг /api/live-capture раз в 2 секунды, пока открыт экран «Стримеры».
  useEffect(() => {
    let stopped = false;
    let pending = false;
    const poll = async () => {
      if (document.hidden || pending) return;
      pending = true;
      try {
        const res = await api.liveCaptures();
        if (stopped) return;
        applyCaptures(res.captures || []);
      } catch {
        // Тихо пропускаем временные сбои поллинга, чтобы не мигать ошибкой.
      } finally {
        pending = false;
      }
    };
    void poll();
    const timer = window.setInterval(() => void poll(), 2000);
    return () => {
      stopped = true;
      window.clearInterval(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const hasActiveCapture = captures.some((c) => isActiveCapture(c));
  useEffect(() => {
    if (!hasActiveCapture) return;
    const timer = window.setInterval(() => { if (!document.hidden) setClockTick((v) => v + 1); }, 1000);
    return () => window.clearInterval(timer);
  }, [hasActiveCapture]);

  const activeByStreamer = useMemo(() => {
    const map: Record<string, LiveCapture> = {};
    for (const cap of captures) {
      if (isActiveCapture(cap) && cap.streamer_id && !map[cap.streamer_id]) {
        map[cap.streamer_id] = cap;
      }
    }
    return map;
  }, [captures]);

  const liveCount = useMemo(
    () => streamers.filter((st) => Boolean(st.is_live)).length,
    [streamers],
  );
  const activeCaptureCount = useMemo(
    () => captures.filter((cap) => isActiveCapture(cap)).length,
    [captures],
  );
  const visibleStreamers = useMemo(
    () => (filter === "live" ? streamers.filter((st) => Boolean(st.is_live)) : streamers),
    [filter, streamers],
  );
  const recentCompletedCaptures = useMemo(
    () =>
      captures
        .filter(
          (cap) =>
            !isActiveCapture(cap) &&
            (cap.status === "queued" || cap.status === "done") &&
            Boolean(cap.project_id),
        )
        .slice(0, 5),
    [captures],
  );

  const handleSelectPreset = (id: string) => {
    setSelectedPresetId(id);
    const src =
      id === "__current__"
        ? currentConfig
        : presets.find((p) => p.id === id)?.config || currentConfig;
    setClipCount(Number(src.ai_count) || 5);
    setCropMode(src.crop_mode || "split");
    setBannerFile(src.banner_file || "");
    setRetentionPreset(src.retention_preset || "");
  };

  const validateAddUrl = (): string => {
    const raw = url.trim();
    if (!raw) return "Укажите ссылку на канал Twitch или YouTube.";
    if (!looksLikeStreamerUrl(raw)) {
      return "Некорректная ссылка. Нужна ссылка вида https://www.twitch.tv/канал или https://www.youtube.com/@канал";
    }
    const lower = raw.toLowerCase();
    if (lower.includes("youtube.com") && !lower.includes("/@") && !lower.includes("/channel/") && !lower.includes("/c/")) {
      return "Для YouTube укажите ссылку на канал: /@handle или /channel/UC...";
    }
    return "";
  };

  const handleAdd = async (e: React.FormEvent) => {
    e.preventDefault();
    const validation = validateAddUrl();
    if (validation) {
      setFormError(validation);
      return;
    }
    setAdding(true);
    setError("");
    setNotice("");
    setFormError("");
    try {
      const baseCfg =
        selectedPresetId === "__current__"
          ? { ...currentConfig }
          : { ...(presets.find((p) => p.id === selectedPresetId)?.config || currentConfig) };
      const finalPreset: Partial<StudioConfig> = {
        ...baseCfg,
        source_mode: url.toLowerCase().includes("twitch.tv")
          ? "stream_vod"
          : baseCfg.source_mode || "video",
        ai_count: Math.max(1, Math.min(200, Number(clipCount) || 5)),
        crop_mode: cropMode,
        banner_file: bannerFile,
        retention_preset: isRetentionMode(cropMode) ? retentionPreset : "",
        retention_videos: [],
        retention_video: "",
        retention_enabled: isRetentionMode(cropMode) && Boolean(retentionPreset),
      };
      const res = await api.createStreamer({
        url: url.trim(),
        name: name.trim(),
        auto_start: autoStart,
        check_interval_min: intervalMin,
        preset: finalPreset,
        live_capture_minutes: liveCaptureMinutes,
        notify_live: notifyLive,
        auto_capture_live: autoCaptureLive,
        enabled: true,
      });
      setStreamers(res.streamers || []);
      setUrl("");
      setName("");
      setNotice(`Канал добавлен: ${res.streamer.name}`);
    } catch (err: unknown) {
      setFormError(err instanceof Error ? err.message : String(err));
    } finally {
      setAdding(false);
    }
  };

  const handleCheckAll = async () => {
    setCheckingAll(true);
    setError("");
    setNotice("");
    try {
      const res = await api.checkStreamers();
      setStreamers(res.streamers || []);
      setNotice("Проверка всех каналов завершена.");
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setCheckingAll(false);
    }
  };

  const handleCheckOne = async (sid: string) => {
    setBusyKey(`check:${sid}`);
    setError("");
    try {
      const res = await api.checkStreamer(sid);
      setStreamers(res.streamers || []);
      const result = (res.results || [])[0] as
        | { error?: string; is_live?: boolean; live_title?: string }
        | undefined;
      if (result?.error) {
        setError(result.error);
      } else if (result?.is_live) {
        setNotice(`Канал в эфире${result.live_title ? `: ${result.live_title}` : "."}`);
      }
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKey(null);
    }
  };

  const handleToggleEnabled = async (st: Streamer) => {
    setBusyKey(`pause:${st.id}`);
    setError("");
    try {
      const res = await api.patchStreamer(st.id, { enabled: st.enabled === false });
      setStreamers(res.streamers || []);
      setNotice(
        st.enabled === false
          ? `Отслеживание включено: ${st.name}`
          : `Отслеживание поставлено на паузу: ${st.name}`,
      );
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKey(null);
    }
  };

  const handleCutLatest = async (sid: string) => {
    setBusyKey(`cut:${sid}`);
    setError("");
    try {
      const res = await api.cutLatestStreamerVod(sid);
      setStreamers((prev) => prev.map((x) => (x.id === sid ? res.streamer : x)));
      setNotice(`Проект «${res.project.title}» поставлен в очередь на нарезку.`);
      onProjectQueued(res.project);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKey(null);
    }
  };

  const minutesFor = (st: Streamer): number => {
    const selected =
      captureMinutes[st.id] ?? (Number(st.live_capture_minutes) || 10);
    return Math.max(1, Math.min(60, Number(selected) || 10));
  };

  const handleStartCapture = async (st: Streamer) => {
    const key = `capture:${st.id}`;
    setCaptureBusy((prev) => ({ ...prev, [key]: true }));
    setError("");
    setNotice("");
    try {
      const res = await api.startStreamerLiveCapture(st.id, minutesFor(st));
      const snap = res.capture;
      if (snap?.capture_id) {
        seenActiveCapturesRef.current.add(snap.capture_id);
        setCaptures((prev) => [snap, ...prev.filter((c) => c.capture_id !== snap.capture_id)]);
      }
      setNotice(
        `Захват эфира запущен${st.live_title ? `: ${st.live_title}` : ""}. Нажмите «Стоп и нарезать», чтобы завершить раньше таймера.`,
      );
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setCaptureBusy((prev) => ({ ...prev, [key]: false }));
    }
  };

  const updateCaptureInList = (snap: LiveCapture) => {
    if (!snap?.capture_id) return;
    setCaptures((prev) => {
      const exists = prev.some((c) => c.capture_id === snap.capture_id);
      const list = exists
        ? prev.map((c) => (c.capture_id === snap.capture_id ? snap : c))
        : [snap, ...prev];
      return list;
    });
  };

  const handleStopCapture = async (cap: LiveCapture) => {
    const key = `stop:${cap.capture_id}`;
    setCaptureBusy((prev) => ({ ...prev, [key]: true }));
    setError("");
    try {
      const res = await api.stopLiveCapture(cap.capture_id);
      updateCaptureInList(res.capture);
      if (res.capture?.status === "error") {
        setError(`Не удалось нарезать захват: ${res.capture.error || "неизвестная ошибка"}`);
      } else if (res.capture?.project_id) {
        await openProjectForCapture(res.capture);
      }
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setCaptureBusy((prev) => ({ ...prev, [key]: false }));
    }
  };

  const handleCancelCapture = async (cap: LiveCapture) => {
    const key = `cancel:${cap.capture_id}`;
    setCaptureBusy((prev) => ({ ...prev, [key]: true }));
    setError("");
    try {
      const res = await api.cancelLiveCapture(cap.capture_id);
      updateCaptureInList(res.capture);
      handledCapturesRef.current.add(cap.capture_id);
      setNotice("Захват эфира отменён, временные файлы удалены.");
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setCaptureBusy((prev) => ({ ...prev, [key]: false }));
    }
  };

  const handleDeleteConfirmed = async (st: Streamer) => {
    setBusyKey(`delete:${st.id}`);
    setError("");
    try {
      const res = await api.deleteStreamer(st.id);
      setStreamers(res.streamers || []);
      setDeleteConfirmId(null);
      setNotice(`Стример удалён: ${st.name}`);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKey(null);
    }
  };

  const openEdit = (st: Streamer) => {
    const p = st.preset || {};
    const matchedPreset = presets.find(
      (pr) => JSON.stringify(pr.config || {}) === JSON.stringify(st.preset || {}),
    );
    setEditing(st);
    setEditPresetId(matchedPreset?.id || "__custom__");
    setEditClipCount(Number(p.ai_count) || 5);
    setEditCropMode((p.crop_mode || "split") as StudioConfig["crop_mode"]);
    setEditBannerFile(p.banner_file || "");
    setEditRetentionPreset(p.retention_preset || "");
    setEditIntervalMin(st.check_interval_min || 30);
    setEditAutoStart(Boolean(st.auto_start));
    setEditLiveMinutes(Math.max(5, Math.min(60, Number(st.live_capture_minutes) || 10)));
    setEditNotifyLive(st.notify_live !== false);
    setEditAutoCaptureLive(Boolean(st.auto_capture_live));
    setEditEnabled(st.enabled !== false);
    setEditError("");
  };

  const handleEditPresetSelect = (id: string) => {
    setEditPresetId(id);
    if (!editing) return;
    const src =
      id === "__custom__"
        ? presetConfigFor(editing.preset, currentConfig)
        : presets.find((p) => p.id === id)?.config || editing.preset || {};
    const p = src as Partial<StudioConfig>;
    setEditClipCount(Number(p.ai_count) || 5);
    setEditCropMode((p.crop_mode || "split") as StudioConfig["crop_mode"]);
    setEditBannerFile(p.banner_file || "");
    setEditRetentionPreset(p.retention_preset || "");
  };

  const handleSaveEdit = async () => {
    if (!editing) return;
    setEditSaving(true);
    setEditError("");
    try {
      const basePreset = presetConfigFor(editing.preset, currentConfig);
      const finalPreset: Partial<StudioConfig> = {
        ...basePreset,
        ai_count: Math.max(1, Math.min(200, Number(editClipCount) || 5)),
        crop_mode: editCropMode,
        banner_file: editBannerFile,
        retention_preset: isRetentionMode(editCropMode) ? editRetentionPreset : "",
        retention_enabled: isRetentionMode(editCropMode) && Boolean(editRetentionPreset),
      };
      const res = await api.patchStreamer(editing.id, {
        preset: finalPreset,
        auto_start: editAutoStart,
        check_interval_min: editIntervalMin,
        live_capture_minutes: editLiveMinutes,
        notify_live: editNotifyLive,
        auto_capture_live: editAutoCaptureLive,
        enabled: editEnabled,
      });
      setStreamers(res.streamers || []);
      setEditing(null);
      setNotice(`Настройки сохранены: ${editing.name}`);
    } catch (err: unknown) {
      setEditError(err instanceof Error ? err.message : String(err));
    } finally {
      setEditSaving(false);
    }
  };

  const banners = assets?.banners || [];
  const retentions = assets?.retention_presets || [];

  return (
    <div className="flex-1 overflow-y-auto p-6 space-y-6 bg-[#09090B]">
      <div className="max-w-5xl mx-auto space-y-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h1 className="text-lg font-bold text-white flex items-center gap-2">
              <Radio className="w-5 h-5 text-[#F4F4F5]" />
              Отслеживание стримеров
            </h1>
            <p className="text-[13px] text-slate-400 mt-0.5">
              Проверка новых VOD и прямых эфиров YouTube и Twitch, захват онлайн-стрима и нарезка в один клик
            </p>
          </div>
          <button
            type="button"
            disabled={checkingAll || streamers.length === 0}
            onClick={handleCheckAll}
            className="px-3.5 py-2 rounded-xl bg-[#18181B] hover:bg-[#222226] border border-white/[0.09] text-[#E4E4E7] disabled:opacity-45 text-[13px] font-medium inline-flex items-center gap-1.5 transition"
          >
            {checkingAll ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
            ) : (
              <RefreshCw className="w-3.5 h-3.5" />
            )}
            Проверить сейчас
          </button>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl bg-[#111113] border border-white/[0.07] px-3.5 py-2.5">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[12.5px] text-slate-400 tabular-nums">
            <span>Отслеживается: {streamers.length}</span>
            <span className="text-slate-600">·</span>
            <span className={liveCount > 0 ? "text-red-300 font-medium" : ""}>
              В эфире: {liveCount}
            </span>
            <span className="text-slate-600">·</span>
            <span className={activeCaptureCount > 0 ? "text-[#F4F4F5] font-medium" : ""}>
              Идёт захват: {activeCaptureCount}
            </span>
          </div>
          <div className="inline-flex rounded-lg border border-white/[0.08] bg-[#09090B] p-0.5 text-[12.5px]">
            <button
              type="button"
              onClick={() => setFilter("all")}
              aria-pressed={filter === "all"}
              className={`px-2.5 py-1 rounded-md transition-colors ${
                filter === "all"
                  ? "bg-[#18181B] text-[#F4F4F5]"
                  : "text-slate-400 hover:text-[#F4F4F5]"
              }`}
            >
              Все
            </button>
            <button
              type="button"
              onClick={() => setFilter("live")}
              aria-pressed={filter === "live"}
              className={`px-2.5 py-1 rounded-md transition-colors ${
                filter === "live"
                  ? "bg-[#18181B] text-[#F4F4F5]"
                  : "text-slate-400 hover:text-[#F4F4F5]"
              }`}
            >
              В эфире
            </button>
          </div>
        </div>

        {error && (
          <div className="rounded-xl bg-[#18181B] border border-[#E57373]/30 px-4 py-2.5 text-[13px] text-[#E57373]">
            {error}
          </div>
        )}
        {notice && (
          <div className="rounded-xl bg-[#18181B] border border-white/[0.12] px-4 py-2.5 text-[13px] text-[#D4D4D8] flex items-center gap-2">
            <Check className="w-3.5 h-3.5 text-[#6EE7B7] shrink-0" />
            <span>{notice}</span>
          </div>
        )}

        {/* Add streamer form */}
        <form
          onSubmit={handleAdd}
          className="rounded-2xl bg-[#111113] border border-white/[0.07] p-4 space-y-3.5"
        >
          <div className="text-[13px] font-semibold text-slate-200 flex items-center gap-1.5">
            <Plus className="w-3.5 h-3.5 text-[#F4F4F5]" />
            Добавить стримера
          </div>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            <div className="md:col-span-2">
              <label className="block text-[12.5px] text-slate-400 mb-1">
                Ссылка на канал (YouTube @handle/channel или Twitch)
              </label>
              <input
                type="text"
                required
                value={url}
                onChange={(e) => {
                  setUrl(e.target.value);
                  if (formError) setFormError("");
                }}
                placeholder="https://www.twitch.tv/streamer или https://www.youtube.com/@channel"
                className={`w-full px-3 py-2 rounded-xl bg-[#09090B] border text-[13px] text-white focus:outline-none ${
                  formError ? "border-[#E57373]/60" : "border-white/[0.07] focus:border-white/[0.16]"
                }`}
              />
              {formError && (
                <div className="mt-1 text-[12.5px] text-[#E57373]">{formError}</div>
              )}
            </div>
            <div>
              <label className="block text-[12.5px] text-slate-400 mb-1">
                Имя (необязательно)
              </label>
              <input
                type="text"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="Автоопределение"
                className="w-full px-3 py-2 rounded-xl bg-[#09090B] border border-white/[0.07] text-[13px] text-white focus:outline-none focus:border-white/[0.16]"
              />
            </div>
          </div>

          <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
            <div>
              <label className="block text-[12.5px] text-slate-400 mb-1">Базовый пресет</label>
              <select
                value={selectedPresetId}
                onChange={(e) => handleSelectPreset(e.target.value)}
                className="w-full px-2.5 py-2 rounded-xl bg-[#09090B] border border-white/[0.07] text-[13px] text-white"
              >
                <option value="__current__">Текущие из Студии</option>
                {presets.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-[12.5px] text-slate-400 mb-1">Компоновка 9:16</label>
              <select
                value={cropMode}
                onChange={(e) => {
                  const mode = e.target.value as StudioConfig["crop_mode"];
                  setCropMode(mode);
                  if (!isRetentionMode(mode)) setRetentionPreset("");
                }}
                className="w-full px-2.5 py-2 rounded-xl bg-[#09090B] border border-white/[0.07] text-[13px] text-white"
              >
                {CROP_OPTIONS.map((opt) => (
                  <option key={opt.id} value={opt.id}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-[12.5px] text-slate-400 mb-1">Баннер</label>
              <select
                value={bannerFile}
                onChange={(e) => setBannerFile(e.target.value)}
                className="w-full px-2.5 py-2 rounded-xl bg-[#09090B] border border-white/[0.07] text-[13px] text-white"
              >
                <option value="">Без баннера</option>
                {banners.map((b) => (
                  <option key={b.name} value={b.name}>
                    {b.name}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-[12.5px] text-slate-400 mb-1">Залипалка низ</label>
              <select
                value={isRetentionMode(cropMode) ? retentionPreset : ""}
                disabled={!isRetentionMode(cropMode)}
                onChange={(e) => setRetentionPreset(e.target.value)}
                className="w-full px-2.5 py-2 rounded-xl bg-[#09090B] border border-white/[0.07] text-[13px] text-white disabled:opacity-40"
              >
                <option value="">Без залипалки</option>
                {retentions.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.name}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
            <div>
              <label className="block text-[12.5px] text-slate-400 mb-1">Клипов</label>
              <input
                type="number"
                min={1}
                max={200}
                value={clipCount}
                onChange={(e) => setClipCount(Number(e.target.value) || 5)}
                title="Количество клипов"
                className="w-full px-2.5 py-2 rounded-xl bg-[#09090B] border border-white/[0.07] text-[13px] text-white"
              />
            </div>
            <div>
              <label className="block text-[12.5px] text-slate-400 mb-1">
                Интервал проверки
              </label>
              <select
                value={intervalMin}
                onChange={(e) => setIntervalMin(Number(e.target.value))}
                title="Интервал проверки (мин)"
                className="w-full px-2.5 py-2 rounded-xl bg-[#09090B] border border-white/[0.07] text-[13px] text-white"
              >
                <option value={15}>15 мин</option>
                <option value={30}>30 мин</option>
                <option value={60}>1 час</option>
                <option value={120}>2 часа</option>
              </select>
            </div>
            <div>
              <label className="block text-[12.5px] text-slate-400 mb-1">
                Захват эфира (мин)
              </label>
              <select
                value={liveCaptureMinutes}
                onChange={(e) => setLiveCaptureMinutes(Number(e.target.value))}
                className="w-full px-2.5 py-2 rounded-xl bg-[#09090B] border border-white/[0.07] text-[13px] text-white"
              >
                {CAPTURE_MINUTES_OPTIONS.map((m) => (
                  <option key={m} value={m}>
                    {m} мин
                  </option>
                ))}
              </select>
            </div>
            <div className="flex flex-col justify-end gap-1.5 pb-0.5">
              <label className="inline-flex items-center gap-2 text-[12.5px] text-slate-300 cursor-pointer">
                <input
                  type="checkbox"
                  checked={notifyLive}
                  onChange={(e) => setNotifyLive(e.target.checked)}
                  className="accent-[#E4E4E7] rounded"
                />
                Уведомлять о выходе в эфир
              </label>
              <label className="inline-flex items-center gap-2 text-[12.5px] text-slate-300 cursor-pointer">
                <input
                  type="checkbox"
                  checked={autoCaptureLive}
                  onChange={(e) => setAutoCaptureLive(e.target.checked)}
                  className="accent-[#E4E4E7] rounded"
                />
                Автозахват эфира
              </label>
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
            <label className="inline-flex items-center gap-2 text-[12.5px] text-slate-300 cursor-pointer">
              <input
                type="checkbox"
                checked={autoStart}
                onChange={(e) => setAutoStart(e.target.checked)}
                className="accent-[#E4E4E7] rounded"
              />
              Автоматически запускать нарезку при появлении нового VOD
            </label>
            <button
              type="submit"
              disabled={adding || !url.trim()}
              className="px-4 py-2 rounded-xl bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] disabled:opacity-45 text-[13px] font-semibold inline-flex items-center gap-1.5 transition"
            >
              {adding ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <Plus className="w-3.5 h-3.5" />
              )}
              Добавить стримера
            </button>
          </div>
        </form>

        {/* Streamers cards */}
        {loading ? (
          <div className="py-12 text-center text-[13px] text-slate-500">
            Загрузка списка стримеров…
          </div>
        ) : visibleStreamers.length === 0 ? (
          <div className="rounded-2xl bg-[#111113] border border-white/[0.07] p-10 text-center text-[13px] text-slate-500">
            {streamers.length === 0
              ? "Пока нет отслеживаемых каналов. Добавьте ссылку на YouTube- или Twitch-стримера выше."
              : "Сейчас нет каналов в эфире. Переключите фильтр на «Все»."}
          </div>
        ) : (
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-3.5">
            {visibleStreamers.map((st) => {
              const enabled = st.enabled !== false;
              const isLive = Boolean(st.is_live);
              const busy = busyKey === `check:${st.id}` || busyKey === `cut:${st.id}` || busyKey === `pause:${st.id}` || busyKey === `delete:${st.id}`;
              const activeCap = activeByStreamer[st.id];
              const captureKey = `capture:${st.id}`;
              const startingCapture = Boolean(captureBusy[captureKey]);
              const currentMinutes = minutesFor(st);
              const minuteOptions = Array.from(
                new Set([...CAPTURE_MINUTES_OPTIONS, currentMinutes]),
              ).sort((a, b) => a - b);
              const confirmsDelete = deleteConfirmId === st.id;

              let liveElapsed = 0;
              let liveProgress = 0;
              let liveBytes = 0;
              if (activeCap) {
                const delta =
                  activeCap.status === "recording"
                    ? Math.max(0, (Date.now() - capturesFetchedAtRef.current) / 1000)
                    : 0;
                liveElapsed = Math.min(activeCap.target_sec, activeCap.elapsed_sec + delta);
                liveProgress = Math.max(
                  0,
                  Math.min(1, activeCap.target_sec > 0 ? liveElapsed / activeCap.target_sec : 0),
                );
                liveBytes = activeCap.bytes_written;
              }

              return (
                <div
                  key={st.id}
                  className={`rounded-2xl bg-[#111113] border p-4 space-y-3 ${
                    isLive
                      ? "border-red-400/25"
                      : st.new_vod_found
                      ? "border-white/[0.12]"
                      : "border-white/[0.07]"
                  } ${enabled ? "" : "opacity-70"}`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2 flex-wrap">
                        <span
                          className={`text-[11.5px] px-2 py-0.5 rounded-full font-semibold uppercase ${
                            st.platform === "twitch"
                              ? "bg-white/[0.06] text-[#9CA3AF] border border-white/[0.12]"
                              : "bg-red-500/15 text-[#E57373] border border-white/[0.07]"
                          }`}
                        >
                          {st.platform}
                        </span>
                        {isLive ? (
                          <span className="animate-pulse inline-flex items-center gap-1.5 text-[11.5px] px-2 py-0.5 rounded-full font-bold uppercase bg-red-500/20 text-red-200 border border-red-400/45">
                            <span className="w-1.5 h-1.5 rounded-full bg-red-400" />
                            В ЭФИРЕ
                          </span>
                        ) : (
                          <span className="inline-flex items-center gap-1 text-[11.5px] px-2 py-0.5 rounded-full bg-white/[0.04] text-slate-400 border border-white/[0.07]">
                            <WifiOff className="w-3 h-3" />
                            Офлайн
                          </span>
                        )}
                        {!enabled && (
                          <span className="inline-flex items-center gap-1 text-[11.5px] px-2 py-0.5 rounded-full bg-amber-500/10 text-amber-200 border border-amber-400/25">
                            <Pause className="w-3 h-3" />
                            Пауза
                          </span>
                        )}
                        {st.new_vod_found && (
                          <span className="text-[11.5px] px-2 py-0.5 rounded-full bg-[#18181B] text-[#D4D4D8] border border-white/[0.12] font-semibold">
                            Новый VOD
                          </span>
                        )}
                      </div>
                      <h3 className="text-sm font-semibold text-white truncate mt-1.5">{st.name}</h3>
                      <div className="text-[12.5px] text-slate-500 truncate mt-0.5">{st.url}</div>
                    </div>
                    {isLive && (
                      <span className="shrink-0 inline-flex items-center gap-1 text-[12px] text-red-300 bg-red-500/10 border border-red-400/20 px-2 py-1 rounded-lg">
                        <Wifi className="w-3 h-3" />
                        LIVE
                      </span>
                    )}
                  </div>

                  {isLive && (
                    <div className="rounded-xl bg-[#160C10] border border-red-400/20 px-3 py-2 text-[12.5px] text-red-100">
                      <div className="truncate font-medium" title={st.live_title || ""}>
                        {st.live_title || "Прямой эфир"}
                      </div>
                      {st.live_checked_at && (
                        <div className="text-[11.5px] text-red-200/60 mt-0.5">
                          Проверка эфира: {formatDate(st.live_checked_at)}
                        </div>
                      )}
                    </div>
                  )}

                  <div className="rounded-xl bg-[#09090B] border border-white/[0.07] px-3 py-2 text-[12.5px] space-y-1">
                    <div className="text-slate-300 truncate">
                      Последний VOD:{" "}
                      <span className="text-slate-200 font-medium">
                        {st.last_vod_title || "ещё не проверялся"}
                      </span>
                    </div>
                    <div className="flex items-center justify-between gap-2 text-slate-500 text-[11.5px]">
                      <span className="inline-flex items-center gap-1">
                        <Clock className="w-3 h-3" />
                        Проверен: {formatDate(st.last_checked_at)}
                      </span>
                      <span>Каждые {st.check_interval_min} мин</span>
                    </div>
                    {st.last_error && (
                      <div className="text-[#E57373] truncate" title={st.last_error}>
                        Ошибка: {st.last_error}
                      </div>
                    )}
                  </div>

                  {activeCap && (
                    <div className="rounded-xl bg-[#0D1210] border border-emerald-400/25 p-3 space-y-2">
                      <div className="flex items-center justify-between gap-2 text-[12.5px]">
                        <span className="inline-flex items-center gap-1.5 font-medium text-emerald-200">
                          <Radio className="w-3.5 h-3.5 animate-pulse" />
                          {activeCap.status === "finalizing"
                            ? "Финализация захвата…"
                            : activeCap.status === "starting"
                            ? "Подключение к эфиру…"
                            : "Идёт захват эфира"}
                        </span>
                        <span className="tabular-nums text-[#F4F4F5] font-semibold">
                          {formatClock(liveElapsed)} / {formatClock(activeCap.target_sec)}
                        </span>
                      </div>
                      <div className="h-1.5 w-full rounded-full bg-white/[0.06] overflow-hidden">
                        <div
                          className="h-full bg-emerald-400/80 transition-[width] duration-500"
                          style={{ width: `${Math.round(liveProgress * 100)}%` }}
                        />
                      </div>
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="text-[11.5px] text-slate-400 tabular-nums">
                          Записано: {formatBytes(liveBytes)}
                          {activeCap.live_title ? ` · ${activeCap.live_title}` : ""}
                        </span>
                        <div className="flex items-center gap-1.5">
                          <button
                            type="button"
                            disabled={Boolean(captureBusy[`stop:${activeCap.capture_id}`]) || activeCap.status === "finalizing"}
                            onClick={() => void handleStopCapture(activeCap)}
                            className="px-2.5 py-1.5 rounded-lg bg-emerald-400/90 hover:bg-emerald-300 text-[#06100B] text-[12px] font-semibold inline-flex items-center gap-1 disabled:opacity-50 transition"
                          >
                            {captureBusy[`stop:${activeCap.capture_id}`] ? (
                              <Loader2 className="w-3 h-3 animate-spin" />
                            ) : (
                              <Scissors className="w-3 h-3" />
                            )}
                            Стоп и нарезать
                          </button>
                          <button
                            type="button"
                            disabled={Boolean(captureBusy[`cancel:${activeCap.capture_id}`])}
                            onClick={() => void handleCancelCapture(activeCap)}
                            className="px-2.5 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[12px] text-slate-300 inline-flex items-center gap-1 disabled:opacity-50 transition"
                          >
                            {captureBusy[`cancel:${activeCap.capture_id}`] ? (
                              <Loader2 className="w-3 h-3 animate-spin" />
                            ) : (
                              <Square className="w-3 h-3" />
                            )}
                            Отмена
                          </button>
                        </div>
                      </div>
                    </div>
                  )}

                  {isLive && !activeCap && (
                    <div className="rounded-xl bg-[#0F1218] border border-white/[0.08] p-3 space-y-2">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="text-[12px] text-slate-400">Захват эфира</span>
                        <div className="flex flex-wrap items-center gap-1">
                          {minuteOptions.map((m) => (
                            <button
                              key={m}
                              type="button"
                              onClick={() =>
                                setCaptureMinutes((prev) => ({ ...prev, [st.id]: m }))
                              }
                              className={`px-2 py-1 rounded-md text-[11.5px] border transition-colors ${
                                currentMinutes === m
                                  ? "bg-[#18181B] border-white/[0.2] text-[#F4F4F5]"
                                  : "bg-transparent border-white/[0.07] text-slate-400 hover:text-[#F4F4F5]"
                              }`}
                            >
                              {m}м
                            </button>
                          ))}
                        </div>
                      </div>
                      <button
                        type="button"
                        disabled={startingCapture || !enabled}
                        onClick={() => void handleStartCapture(st)}
                        className="w-full px-3 py-2 rounded-lg bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-[13px] font-semibold inline-flex items-center justify-center gap-1.5 disabled:opacity-45 transition"
                        title={!enabled ? "Отслеживание на паузе" : undefined}
                      >
                        {startingCapture ? (
                          <Loader2 className="w-3.5 h-3.5 animate-spin" />
                        ) : (
                          <Radio className="w-3.5 h-3.5" />
                        )}
                        Захватить эфир ({currentMinutes} мин)
                      </button>
                    </div>
                  )}

                  {confirmsDelete ? (
                    <div className="rounded-xl bg-[#1A1113] border border-[#E57373]/30 p-3 flex flex-wrap items-center justify-between gap-2">
                      <span className="text-[12.5px] text-[#FCA5A5]">
                        Удалить стримера «{st.name}»?
                      </span>
                      <div className="flex items-center gap-1.5">
                        <button
                          type="button"
                          disabled={busyKey === `delete:${st.id}`}
                          onClick={() => void handleDeleteConfirmed(st)}
                          className="px-2.5 py-1.5 rounded-lg bg-[#E57373] hover:bg-[#ef8b8b] text-[#1A0A0A] text-[12px] font-semibold inline-flex items-center gap-1 disabled:opacity-50"
                        >
                          {busyKey === `delete:${st.id}` ? (
                            <Loader2 className="w-3 h-3 animate-spin" />
                          ) : (
                            <Trash2 className="w-3 h-3" />
                          )}
                          Удалить
                        </button>
                        <button
                          type="button"
                          onClick={() => setDeleteConfirmId(null)}
                          className="px-2.5 py-1.5 rounded-lg bg-[#18181B] border border-white/[0.08] text-[12px] text-slate-300"
                        >
                          Отмена
                        </button>
                      </div>
                    </div>
                  ) : (
                    <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5">
                      <div className="flex items-center gap-1.5">
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void handleCheckOne(st.id)}
                          className="px-2.5 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[12.5px] text-slate-200 inline-flex items-center gap-1 disabled:opacity-50 transition"
                        >
                          {busyKey === `check:${st.id}` ? (
                            <Loader2 className="w-3 h-3 animate-spin" />
                          ) : (
                            <RefreshCw className="w-3 h-3" />
                          )}
                          Проверить
                        </button>
                        <button
                          type="button"
                          disabled={busy || !st.last_vod_url}
                          onClick={() => void handleCutLatest(st.id)}
                          title={
                            st.last_vod_url
                              ? "Нарезать последний сохранённый VOD"
                              : "VOD ещё не найден — сначала проверьте канал"
                          }
                          className="px-2.5 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[12.5px] text-slate-200 inline-flex items-center gap-1 disabled:opacity-40 disabled:cursor-not-allowed transition"
                        >
                          {busyKey === `cut:${st.id}` ? (
                            <Loader2 className="w-3 h-3 animate-spin" />
                          ) : (
                            <Play className="w-3 h-3" />
                          )}
                          Нарезать последний VOD
                        </button>
                      </div>
                      <div className="flex items-center gap-1.5">
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => openEdit(st)}
                          className="px-2.5 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[12.5px] text-slate-200 inline-flex items-center gap-1 disabled:opacity-50 transition"
                        >
                          <Pencil className="w-3 h-3" />
                          Изменить
                        </button>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void handleToggleEnabled(st)}
                          title={enabled ? "Поставить отслеживание на паузу" : "Возобновить отслеживание"}
                          className="px-2.5 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[12.5px] text-slate-200 inline-flex items-center gap-1 disabled:opacity-50 transition"
                        >
                          {busyKey === `pause:${st.id}` ? (
                            <Loader2 className="w-3 h-3 animate-spin" />
                          ) : enabled ? (
                            <Pause className="w-3 h-3" />
                          ) : (
                            <Play className="w-3 h-3" />
                          )}
                          {enabled ? "Пауза" : "Вкл"}
                        </button>
                        <button
                          type="button"
                          disabled={busy || Boolean(activeCap)}
                          onClick={() => setDeleteConfirmId(st.id)}
                          title={
                            activeCap
                              ? "Сначала остановите или отмените захват эфира"
                              : "Удалить стримера"
                          }
                          className="p-1.5 rounded-lg text-slate-500 hover:text-[#E57373] hover:bg-[#18181B] disabled:opacity-40 disabled:cursor-not-allowed transition"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}

        {recentCompletedCaptures.length > 0 && (
          <div className="rounded-2xl bg-[#111113] border border-white/[0.07] p-3.5 space-y-2">
            <div className="text-[12.5px] font-medium text-slate-300">
              Последние захваты эфира
            </div>
            <div className="space-y-1.5">
              {recentCompletedCaptures.map((cap) => (
                <div
                  key={cap.capture_id}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-xl bg-[#09090B] border border-white/[0.06] px-3 py-2"
                >
                  <div className="min-w-0">
                    <div className="text-[12.5px] text-[#F4F4F5] truncate">
                      {cap.streamer_name || "Эфир"}
                      {cap.live_title ? ` — ${cap.live_title}` : ""}
                    </div>
                    <div className="text-[11.5px] text-slate-500 truncate">
                      {cap.project_title || cap.project_id}
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => void openProjectById(cap.project_id)}
                    className="px-2.5 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[12px] text-slate-200 inline-flex items-center gap-1 transition"
                  >
                    <ExternalLink className="w-3 h-3" />
                    Открыть проект
                  </button>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>

      {/* Edit modal */}
      {editing && (
        <div
          className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4"
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setEditing(null);
          }}
        >
          <div
            ref={dialogRef} role="dialog"
            aria-modal="true"
            aria-label="Изменить настройки стримера"
            className="w-full max-w-2xl max-h-[calc(var(--ui-vh)-32px)] overflow-y-auto rounded-2xl border border-[#2A3045] bg-[#111113] shadow-2xl"
          >
            <div className="px-4 py-3 border-b border-white/[0.07] flex items-center justify-between gap-2">
              <div className="min-w-0">
                <div className="text-sm font-semibold text-white truncate">
                  Изменить стримера: {editing.name}
                </div>
                <div className="text-[12px] text-slate-500 truncate">{editing.url}</div>
              </div>
              <button
                type="button"
                onClick={() => setEditing(null)}
                aria-label="Закрыть редактирование"
                className="p-1 rounded-lg text-slate-400 hover:text-white hover:bg-[#1E2333]"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="p-4 space-y-3.5">
              {editError && (
                <div className="rounded-xl bg-[#18181B] border border-[#E57373]/30 px-3 py-2 text-[12.5px] text-[#E57373]">
                  {editError}
                </div>
              )}
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                <div>
                  <label className="block text-[12.5px] text-slate-400 mb-1">Пресет</label>
                  <select
                    value={editPresetId}
                    onChange={(e) => handleEditPresetSelect(e.target.value)}
                    className="w-full px-2.5 py-2 rounded-xl bg-[#09090B] border border-white/[0.07] text-[13px] text-white"
                  >
                    <option value="__custom__">Свои настройки стримера</option>
                    {presets.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="block text-[12.5px] text-slate-400 mb-1">Компоновка 9:16</label>
                  <select
                    value={editCropMode}
                    onChange={(e) => {
                      const mode = e.target.value as StudioConfig["crop_mode"];
                      setEditCropMode(mode);
                      if (!isRetentionMode(mode)) setEditRetentionPreset("");
                    }}
                    className="w-full px-2.5 py-2 rounded-xl bg-[#09090B] border border-white/[0.07] text-[13px] text-white"
                  >
                    {CROP_OPTIONS.map((opt) => (
                      <option key={opt.id} value={opt.id}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="block text-[12.5px] text-slate-400 mb-1">Баннер</label>
                  <select
                    value={editBannerFile}
                    onChange={(e) => setEditBannerFile(e.target.value)}
                    className="w-full px-2.5 py-2 rounded-xl bg-[#09090B] border border-white/[0.07] text-[13px] text-white"
                  >
                    <option value="">Без баннера</option>
                    {banners.map((b) => (
                      <option key={b.name} value={b.name}>
                        {b.name}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="block text-[12.5px] text-slate-400 mb-1">Залипалка низ</label>
                  <select
                    value={isRetentionMode(editCropMode) ? editRetentionPreset : ""}
                    disabled={!isRetentionMode(editCropMode)}
                    onChange={(e) => setEditRetentionPreset(e.target.value)}
                    className="w-full px-2.5 py-2 rounded-xl bg-[#09090B] border border-white/[0.07] text-[13px] text-white disabled:opacity-40"
                  >
                    <option value="">Без залипалки</option>
                    {retentions.map((r) => (
                      <option key={r.id} value={r.id}>
                        {r.name}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="block text-[12.5px] text-slate-400 mb-1">Клипов</label>
                  <input
                    type="number"
                    min={1}
                    max={200}
                    value={editClipCount}
                    onChange={(e) => setEditClipCount(Number(e.target.value) || 5)}
                    className="w-full px-2.5 py-2 rounded-xl bg-[#09090B] border border-white/[0.07] text-[13px] text-white"
                  />
                </div>
                <div>
                  <label className="block text-[12.5px] text-slate-400 mb-1">
                    Интервал проверки
                  </label>
                  <select
                    value={editIntervalMin}
                    onChange={(e) => setEditIntervalMin(Number(e.target.value))}
                    className="w-full px-2.5 py-2 rounded-xl bg-[#09090B] border border-white/[0.07] text-[13px] text-white"
                  >
                    <option value={15}>15 мин</option>
                    <option value={30}>30 мин</option>
                    <option value={60}>1 час</option>
                    <option value={120}>2 часа</option>
                  </select>
                </div>
                <div>
                  <label className="block text-[12.5px] text-slate-400 mb-1">
                    Захват эфира (мин)
                  </label>
                  <select
                    value={editLiveMinutes}
                    onChange={(e) => setEditLiveMinutes(Number(e.target.value))}
                    className="w-full px-2.5 py-2 rounded-xl bg-[#09090B] border border-white/[0.07] text-[13px] text-white"
                  >
                    {Array.from(new Set([...CAPTURE_MINUTES_OPTIONS, editLiveMinutes]))
                      .sort((a, b) => a - b)
                      .map((m) => (
                        <option key={m} value={m}>
                          {m} мин
                        </option>
                      ))}
                  </select>
                </div>
                <div className="space-y-1.5 pt-1">
                  <label className="flex items-center gap-2 text-[12.5px] text-slate-300 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={editEnabled}
                      onChange={(e) => setEditEnabled(e.target.checked)}
                      className="accent-[#E4E4E7] rounded"
                    />
                    Отслеживание включено
                  </label>
                  <label className="flex items-center gap-2 text-[12.5px] text-slate-300 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={editAutoStart}
                      onChange={(e) => setEditAutoStart(e.target.checked)}
                      className="accent-[#E4E4E7] rounded"
                    />
                    Автозапуск нарезки нового VOD
                  </label>
                  <label className="flex items-center gap-2 text-[12.5px] text-slate-300 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={editNotifyLive}
                      onChange={(e) => setEditNotifyLive(e.target.checked)}
                      className="accent-[#E4E4E7] rounded"
                    />
                    Уведомлять о выходе в эфир
                  </label>
                  <label className="flex items-center gap-2 text-[12.5px] text-slate-300 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={editAutoCaptureLive}
                      onChange={(e) => setEditAutoCaptureLive(e.target.checked)}
                      className="accent-[#E4E4E7] rounded"
                    />
                    Автозахват эфира при выходе в эфир
                  </label>
                </div>
              </div>
              <div className="flex items-center justify-end gap-2 pt-1">
                <button
                  type="button"
                  onClick={() => setEditing(null)}
                  className="px-3.5 py-2 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[13px] text-slate-200 transition"
                >
                  Отмена
                </button>
                <button
                  type="button"
                  disabled={editSaving}
                  onClick={() => void handleSaveEdit()}
                  className="px-4 py-2 rounded-lg bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-[13px] font-semibold inline-flex items-center gap-1.5 disabled:opacity-50 transition"
                >
                  {editSaving ? (
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  ) : (
                    <Save className="w-3.5 h-3.5" />
                  )}
                  Сохранить
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
