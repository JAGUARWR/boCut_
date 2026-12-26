import React, { useEffect, useRef, useState } from "react";
import {
  ArrowUpToLine,
  CalendarClock,
  Check,
  ChevronDown,
  ChevronRight,
  ClipboardCopy,
  Clock,
  Flame,
  FolderOpen,
  FolderUp,
  Loader2,
  Pencil,
  Play,
  RefreshCw,
  RotateCcw,
  Send,
  Sliders,
  Square,
  Terminal,
  Trash2,
  Upload,
  Volume2,
  Wrench,
  X,
  Zap,
} from "lucide-react";
import { api, isYoutubeAuthError } from "../api";
import type { AudioTrackInfo, BatchRerenderStatus, Clip, Preset, Project, QueuedJobSummary, StudioConfig } from "../types";
import { cropModeLabel, retentionSummary } from "../utils/configNorm";
import { rangeSummary } from "../utils/timeRange";
import { HelpTip } from "./HelpTip";
import { AiDiagnosisCard } from "./AiDiagnosisCard";

function momentInfo(project: Project | null, clip: Clip) {
  const plan = project?.id === clip.project_id ? project.checkpoint?.segments_plan : undefined;
  const entry = Array.isArray(plan) ? plan[clip.index_num] : undefined;
  const reason = typeof entry?.reason === "string" ? entry.reason.trim() : "";
  const raw = clip.virality_score;
  // Older fast searches used a ten-point scale. E5 and AI already returned points out of 100.
  const legacy = entry?.score_scale !== 100 && raw != null && raw <= 10;
  const score = raw != null && Number.isFinite(raw)
    ? Math.max(0, Math.min(100, Math.round(legacy ? raw * 10 : raw)))
    : null;
  return { score, reason };
}

interface Props {
  source: string;
  onSourceChange: (v: string) => void;
  onPickFile: () => void;
  config: StudioConfig;
  onConfigChange: (patch: Partial<StudioConfig>) => void;
  project: Project | null;
  clips: Clip[];
  logs: string[];
  selectedClipId: string | null;
  onSelectClip: (clip: Clip) => void;
  onStartProject: () => void;
  onCancelProject: () => void;
  onResumeProject: (restart: boolean) => void;
  onPrioritizeProject: (projectId: string, forceNow: boolean) => Promise<void>;
  onClearQueue: () => Promise<void>;
  onCancelQueuedJob: (projectId: string) => Promise<void>;
  queuedJobs: QueuedJobSummary[];
  onRenameProject: (title: string) => Promise<void>;
  onRerenderClip: (clipId: string) => void;
  onCancelClipRerender?: (clipId: string) => void;
  onWatchClip?: (clip: Clip) => void;
  onEditClip: (clip: Clip) => void;
  onRevealClip: (clip: Clip) => void;
  onOpenProjectFolder: (projectId: string) => void;
  onPublishClip: (clip: Clip) => void;
  selectedBatchIds: string[];
  onToggleBatchSelect: (clipId: string) => void;
  onSelectUnpublishedBatch: () => void;
  onClearBatchSelect: () => void;
  onOpenBatchReels: () => void;
  onOpenSendToBot: () => void;
  zernioOk: boolean;
  audioTracks?: AudioTrackInfo[];
  audioTracksLoading?: boolean;
  errorMsg: string;
  onOpenSettings?: () => void;
  aiEnabled?: boolean;
  batchRerender?: BatchRerenderStatus | null;
  presets?: Preset[];
  onApplyPreset?: (preset: Preset) => void;
  onQuickStartPreset?: (preset: Preset) => void;
  onOpenWizard?: () => void;
  onOpenRerenderWizard?: () => void;
  onOpenPreviewDrawer?: () => void;
  onRepairClick?: () => void;
  repairBusy?: boolean;
  onBatchRerender?: (projectId: string, clipIds: string[] | null, overrides: Partial<StudioConfig>) => Promise<void>;
  onCancelBatchRerender?: (projectId: string) => Promise<void>;
  onClipsRandomized?: (clips: Clip[], batch?: BatchRerenderStatus | null) => void;
  onDisableProjectHyperframes?: () => Promise<void> | void;
}

const STAGES = ["Загрузка", "Речь", "Моменты", "Рендер"];

function parseStageSpeedBps(stageText: string): number | null {
  const m = (stageText || "").match(/([\d.,]+)\s*(КБ\/с|МБ\/с|KiB\/s|MiB\/s|KB\/s|MB\/s|B\/s)/i);
  if (!m) return null;
  const val = parseFloat(m[1].replace(",", "."));
  if (!Number.isFinite(val) || val <= 0) return null;
  const u = m[2].toLowerCase();
  if (u.startsWith("мб") || u.startsWith("m")) return val * 1024 * 1024;
  if (u.startsWith("кб") || u.startsWith("k")) return val * 1024;
  return val;
}

function parseDownloadMetrics(stageText: string): { speed: string | null; eta: string | null; slowFlag: boolean; pct: number | null } {
  const s = stageText || "";
  const spdM = s.match(/([\d.,]+\s*(?:КБ\/с|МБ\/с|KiB\/s|MiB\/s|KB\/s|MB\/s|B\/s))/i);
  const etaM = s.match(/(?:ETA\s*|~\s*)([0-9]+:[0-9:]+|\d+\s*[мс](?:\s*\d+\s*с)?)/i);
  const pctM = s.match(/(\d+(?:[.,]\d+)?)\s*%/);
  const slowFlag = s.toLowerCase().includes("низкая скорость сети");
  const pctVal = pctM ? parseFloat(pctM[1].replace(",", ".")) : NaN;
  return {
    speed: spdM ? spdM[1] : null,
    eta: etaM ? etaM[1] : null,
    slowFlag,
    pct: Number.isFinite(pctVal) ? Math.max(0, Math.min(100, Math.round(pctVal))) : null,
  };
}

function activeStageIndex(stageText: string, status?: string): number {
  if (status === "ready") return 4;
  const s = (stageText || "").toLowerCase();
  if (s.includes("скачиван") || s.includes("фрагмент") || s.startsWith("аудио:")) return 0;
  if (
    s.includes("транскриб") ||
    s.includes("реч") ||
    s.includes("whisper") ||
    s.includes("загрузка модели") ||
    s.includes("анализ аудио") ||
    s.includes("vad")
  )
    return 1;
  if (s.includes("рендер")) return 3;
  if (s.includes("скоринг") || s.includes("хайлайт") || s.includes("кандидат") || s.includes("момент") || s.includes("субтитр") || s.includes("веб")) return 2;
  return 0;
}

export const ClipsGrid: React.FC<Props> = ({
  source,
  onSourceChange,
  onPickFile,
  config,
  onConfigChange,
  project,
  clips,
  logs,
  selectedClipId,
  onSelectClip,
  onStartProject,
  onCancelProject,
  onResumeProject,
  onPrioritizeProject,
  onClearQueue,
  onCancelQueuedJob,
  queuedJobs,
  onRenameProject,
  onRerenderClip,
  onCancelClipRerender,
  onWatchClip,
  onEditClip,
  onRevealClip,
  onOpenProjectFolder,
  onPublishClip,
  selectedBatchIds,
  onToggleBatchSelect,
  onSelectUnpublishedBatch,
  onClearBatchSelect,
  onOpenBatchReels,
  onOpenSendToBot,
  zernioOk,
  audioTracks = [],
  audioTracksLoading = false,
  errorMsg,
  onOpenSettings,
  aiEnabled = false,
  batchRerender,
  presets = [],
  onApplyPreset,
  onQuickStartPreset,
  onOpenWizard,
  onOpenRerenderWizard,
  onOpenPreviewDrawer,
  onRepairClick,
  repairBusy = false,
  onBatchRerender,
  onCancelBatchRerender,
  onClipsRandomized,
  onDisableProjectHyperframes,
}) => {
  const [selectedPresetId, setSelectedPresetId] = useState<string | null>(null);
  const selectedPreset = presets.find((p) => p.id === selectedPresetId) || null;
  const isActive =
    project?.status === "queued" ||
    project?.status === "running" ||
    project?.status === "downloading" ||
    project?.status === "transcribing" ||
    project?.status === "rendering";
  const isMovies = config.source_mode === "movies";
  const canResume =
    project?.status === "error" ||
    project?.status === "failed" ||
    project?.status === "cancelled" ||
    project?.status === "interrupted";
  const isQueued = project?.status === "queued";
  const projectStopped = ["error", "failed", "cancelled", "interrupted"].includes(project?.status || "");
  const projectErrorText = (project?.error_text || "").trim();
  const errorBannerText = (errorMsg || "").trim();
  const inlineErrorDuplicatesBanner =
    projectErrorText.length > 0 && projectErrorText === errorBannerText;
  const stageIdx = project && !isQueued ? activeStageIndex(project.stage, project.status) : -1;
  const displayPct = project ? (isQueued && !project.blocking_job ? 0 : Math.round((project.progress || 0) * 100)) : 0;
  const [showLogs, setShowLogs] = useState(false);
  const [showStageHint, setShowStageHint] = useState(false);
  const [queueExpanded, setQueueExpanded] = useState(true);
  const [queueBusy, setQueueBusy] = useState(false);
  const [reportCopied, setReportCopied] = useState(false);
  const [cookiesBusy, setCookiesBusy] = useState(false);
  const [cookiesMsg, setCookiesMsg] = useState("");
  const [cookiesErr, setCookiesErr] = useState("");
  const cookiesInputRef = useRef<HTMLInputElement | null>(null);
  const youtubeAuthError = isYoutubeAuthError(errorMsg || project?.error_text || "");

  const handleUploadCookies = async (file: File | null | undefined) => {
    if (!file) return;
    setCookiesBusy(true);
    setCookiesMsg("");
    setCookiesErr("");
    try {
      const res = await api.uploadCookiesFile(file);
      setCookiesMsg(`cookies.txt подключён (${res.cookies_count} cookies). Запустите нарезку ещё раз.`);
    } catch (e) {
      setCookiesErr(e instanceof Error ? e.message : String(e));
    } finally {
      setCookiesBusy(false);
      if (cookiesInputRef.current) cookiesInputRef.current.value = "";
    }
  };
  const [stylesBusy, setStylesBusy] = useState(false);
  const [stylesRerender, setStylesRerender] = useState(false);
  const [stylesNotice, setStylesNotice] = useState("");
  const [renaming, setRenaming] = useState(false);
  const [renameVal, setRenameVal] = useState("");
  const [lowSpeedWarning, setLowSpeedWarning] = useState(false);
  const lowSpeedSinceRef = useRef<number | null>(null);
  const logBoxRef = useRef<HTMLDivElement | null>(null);
  const reportCopiedTimerRef = useRef<number | null>(null);
  const dlMetrics = parseDownloadMetrics(project?.stage || "");

  useEffect(() => {
    if (!isActive || isQueued || stageIdx !== 0) {
      lowSpeedSinceRef.current = null;
      setLowSpeedWarning(false);
      return;
    }
    const stageStr = project?.stage || "";
    if (dlMetrics.slowFlag) {
      setLowSpeedWarning(true);
      return;
    }
    const bps = parseStageSpeedBps(stageStr);
    if (bps !== null && bps < 300 * 1024) {
      const now = Date.now();
      if (lowSpeedSinceRef.current === null) {
        lowSpeedSinceRef.current = now;
      } else if (now - lowSpeedSinceRef.current >= 20_000) {
        setLowSpeedWarning(true);
      }
    } else if (bps !== null && bps >= 300 * 1024) {
      lowSpeedSinceRef.current = null;
      setLowSpeedWarning(false);
    }
  }, [isActive, isQueued, stageIdx, project?.stage, dlMetrics.slowFlag]);

  useEffect(() => {
    setRenaming(false);
    setRenameVal(project?.title || "");
  }, [project?.id, project?.title]);

  useEffect(() => {
    setSelectedPresetId(null);
  }, [project?.id]);

  useEffect(() => () => {
    if (reportCopiedTimerRef.current !== null) {
      window.clearTimeout(reportCopiedTimerRef.current);
      reportCopiedTimerRef.current = null;
    }
  }, []);

  const handleCopyErrorReport = async () => {
    let text = "";
    try {
      const rep = await api.getErrorReport(project?.id);
      text = rep.report_text || "";
    } catch {
      text = [
        `Ошибка UI: ${errorMsg || project?.error_text || project?.stage || ""}`,
        ...logs.slice(-30),
      ]
        .filter(Boolean)
        .join("\n");
    }
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.focus();
      ta.select();
      try {
        document.execCommand("copy");
      } finally {
        document.body.removeChild(ta);
      }
    }
    setReportCopied(true);
    if (reportCopiedTimerRef.current !== null) window.clearTimeout(reportCopiedTimerRef.current);
    reportCopiedTimerRef.current = window.setTimeout(() => {
      setReportCopied(false);
      reportCopiedTimerRef.current = null;
    }, 2500);
  };

  const handleRandomizeAllStyles = async () => {
    if (!project || stylesBusy) return;
    setStylesBusy(true);
    setStylesNotice("");
    try {
      const res = await api.randomizeProjectStyles(project.id, stylesRerender);
      if (res.clips && res.clips.length > 0) {
        onClipsRandomized?.(res.clips, res.batch || null);
      }
      setStylesNotice(
        res.rerender
          ? `Случайные стили назначены ${res.updated} клипам, запущен перерендер.`
          : `Случайные стили назначены ${res.updated} клипам. Нажмите «Перерендер» или включите «Сразу перерендерить», чтобы обновить видео.`
      );
    } catch (e) {
      setStylesNotice(e instanceof Error ? e.message : String(e));
    } finally {
      setStylesBusy(false);
    }
  };

  useEffect(() => {
    if (showLogs && logBoxRef.current) {
      logBoxRef.current.scrollTop = logBoxRef.current.scrollHeight;
    }
  }, [logs, showLogs]);

  return (
    <main className="flex-1 min-w-0 flex flex-col h-full bg-[#09090B]">
      {/* Minimalist Launch Bar */}
      <div className="px-6 py-4 border-b border-white/[0.07] bg-[#111113] space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative flex-1 min-w-[260px] flex items-center bg-[#18181B] border border-white/[0.07] focus-within:border-white/[0.16] rounded-lg transition-colors">
            <input
              type="text"
              value={source}
              onChange={(e) => onSourceChange(e.target.value)}
              placeholder="Ссылка YouTube / Twitch / VK Video / Kick или путь к файлу"
              className="flex-1 bg-transparent px-3.5 py-2.5 text-[13px] text-[#F4F4F5] placeholder:text-[#9CA3AF] focus:outline-none"
            />
            <button
              type="button"
              onClick={onPickFile}
              className="mr-1.5 px-2.5 py-1.5 rounded-md bg-[#222226] hover:bg-[#2A2A30] text-[12.5px] font-medium text-[#D4D4D8] hover:text-[#F4F4F5] inline-flex items-center gap-1.5 transition-colors shrink-0"
            >
              <FolderUp className="w-3.5 h-3.5" />
              Файл
            </button>
          </div>

          {isActive && source.trim() && project && source.trim() !== project.source_url_or_path && (
            <button
              type="button"
              onClick={onOpenWizard || onStartProject}
              className="px-3.5 py-2.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.14] text-[13px] font-medium text-[#F4F4F5] inline-flex items-center gap-1.5 transition-colors"
              title="Настроить и добавить новую ссылку в очередь"
            >
              <Play className="w-3.5 h-3.5 fill-current" />
              В очередь
            </button>
          )}

          <button
            type="button"
            onClick={onOpenWizard || onStartProject}
            className="px-4 py-2.5 rounded-lg bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[13px] font-medium text-[#09090B] inline-flex items-center gap-1.5 transition-colors"
          >
            <Sliders className="w-4 h-4" />
            Настроить (5 шагов)
          </button>

          {onOpenPreviewDrawer && (
            <button
              type="button"
              onClick={onOpenPreviewDrawer}
              className="px-3 py-2.5 rounded-lg text-[13px] font-medium text-[#A1A1AA] hover:text-[#F4F4F5] transition-colors"
            >
              Макет и превью
            </button>
          )}
          {onRepairClick && (
            <button
              type="button"
              disabled={repairBusy}
              onClick={onRepairClick}
              title="Остановить зависшие процессы, обновить yt-dlp и проверить сеть"
              className="px-3 py-2.5 rounded-lg text-[13px] font-medium text-[#A1A1AA] hover:text-[#F4F4F5] inline-flex items-center gap-1.5 disabled:opacity-50 transition-colors"
            >
              {repairBusy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Wrench className="w-3.5 h-3.5" />}
              Починить
            </button>
          )}
        </div>

        {/* Presets */}
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[12.5px] text-[#9CA3AF]">Пресеты</span>
            {presets.map((p) => {
              const active = selectedPresetId === p.id;
              return (
                <button
                  key={p.id}
                  type="button"
                  onClick={() => {
                    setSelectedPresetId(active ? null : p.id);
                    if (!active && onApplyPreset) onApplyPreset(p);
                  }}
                  className={`px-3 py-1.5 rounded-lg border text-[13px] transition-colors ${
                    active
                      ? "bg-[#222226] border-white/[0.16] text-[#F4F4F5] font-medium"
                      : "bg-[#18181B] border-white/[0.07] text-[#A1A1AA] hover:text-[#F4F4F5] hover:bg-[#222226]"
                  }`}
                >
                  {p.name}
                </button>
              );
            })}
            {onOpenWizard && (
              <button
                type="button"
                onClick={onOpenWizard}
                title="Создать пресет в мастере"
                aria-label="Создать пресет"
                className="w-8 h-8 rounded-lg border border-white/[0.07] bg-[#18181B] hover:bg-[#222226] text-[13px] text-[#A1A1AA] hover:text-[#F4F4F5] transition-colors"
              >
                +
              </button>
            )}
          </div>

          {selectedPreset && (
            <div className="flex items-center gap-2">
              <span className="text-[12.5px] text-[#9CA3AF] truncate max-w-[280px]">
                {selectedPreset.description || selectedPreset.name}
              </span>
              <button
                type="button"
                onClick={() => {
                  if (onQuickStartPreset) onQuickStartPreset(selectedPreset);
                }}
                className="px-3 py-1.5 rounded-lg bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[13px] font-medium text-[#09090B] inline-flex items-center gap-1.5 transition-colors shrink-0"
              >
                <Zap className="w-3.5 h-3.5" />
                Быстрый старт
              </button>
            </div>
          )}
        </div>

        {/* Current settings at a glance */}
        <div className="flex flex-wrap items-center gap-x-6 gap-y-2 text-[12.5px] text-[#9CA3AF]">
          <span>
            Кадр: <span className="text-[#F4F4F5] font-medium">{cropModeLabel(config.crop_mode)}</span>
          </span>
          {(config.range_start || config.range_end) && (
            <span>
              Диапазон:{" "}
              <span className="text-[#F4F4F5] font-medium">
                {rangeSummary(config.range_start, config.range_end)}
              </span>
            </span>
          )}
          <span>
            Залипалка: <span className="text-[#F4F4F5] font-medium">{retentionSummary(config)}</span>
          </span>
          <span>
            Субтитры: <span className="text-[#F4F4F5] font-medium">{config.sub_style || "Выкл"}</span>
          </span>
          <span>
            Моменты:{" "}
            <span className="text-[#F4F4F5] font-medium">
              {(config.search_engine || "smart") === "ai"
                ? "AI (Gemini)"
                : (config.search_engine || "smart") === "fast"
                ? "Быстрый"
                : "Умный E5"}
            </span>
          </span>
          <label className="inline-flex items-center gap-2">
            <span>Уникализация</span>
            <select
              value={config.uniquify_mode || "off"}
              onChange={(e) =>
                onConfigChange({
                  uniquify_mode: e.target.value as StudioConfig["uniquify_mode"],
                })
              }
              title="Меняет метаданные под смартфон, микро-скорость, цвет и звук в один проход — почти не нагружает ПК"
              className="px-2 py-1 rounded-md bg-[#18181B] border border-white/[0.1] text-[12.5px] text-[#F4F4F5]"
            >
              <option value="off">Выкл</option>
              <option value="light">Лёгкая (авто-зум)</option>
              <option value="light_no_zoom">Лёгкая (без зума)</option>
            </select>
          </label>
        </div>

        {isMovies && (audioTracksLoading || audioTracks.length > 0) && (
          <div className="flex flex-wrap items-center gap-2 text-[13px]">
            <span className="text-[13px] text-[#9CA3AF] shrink-0">Аудиодорожка:</span>
            {audioTracksLoading ? (
              <span className="text-[13px] text-[#9CA3AF] inline-flex items-center gap-1">
                <Loader2 className="w-3 h-3 animate-spin" />
                Сканирование дорожек…
              </span>
            ) : (
              <select
                value={config.audio_stream_index ?? ""}
                onChange={(e) =>
                  onConfigChange({
                    audio_stream_index: e.target.value === "" ? null : Number(e.target.value),
                  })
                }
                className="flex-1 max-w-md bg-[#09090B] border border-white/[0.08] rounded-lg px-2.5 py-1 text-[13px] text-[#F3F4F6]"
              >
                {audioTracks.map((t) => (
                  <option key={t.audio_index} value={t.audio_index}>
                    {t.label}
                  </option>
                ))}
              </select>
            )}
          </div>
        )}

        {errorMsg && (
          <div className="text-[13px] text-[#E57373] bg-[#18181B] border border-white/[0.07] rounded-lg px-3 py-1.5 flex flex-wrap items-start gap-2">
            <span className="min-w-0 flex-1 break-words">{errorMsg}</span>
            <button
              type="button"
              onClick={() => void handleCopyErrorReport()}
              className="shrink-0 whitespace-nowrap inline-flex items-center gap-1 px-2 py-0.5 rounded bg-[#222226] hover:bg-red-800/50 border border-white/[0.07] text-[13px] text-red-100"
            >
              <ClipboardCopy className="w-3 h-3" />
              {reportCopied ? "Отчёт скопирован" : "Скопировать отчёт"}
            </button>
          </div>
        )}

        {youtubeAuthError && (
          <div className="rounded-xl bg-[#18181B] border border-[#E57373]/30 px-3.5 py-3 space-y-2.5">
            <div className="text-[13px] font-medium text-[#F4F4F5]">
              YouTube требует подтвердить, что вы не бот
            </div>
            <div className="text-[13px] text-slate-400 leading-relaxed space-y-1">
              <div>1. Установите расширение «Get cookies.txt LOCALLY» в браузер.</div>
              <div>2. Откройте youtube.com в своём аккаунте и нажмите Export (сохранится cookies.txt).</div>
              <div>3. Загрузите cookies.txt сюда — после этого повторите запуск нарезки.</div>
            </div>
            <div className="text-[12.5px] text-slate-500">
              На Windows для Chrome/Edge надёжнее использовать именно cookies.txt или Firefox: чтение базы Chrome/Edge часто блокируется DPAPI.
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <input
                ref={cookiesInputRef}
                type="file"
                accept=".txt,text/plain"
                className="hidden"
                onChange={(e) => void handleUploadCookies(e.target.files?.[0])}
              />
              <button
                type="button"
                disabled={cookiesBusy}
                onClick={() => cookiesInputRef.current?.click()}
                className="px-3 py-1.5 rounded-lg bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-[13px] font-semibold inline-flex items-center gap-1.5 transition disabled:opacity-50"
              >
                {cookiesBusy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Upload className="w-3.5 h-3.5" />}
                Подключить cookies.txt (обход YouTube)
              </button>
              {onOpenSettings && (
                <button
                  type="button"
                  onClick={onOpenSettings}
                  className="px-3 py-1.5 rounded-lg bg-[#111113] hover:bg-[#222226] border border-white/[0.08] text-[13px] text-slate-200 transition"
                >
                  Открыть настройки YouTube-обхода
                </button>
              )}
            </div>
            {cookiesMsg && <div className="text-[13px] text-[#D4D4D8]">{cookiesMsg}</div>}
            {cookiesErr && <div className="text-[13px] text-[#E57373]">{cookiesErr}</div>}
          </div>
        )}

        <AiDiagnosisCard
          aiEnabled={aiEnabled}
          error={errorMsg || project?.error_text || ""}
          jobId={project?.id}
          logs={logs}
          compact
        />

        {project?.slow_motion_hint?.message &&
          config.hf_enabled !== false &&
          project.config?.hf_enabled !== false && (
            <div
              data-testid="hf-slow-motion-hint"
              className="rounded-xl bg-[#18181B] border border-amber-400/25 px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-2.5"
            >
              <div className="text-[13px] text-[#FCD34D] leading-snug min-w-0 flex-1">
                {project.slow_motion_hint.message}
              </div>
              <button
                type="button"
                onClick={() => {
                  if (onDisableProjectHyperframes) void onDisableProjectHyperframes();
                  else onConfigChange({ hf_enabled: false });
                }}
                className="shrink-0 px-2.5 py-1.5 rounded-lg bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-[12.5px] font-semibold"
              >
                Отключить моушн-графику
              </button>
            </div>
          )}

        {/* Active Task Card (Linear / Raycast style) */}
        {project && (
          <div className="rounded-xl bg-[#18181B] border border-white/[0.07] p-3.5 space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2 text-[13px]">
              {renaming ? (
                <form
                  onSubmit={async (e) => {
                    e.preventDefault();
                    if (!renameVal.trim()) return;
                    await onRenameProject(renameVal.trim());
                    setRenaming(false);
                  }}
                  className="flex items-center gap-1.5 flex-1 min-w-0"
                >
                  <input
                    type="text"
                    value={renameVal}
                    onChange={(e) => setRenameVal(e.target.value)}
                    autoFocus
                    className="flex-1 min-w-0 bg-[#111113] border border-white/[0.16] rounded-lg px-2 py-1 text-[13px] text-[#F4F4F5] focus:outline-none"
                  />
                  <button type="submit" className="p-1 rounded-md bg-[#FAFAFA] text-[#09090B]" title="Сохранить">
                    <Check className="w-3.5 h-3.5" />
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setRenaming(false);
                      setRenameVal(project.title);
                    }}
                    className="p-1 rounded-md bg-[#222226] text-[#A1A1AA]"
                    title="Отмена"
                  >
                    <X className="w-3.5 h-3.5" />
                  </button>
                </form>
              ) : (
                <div className="flex items-center gap-1.5 min-w-0 flex-1">
                  <span
                    className="font-medium text-[#F4F4F5] truncate"
                    title={project.output_dir ? `${project.title}\nПапка: ${project.output_dir}` : project.title}
                  >
                    {project.title}
                  </span>
                  <button
                    type="button"
                    onClick={() => {
                      setRenameVal(project.title);
                      setRenaming(true);
                    }}
                    className="p-1 rounded-md text-[#A1A1AA] hover:text-[#F4F4F5] hover:bg-[#222226] shrink-0 transition-colors"
                    title="Переименовать проект"
                  >
                    <Pencil className="w-3 h-3" />
                  </button>
                </div>
              )}

              <div className="flex flex-wrap items-center gap-1.5 min-w-0">
                <span className="text-[13px] text-[#A1A1AA] tabular-nums mr-1 whitespace-nowrap">
                  {isActive && stageIdx >= 0 && stageIdx < STAGES.length
                    ? `${STAGES[stageIdx]} · ${displayPct}%`
                    : project.status === "ready"
                    ? "Готово · 100%"
                    : isQueued
                    ? "В очереди"
                    : `${displayPct}%`}
                </span>

                {(project.output_dir || clips.length > 0) && (
                  <button
                    type="button"
                    onClick={() => onOpenProjectFolder(project.id)}
                    className="px-2 py-1 rounded-md bg-[#111113] hover:bg-[#222226] border border-white/[0.07] text-[13px] text-[#A1A1AA] hover:text-[#F4F4F5] inline-flex items-center gap-1 transition-colors"
                    title={project.output_dir ? `Открыть папку с клипами: ${project.output_dir}` : "Открыть папку с клипами"}
                  >
                    <FolderOpen className="w-3 h-3" />
                    Папка
                  </button>
                )}

                <button
                  type="button"
                  onClick={() => setShowLogs((v) => !v)}
                  className={`px-2 py-1 rounded-md text-[13px] border inline-flex items-center gap-1 transition-colors ${
                    showLogs
                      ? "bg-[#222226] border-white/[0.16] text-[#F4F4F5]"
                      : "bg-[#111113] border-white/[0.07] text-[#A1A1AA] hover:text-[#F4F4F5]"
                  }`}
                  title="Показать подробный журнал процесса"
                >
                  <Terminal className="w-3 h-3" />
                  Лог{logs.length > 0 ? ` (${logs.length})` : ""}
                </button>

                {clips.length > 0 && (
                  <>
                    <label
                      className="inline-flex items-center gap-1 px-1.5 py-1 rounded-md bg-[#111113] border border-white/[0.07] text-[12.5px] text-[#A1A1AA] cursor-pointer"
                      title="Сразу перерендерить клипы после назначения случайных стилей"
                    >
                      <input
                        type="checkbox"
                        checked={stylesRerender}
                        onChange={(e) => setStylesRerender(e.target.checked)}
                        className="rounded accent-[#E4E4E7]"
                      />
                      Сразу перерендерить
                    </label>
                    <button
                      type="button"
                      disabled={stylesBusy}
                      onClick={() => void handleRandomizeAllStyles()}
                      className="px-2 py-1 rounded-md bg-[#111113] hover:bg-[#222226] border border-white/[0.07] text-[13px] text-[#D4D4D8] hover:text-[#F4F4F5] inline-flex items-center gap-1 disabled:opacity-45 transition-colors"
                      title="Назначить каждому клипу случайный стиль субтитров"
                    >
                      {stylesBusy ? (
                        <Loader2 className="w-3 h-3 animate-spin" />
                      ) : (
                        <Zap className="w-3 h-3" />
                      )}
                      Случайный стиль всем клипам
                    </button>
                  </>
                )}

                {clips.length > 0 && onBatchRerender && (
                  <button
                    type="button"
                    disabled={
                      batchRerender?.project_id === project.id &&
                      (batchRerender.status === "running" || batchRerender.status === "restoring")
                    }
                    onClick={() => {
                      if (onOpenRerenderWizard) {
                        onOpenRerenderWizard();
                      }
                    }}
                    className="px-2 py-1 rounded-md bg-[#111113] hover:bg-[#222226] border border-white/[0.07] text-[13px] text-[#A1A1AA] hover:text-[#F4F4F5] inline-flex items-center gap-1 disabled:opacity-45 transition-colors"
              title="Обновить клипы с текущими настройками"
            >
              <RefreshCw className="w-3 h-3" />
              {selectedBatchIds.length > 0 ? `Перерендер (${selectedBatchIds.length})` : "Перерендер"}
                  </button>
                )}

                {isActive && (
                  <button
                    type="button"
                    onClick={onCancelProject}
                    className="px-2 py-1 rounded-md bg-[#111113] hover:bg-[#222226] border border-white/[0.07] text-[13px] text-[#D4D4D8] hover:text-[#E57373] inline-flex items-center gap-1 transition-colors"
                    title="Отменить задачу"
                  >
                    <Square className="w-2.5 h-2.5 fill-current" />
                    Отмена
                  </button>
                )}
              </div>
            </div>

            {stylesNotice && (
              <div className="rounded-lg bg-[#111113] border border-white/[0.07] px-3 py-1.5 text-[12.5px] text-[#D4D4D8] leading-snug">
                {stylesNotice}
              </div>
            )}

            {batchRerender && batchRerender.project_id === project.id && (
              <div className="rounded-lg bg-[#111113] border border-white/[0.07] px-3 py-2 space-y-1.5">
                <div className="flex items-center justify-between gap-2 text-[13px]">
                  <span className="text-[#F4F4F5] font-medium truncate">
                    {batchRerender.stage} ({batchRerender.done}/{batchRerender.total})
                  </span>
                  {(batchRerender.status === "running" || batchRerender.status === "restoring") &&
                    onCancelBatchRerender && (
                      <button
                        type="button"
                        onClick={() => onCancelBatchRerender(project.id)}
                        className="px-2 py-0.5 rounded bg-[#18181B] hover:bg-[#222226] border border-white/[0.07] text-[#D4D4D8] hover:text-[#E57373] text-[12.5px] font-medium shrink-0"
                      >
                        Отменить
                      </button>
                    )}
                </div>
                <div className="h-[3px] rounded-full bg-[#27272A] overflow-hidden">
                  <div
                    className="h-full bg-[#FAFAFA] text-[#09090B] transition-[width] duration-300"
                    style={{ width: `${Math.round((batchRerender.progress || 0) * 100)}%` }}
                  />
                </div>
              </div>
            )}

            {/* 3px Progress Bar */}
            <div className="h-[3px] w-full bg-[#27272A] rounded-full overflow-hidden">
              <div
                className={`h-full transition-[width] duration-300 ${
                  project.status === "error" || project.status === "failed"
                    ? "bg-[#E57373]"
                    : "bg-[#FAFAFA] text-[#09090B]"
                }`}
                style={{ width: `${displayPct}%` }}
              />
            </div>

            {/* Compact Horizontal Stepper */}
            <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[13px]">
              {STAGES.map((label, i) => {
                const done = project.status === "ready" || stageIdx > i;
                const active = !isQueued && isActive && stageIdx === i;
                return (
                  <React.Fragment key={label}>
                    <span
                      className={`inline-flex items-center gap-1.5 ${
                        done
                          ? "text-[#A1A1AA]"
                          : active
                          ? "text-[#F4F4F5] font-medium"
                          : "text-[#9CA3AF]"
                      }`}
                    >
                      {done ? (
                        <span>✓</span>
                      ) : active ? (
                        <span className="w-1.5 h-1.5 rounded-full bg-[#FAFAFA] text-[#09090B]" />
                      ) : (
                        <span>○</span>
                      )}
                      <span>{label}</span>
                    </span>
                    {i < STAGES.length - 1 && <span className="text-[#3F3F46]">—</span>}
                  </React.Fragment>
                );
              })}

              {!isQueued && isActive && (dlMetrics.speed || dlMetrics.eta || dlMetrics.pct !== null || project.stage) && (
                <div className="ml-auto flex items-center gap-2 min-w-0">
                  <span
                    className="text-[13px] text-[#A1A1AA] truncate max-w-[300px] tabular-nums"
                    title={project.stage}
                  >
                    {stageIdx === 0 && (dlMetrics.pct !== null || dlMetrics.speed || dlMetrics.eta)
                      ? [
                          dlMetrics.pct !== null ? `${dlMetrics.pct}%` : null,
                          dlMetrics.speed,
                          dlMetrics.eta ? `ETA ${dlMetrics.eta}` : null,
                        ].filter(Boolean).join(" · ")
                      : project.stage}
                  </span>
                  <button
                    type="button"
                    onClick={() => setShowStageHint((v) => !v)}
                    className="shrink-0 px-1.5 py-0.5 rounded bg-[#18181B] hover:bg-[#222226] border border-white/[0.07] text-[12.5px] text-[#A1A1AA] hover:text-[#F4F4F5]"
                    title="Подробности текущего этапа"
                  >
                    {showStageHint ? "Скрыть" : "?"}
                  </button>
                </div>
              )}
            </div>

            {!isQueued && isActive && showStageHint && (
              <div className="rounded-lg bg-[#111113] border border-white/[0.07] px-3 py-2 text-[13px] text-[#A1A1AA] flex flex-wrap items-center justify-between gap-2">
                <div className="space-y-0.5">
                  <div className="text-[#E4E4E7] font-medium">
                    Сейчас: {project.stage || STAGES[Math.max(0, stageIdx)]}
                  </div>
                  <div>
                    При первом запуске на этапе «Речь» скачивается модель Whisper (~500 МБ–1.5 ГБ) — далее она берётся из кэша мгновенно.
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => setShowLogs(true)}
                  className="shrink-0 px-2.5 py-1 rounded bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[13px] text-[#F4F4F5]"
                >
                  Открыть лог
                </button>
              </div>
            )}

              {lowSpeedWarning && isActive && !isQueued && stageIdx === 0 && (
                <div className="text-[13px] text-[#D4D4D8] bg-[#18181B] border border-white/[0.12] rounded-lg px-2.5 py-1">
                  Низкая скорость сети (обычно из-за VPN или провайдера). Попробуйте сменить сервер VPN.
                </div>
              )}
              {project.status === "queued" && (
                <div className="mt-1.5 rounded-xl border border-white/[0.12] bg-[#18181B] px-3 py-2.5 space-y-2">
                  <div className="text-[13px] text-[#D4D4D8] leading-snug">
                    {(() => {
                      const pos = Math.max(1, project.queue_position ?? 1);
                      const tot = Math.max(pos, project.queue_total ?? 1);
                      const blk = project.blocking_job;
                      if (blk) {
                        const blkPct = Math.round((blk.progress || 0) * 100);
                        return `Ожидание слота (#${pos} из ${tot}): сейчас выполняется «${blk.title}» (${blkPct}%)`;
                      }
                      return `В очереди (#${pos} из ${tot}): ожидание свободного слота воркера`;
                    })()}
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <div className="inline-flex items-center gap-1">
                      <button
                        type="button"
                        disabled={queueBusy}
                        onClick={async () => {
                          setQueueBusy(true);
                          try {
                            await onPrioritizeProject(project.id, true);
                          } finally {
                            setQueueBusy(false);
                          }
                        }}
                        className="px-3 py-1.5 rounded-lg bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] disabled:opacity-50 text-[#09090B] font-semibold text-[13px] inline-flex items-center gap-1 transition"
                      >
                        <Zap className="w-3.5 h-3.5" />
                        Запустить сейчас
                      </button>
                      <HelpTip title="Внеочередной запуск">
                        <p>Поставит текущую задачу на паузу с сохранением прогресса и сразу начнёт эту</p>
                      </HelpTip>
                    </div>
                    {(project.queue_position ?? 1) > 1 && (
                      <button
                        type="button"
                        disabled={queueBusy}
                        onClick={async () => {
                          setQueueBusy(true);
                          try {
                            await onPrioritizeProject(project.id, false);
                          } finally {
                            setQueueBusy(false);
                          }
                        }}
                        className="px-2.5 py-1.5 rounded-lg bg-[#1A1E2B] hover:bg-[#23283A] border border-[#2B3248] text-[13px] font-medium text-slate-200 inline-flex items-center gap-1 transition"
                      >
                        <ArrowUpToLine className="w-3.5 h-3.5" />
                        В начало очереди
                      </button>
                    )}
                    <button
                      type="button"
                      disabled={queueBusy}
                      onClick={onCancelProject}
                      className="px-2.5 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.07] text-[13px] font-medium text-[#D4D4D8] hover:text-[#E57373] inline-flex items-center gap-1 transition"
                    >
                      <X className="w-3.5 h-3.5" />
                      Отменить
                    </button>
                  </div>
                </div>
              )}

              <div
                className={`text-[13px] break-words leading-snug font-mono ${
                  project.status === "error" || project.status === "failed"
                    ? "text-[#E57373]"
                    : "text-slate-300"
                }`}
                title={
                  inlineErrorDuplicatesBanner
                    ? "Ошибка"
                    : project.error_text || project.stage || project.status
                }
              >
                {projectErrorText && !inlineErrorDuplicatesBanner
                  ? project.error_text
                  : project.status === "error" || project.status === "failed"
                  ? "Ошибка"
                  : project.stage ||
                    ({
                      queued: "В очереди",
                      running: "Выполняется",
                      ready: "Готово",
                    } as Record<string, string>)[project.status] ||
                    project.status}
              </div>
              {(project.status === "error" || project.status === "failed") &&
                !inlineErrorDuplicatesBanner && (
                <div className="pt-1">
                  <button
                    type="button"
                    onClick={() => void handleCopyErrorReport()}
                    className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.07] text-[13px] font-medium text-[#D4D4D8] hover:text-[#E57373] transition"
                  >
                    <ClipboardCopy className="w-3.5 h-3.5" />
                    {reportCopied ? "Отчёт скопирован" : "Скопировать отчёт"}
                  </button>
                </div>
              )}
              {canResume && (
                <div className="flex flex-wrap items-center gap-2 pt-1">
                  <button
                    type="button"
                    onClick={() => onResumeProject(false)}
                    className="px-2.5 py-1.5 rounded-lg bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-[13px] font-semibold flex items-center gap-1.5 transition"
                  >
                    <Play className="w-3.5 h-3.5 fill-current" />
                    Продолжить
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      if (window.confirm("Начать обработку заново? Текущий прогресс проекта будет сброшен.")) onResumeProject(true);
                    }}
                    title="Начать проект заново с нуля"
                    className="px-2.5 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[13px] font-medium text-slate-200 flex items-center gap-1.5 transition"
                  >
                    <RotateCcw className="w-3.5 h-3.5" />
                    Начать сначала
                  </button>
                </div>
              )}
              {showLogs && (
                <div
                  ref={logBoxRef}
                  className="mt-1 max-h-28 overflow-y-auto rounded-lg bg-[#09090B] border border-white/[0.07] px-2.5 py-1.5 font-mono text-[12.5px] leading-relaxed text-slate-400 space-y-0.5"
                >
                  {logs.length === 0 ? (
                    <div className="text-slate-600">Пока нет записей журнала…</div>
                  ) : (
                    logs.map((line, idx) => (
                      <div key={idx} className="whitespace-pre-wrap break-all">
                        {line}
                      </div>
                    ))
                  )}
                </div>
              )}

            {queuedJobs.length >= 1 && (
              <div className="mt-1.5 rounded-xl border border-white/[0.07] bg-[#09090B] overflow-hidden">
                <div className="px-3 py-1.5 flex items-center justify-between gap-2 bg-[#11141E]">
                  <button
                    type="button"
                    onClick={() => setQueueExpanded((v) => !v)}
                    className="flex items-center gap-1.5 text-[13px] font-semibold text-slate-200 hover:text-white"
                  >
                    {queueExpanded ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
                    <Clock className="w-3.5 h-3.5 text-[#D4D4D8]" />
                    Очередь ({queuedJobs.length})
                  </button>
                  <button
                    type="button"
                    disabled={queueBusy}
                    onClick={async () => {
                      if (!window.confirm("Убрать все ожидающие проекты из очереди? Текущая обработка продолжится.")) return;
                      setQueueBusy(true);
                      try {
                        await onClearQueue();
                      } finally {
                        setQueueBusy(false);
                      }
                    }}
                    className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-[#18181B] hover:bg-[#222226] border border-white/[0.07] text-[12.5px] font-medium text-[#E57373] transition"
                  >
                    <Trash2 className="w-3 h-3" />
                    Очистить очередь
                  </button>
                </div>
                {queueExpanded && (
                  <div className="divide-y divide-[#1A1F2E] max-h-36 overflow-y-auto">
                    {queuedJobs.map((q) => (
                      <div key={q.id} className="px-3 py-1.5 flex items-center justify-between gap-2 text-[13px]">
                        <div className="min-w-0 flex items-center gap-2">
                          <span className="font-mono text-[#D4D4D8] shrink-0">#{q.queue_position}</span>
                          <span className="text-slate-300 truncate" title={q.title}>
                            {q.title}
                          </span>
                        </div>
                        <div className="flex items-center gap-1 shrink-0">
                          <button
                            type="button"
                            disabled={queueBusy}
                            onClick={async () => {
                              setQueueBusy(true);
                              try {
                                await onPrioritizeProject(q.id, true);
                              } finally {
                                setQueueBusy(false);
                              }
                            }}
                            title="Запустить сейчас (поставит текущую задачу на паузу)"
                            aria-label="Запустить сейчас"
                            className="p-1.5 rounded bg-[#18181B] hover:bg-[#222226] text-[#D4D4D8]"
                          >
                            <Zap className="w-3.5 h-3.5" />
                          </button>
                          {q.queue_position > 1 && (
                            <button
                              type="button"
                              disabled={queueBusy}
                              onClick={async () => {
                                setQueueBusy(true);
                                try {
                                  await onPrioritizeProject(q.id, false);
                                } finally {
                                  setQueueBusy(false);
                                }
                              }}
                              title="В начало очереди"
                              aria-label="В начало очереди"
                              className="p-1.5 rounded bg-[#18181B] hover:bg-[#222226] text-slate-300"
                            >
                              <ArrowUpToLine className="w-3.5 h-3.5" />
                            </button>
                          )}
                          <button
                            type="button"
                            disabled={queueBusy}
                            onClick={async () => {
                              setQueueBusy(true);
                              try {
                                await onCancelQueuedJob(q.id);
                              } finally {
                                setQueueBusy(false);
                              }
                            }}
                            title="Отменить"
                            aria-label="Отменить задачу в очереди"
                            className="p-1.5 rounded bg-[#18181B] hover:bg-[#222226] text-[#E57373]"
                          >
                            <X className="w-3.5 h-3.5" />
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>
        )}
      </div>

      {/* Clips Grid */}
      <div className="flex-1 overflow-y-auto p-4 space-y-3">
        {clips.some((c) => c.status === "ready") && (
          <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 rounded-xl bg-[#111113] border border-white/[0.07]">
            <div className="flex items-center gap-2 text-[13px]">
              <button
                type="button"
                onClick={onSelectUnpublishedBatch}
                className="px-2.5 py-1 rounded-lg bg-[#1A1E2B] hover:bg-[#23283A] border border-[#2B3248] text-slate-200 transition"
              >
                Выбрать все невыложенные
              </button>
              {selectedBatchIds.length > 0 && (
                <button
                  type="button"
                  onClick={onClearBatchSelect}
                  className="px-2.5 py-1 rounded-lg bg-[#1A1E2B] hover:bg-[#23283A] border border-[#2B3248] text-slate-400 hover:text-slate-200 transition"
                >
                  Снять выбор ({selectedBatchIds.length})
                </button>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={onOpenSendToBot}
                className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-sky-600 hover:bg-sky-500 text-[13px] font-semibold text-white transition"
                title="Сохранить проект в «📂 Мои проекты» Telegram-бота и отправить готовые клипы"
              >
                <Send className="w-3.5 h-3.5" />
                Отправить в бота
              </button>
              <button
                type="button"
                onClick={onOpenBatchReels}
                className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-white/[0.06] hover:bg-white/[0.1] text-[13px] font-semibold text-white transition"
                title="Запланировать пакетную автозагрузку выбранных или всех готовых клипов в Instagram Reels"
              >
                <CalendarClock className="w-3.5 h-3.5" />
                {selectedBatchIds.length > 0
                  ? `Автозагрузка в Reels (${selectedBatchIds.length})`
                  : "Автозагрузка в Reels"}
              </button>
            </div>
          </div>
        )}
        {clips.length === 0 ? (
          <div className="h-full flex flex-col items-center justify-center text-center text-slate-500 space-y-2">
            <div className="w-12 h-12 rounded-2xl bg-[#111113] border border-white/[0.07] flex items-center justify-center text-[#F4F4F5]">
              <Play className="w-5 h-5" />
            </div>
            <p className="text-sm font-medium text-slate-300">Здесь появятся клипы</p>
            <p className="text-[13px] max-w-md text-slate-400">
              Вставьте ссылку или выберите видеофайл сверху, затем нажмите «Настроить (5 шагов)» и запустите
              нарезку. Готовые клипы можно смотреть, редактировать и отправлять в бота.
            </p>
          </div>
        ) : (
          <div className="grid gap-3 [grid-template-columns:repeat(auto-fill,minmax(min(100%,320px),1fr))]">
            {clips.map((clip) => {
              const selected = clip.id === selectedClipId;
              const batchChecked = selectedBatchIds.includes(clip.id);
              const { score, reason } = momentInfo(project, clip);
              return (
                <div
                  key={clip.id}
                  onClick={() => onSelectClip(clip)}
                  className={`group rounded-xl border bg-[#111113] overflow-hidden cursor-pointer transition ${
                    selected
                      ? "border-white/[0.16] ring-1 ring-white/25"
                      : "border-white/[0.07] hover:border-slate-600"
                  }`}
                >
                  <div
                    onClick={(e) => {
                      if (clip.status === "ready" && onWatchClip) {
                        e.stopPropagation();
                        onWatchClip(clip);
                      }
                    }}
                    className="relative aspect-video bg-[#09090B] overflow-hidden"
                  >
                    {clip.thumb_path ? (
                      <img
                        src={`/api/media/thumb/${clip.id}?v=${encodeURIComponent(clip.updated_at || clip.mp4_path)}`}
                        alt={clip.title}
                        className="w-full h-full object-cover"
                      />
                    ) : (
                      <div className="w-full h-full flex items-center justify-center text-[13px] text-slate-500">
                        {clip.status === "rendering"
                          ? projectStopped
                            ? "Остановлено"
                            : "Рендер FFmpeg…"
                          : clip.status === "queued"
                          ? projectStopped
                            ? "Не запущено"
                            : "В очереди…"
                          : "Ожидание…"}
                      </div>
                    )}

                    {clip.status === "ready" && onWatchClip && (
                      <div className="absolute inset-0 bg-black/0 group-hover:bg-black/40 flex items-center justify-center opacity-0 group-hover:opacity-100 transition-opacity pointer-events-none">
                        <div className="w-11 h-11 rounded-full bg-black/75 border border-white/30 flex items-center justify-center text-white">
                          <Play className="w-5 h-5 fill-current ml-0.5" />
                        </div>
                      </div>
                    )}

                    <div className="absolute top-2 left-2 flex items-center gap-1.5">
                      <span className="px-1.5 py-0.5 rounded bg-black/70 text-[13px] font-semibold text-white">
                        #{clip.index_num + 1}
                      </span>
                      {score != null && (
                        <span
                          title="Оценка отбора по шкале от 0 до 100"
                          aria-label={`Оценка отбора ${score} из 100`}
                          className="px-1.5 py-0.5 rounded bg-[#FAFAFA] text-[13px] font-bold text-[#09090B] flex items-center gap-0.5 shadow-sm"
                        >
                          <Flame className="w-3 h-3" /> {score}/100
                        </span>
                      )}
                    </div>

                    {clip.status === "ready" && (
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          onToggleBatchSelect(clip.id);
                        }}
                        title="Выбрать клип для автозагрузки в Reels"
                        className={`absolute top-2 right-2 w-6 h-6 rounded-md border flex items-center justify-center transition ${
                          batchChecked
                            ? "bg-[#FAFAFA] border-white text-[#09090B]"
                            : "bg-black/65 border-white/25 text-transparent hover:border-white/70"
                        }`}
                      >
                        <Check className="w-3.5 h-3.5" />
                      </button>
                    )}

                    <span className="absolute bottom-2 right-2 px-1.5 py-0.5 rounded bg-black/75 text-[13px] text-slate-200">
                      {Number.isFinite(Number(clip.duration_sec)) ? Number(clip.duration_sec).toFixed(1) : "0.0"} с
                    </span>
                  </div>

                  <div className="p-2.5 space-y-2">
                    <div className="text-[13px] font-medium text-slate-100 line-clamp-2 min-h-[2rem]">
                      {clip.title || `Клип #${clip.index_num + 1}`}
                    </div>
                    {reason && (
                      <div className="truncate text-xs text-[#A7ACB5]" title={reason}>
                        {reason}
                      </div>
                    )}

                    <div className="flex items-center justify-between text-[13px] text-slate-400">
                      <span
                        className={
                          clip.status === "ready"
                            ? "text-[#D4D4D8]"
                            : clip.status === "error"
                            ? "text-[#E57373]"
                            : "text-[#F4F4F5]"
                        }
                      >
                        {clip.status === "ready"
                          ? "Готов"
                          : clip.status === "error"
                          ? "Ошибка"
                          : clip.status === "queued"
                          ? "В очереди"
                          : "Рендер…"}
                      </span>
                      {clip.banner_window && (
                        <span className="flex items-center gap-1 text-[#F4F4F5]">
                          <Volume2 className="w-3 h-3" />
                          {clip.banner_window[0].toFixed(1)}–{clip.banner_window[1].toFixed(1)} с
                        </span>
                      )}
                      {clip.published && clip.published.length > 0 && (() => {
                        const last = clip.published[clip.published.length - 1];
                        const dt = last.scheduled_at ? new Date(last.scheduled_at) : null;
                        const pad = (n: number) => String(n).padStart(2, "0");
                        const timeTag =
                          dt && !Number.isNaN(dt.getTime())
                            ? `${pad(dt.getDate())}.${pad(dt.getMonth() + 1)} ${pad(dt.getHours())}:${pad(dt.getMinutes())}`
                            : "";
                        return (
                          <span
                            className="text-[12.5px] px-1.5 py-0.5 rounded bg-[#18181B] text-[#D4D4D8] border border-white/[0.12]"
                            title={`${last.platforms.join(", ")}${dt ? ` · ${dt.toLocaleString()}` : ""}`}
                          >
                            {last.scheduled_at ? `Reels · ${timeTag}` : "Reels"}
                          </span>
                        );
                      })()}
                    </div>

                    {clip.error_text && (
                      <div className="text-[13px] text-[#E57373] truncate" title={clip.error_text}>
                        {clip.error_text}
                      </div>
                    )}

                    {projectStopped && (clip.status === "rendering" || clip.status === "queued") && !clip.error_text && (
                      <div className="text-[13px] text-[#D4D4D8]">Остановлено вместе с задачей</div>
                    )}

                    <div className="flex items-center gap-1.5 pt-1" onClick={(e) => e.stopPropagation()}>
                      {(clip.status === "rendering" || clip.status === "queued") && !projectStopped ? (
                        onCancelClipRerender && (
                          <button
                            type="button"
                            onClick={() => onCancelClipRerender(clip.id)}
                            className="flex-1 py-1.5 px-2 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.07] text-[13px] font-medium text-[#D4D4D8] hover:text-[#E57373] flex items-center justify-center gap-1 transition"
                            title="Отменить перерендер"
                          >
                            <Square className="w-3 h-3 fill-current" />
                            Отменить
                          </button>
                        )
                      ) : (
                        <>
                          {clip.status === "ready" && onWatchClip && (
                            <button
                              type="button"
                              onClick={() => onWatchClip(clip)}
                              className="py-1.5 px-2.5 rounded-lg bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-[13px] font-medium flex items-center justify-center gap-1 transition shrink-0"
                              title="Показать готовый клип"
                            >
                              <Play className="w-3 h-3 fill-current" />
                              Смотреть
                            </button>
                          )}
                          <button
                            type="button"
                            onClick={() => onEditClip(clip)}
                            className="flex-1 min-w-[78px] py-1.5 px-2 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.16] text-[13px] font-medium text-[#F4F4F5] flex items-center justify-center gap-1 transition"
                            title="Подрезать клип, поправить слова и оформление"
                          >
                            <Pencil className="w-3 h-3" />
                            Изменить
                          </button>
                        </>
                      )}
                      <button
                        type="button"
                        disabled={!projectStopped && (clip.status === "rendering" || clip.status === "queued")}
                        onClick={() => onRerenderClip(clip.id)}
                        className="py-1.5 px-2 rounded-lg bg-[#1C2130] hover:bg-[#222226] border border-white/[0.07] text-[13px] text-slate-200 flex items-center justify-center gap-1 disabled:opacity-40 transition"
                        title="Перерендерить с текущими настройками"
                      >
                        <RefreshCw className={`w-3 h-3 ${clip.status === "rendering" ? "animate-spin" : ""}`} />
                      </button>
                      <button
                        type="button"
                        disabled={!clip.mp4_path}
                        onClick={() => onRevealClip(clip)}
                        className="py-1.5 px-2 rounded-lg bg-[#1C2130] hover:bg-[#252C40] border border-white/[0.07] text-[13px] text-slate-200 disabled:opacity-40"
                        title="Показать в папке"
                      >
                        <FolderOpen className="w-3.5 h-3.5" />
                      </button>
                      <button
                        type="button"
                        disabled={!zernioOk || clip.status !== "ready"}
                        onClick={() => onPublishClip(clip)}
                        className="py-1.5 px-2 rounded-lg bg-[#1C2130] hover:bg-[#18181B] border border-white/[0.07] text-[13px] text-slate-200 disabled:opacity-35"
                        title={
                          zernioOk
                            ? "Опубликовать или отложить в Instagram Reels"
                            : "Zernio не настроен (добавьте ключ в Настройках)"
                        }
                      >
                        <Send className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>

    </main>
  );
};
