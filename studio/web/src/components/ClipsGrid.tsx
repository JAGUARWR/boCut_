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
  KeyRound,
  Loader2,
  Pencil,
  Play,
  RefreshCw,
  RotateCcw,
  Send,
  Square,
  Terminal,
  Trash2,
  Volume2,
  X,
  Zap,
} from "lucide-react";
import { api, isYoutubeAuthError } from "../api";
import type { AssetsInfo, AudioTrackInfo, BatchRerenderStatus, Clip, Project, QueuedJobSummary, StudioConfig } from "../types";
import { HelpTip } from "./HelpTip";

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
  onYoutubeLoggedIn?: () => void;
  errorMsg: string;
  batchRerender?: BatchRerenderStatus | null;
  assets?: AssetsInfo | null;
  onBatchRerender?: (projectId: string, clipIds: string[] | null, overrides: Partial<StudioConfig>) => Promise<void>;
  onCancelBatchRerender?: (projectId: string) => Promise<void>;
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
  onYoutubeLoggedIn,
  errorMsg,
  batchRerender,
  assets,
  onBatchRerender,
  onCancelBatchRerender,
}) => {
  const isActive =
    project?.status === "queued" ||
    project?.status === "running" ||
    project?.status === "downloading" ||
    project?.status === "transcribing" ||
    project?.status === "rendering";
  const isMovies = config.source_mode === "movies";
  const isMovieParts = isMovies && (config.movie_split_mode || "parts") === "parts";
  const canResume =
    project?.status === "error" ||
    project?.status === "failed" ||
    project?.status === "cancelled" ||
    project?.status === "interrupted";
  const isQueued = project?.status === "queued";
  const stageIdx = project && !isQueued ? activeStageIndex(project.stage, project.status) : -1;
  const displayPct = project ? (isQueued && !project.blocking_job ? 0 : Math.round((project.progress || 0) * 100)) : 0;
  const [showLogs, setShowLogs] = useState(false);
  const [queueExpanded, setQueueExpanded] = useState(true);
  const [queueBusy, setQueueBusy] = useState(false);
  const [reportCopied, setReportCopied] = useState(false);
  const [ytAuthBusy, setYtAuthBusy] = useState(false);
  const [ytAuthErr, setYtAuthErr] = useState("");
  const [renaming, setRenaming] = useState(false);
  const [renameVal, setRenameVal] = useState("");
  const [rerenderModalOpen, setRerenderModalOpen] = useState(false);
  const [rrCfg, setRrCfg] = useState<Partial<StudioConfig>>({});
  const [rrSubmitting, setRrSubmitting] = useState(false);
  const [lowSpeedWarning, setLowSpeedWarning] = useState(false);
  const lowSpeedSinceRef = useRef<number | null>(null);
  const logBoxRef = useRef<HTMLDivElement | null>(null);
  const needYtAuth = project?.status === "error" && isYoutubeAuthError(project.error_text);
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

  const handleYoutubeLoginRetry = async () => {
    setYtAuthBusy(true);
    setYtAuthErr("");
    try {
      const res = await api.youtubeLogin();
      if (!res.logged_in) {
        setYtAuthErr(res.error || "Вход в YouTube не завершён — авторизуйтесь в окне перед закрытием.");
        return;
      }
      onYoutubeLoggedIn?.();
      if (project && canResume) {
        onResumeProject(false);
      } else {
        onStartProject();
      }
    } catch (e) {
      setYtAuthErr((e as Error).message);
    } finally {
      setYtAuthBusy(false);
    }
  };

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
    window.setTimeout(() => setReportCopied(false), 2500);
  };

  useEffect(() => {
    if (showLogs && logBoxRef.current) {
      logBoxRef.current.scrollTop = logBoxRef.current.scrollHeight;
    }
  }, [logs, showLogs]);

  return (
    <main className="flex-1 min-w-0 flex flex-col h-full bg-[#0D0F14]">
      {/* Top Launch Bar */}
      <div className="p-3.5 border-b border-[#232838] bg-[#13161F] space-y-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex items-center gap-1.5">
            <div className="inline-flex bg-[#0D0F14] p-1 rounded-xl border border-[#232838]">
              {[
                { id: "video" as const, label: "Видео / YouTube" },
                { id: "stream_vod" as const, label: "Стрим (VOD)" },
                { id: "movies" as const, label: "🎬 Фильмы" },
              ].map((m) => (
                <button
                  key={m.id}
                  type="button"
                  onClick={() => onConfigChange({ source_mode: m.id })}
                  className={`px-2.5 py-1 rounded-lg text-xs font-medium transition ${
                    config.source_mode === m.id
                      ? "bg-violet-600 text-white"
                      : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {m.label}
                </button>
              ))}
            </div>
            <HelpTip title="Режим загрузки источника">
              <p><strong>Видео / YouTube:</strong> скачивает ролик целиком и нарезает из него клипы.</p>
              <p><strong>Стрим (VOD):</strong> экономит место и время — качает только звук для поиска моментов, а видео дорезает кусками.</p>
              <p><strong>🎬 Фильмы:</strong> только локальный файл без копирования, выбор аудиодорожки дубляжа, автообрезка чёрных полос и разбивка на «Часть 1..N».</p>
            </HelpTip>
          </div>

          {isMovies ? (
            <div className="inline-flex items-center gap-1.5 bg-[#0D0F14] p-1 rounded-xl border border-[#232838]">
              {[
                { id: "parts" as const, label: "По порядку (Часть 1..N)" },
                { id: "highlights" as const, label: "Лучшие моменты" },
              ].map((sm) => (
                <button
                  key={sm.id}
                  type="button"
                  onClick={() => onConfigChange({ movie_split_mode: sm.id })}
                  className={`px-2.5 py-1 rounded-lg text-xs font-medium transition ${
                    (config.movie_split_mode || "parts") === sm.id
                      ? "bg-fuchsia-600 text-white"
                      : "text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {sm.label}
                </button>
              ))}
            </div>
          ) : null}

          {(!isMovies || !isMovieParts) && (
            <>
              <div className="inline-flex items-center gap-1.5">
                <select
                  value={config.mode}
                  onChange={(e) => onConfigChange({ mode: e.target.value as StudioConfig["mode"] })}
                  className="bg-[#0D0F14] border border-[#232838] rounded-xl px-2.5 py-1.5 text-xs text-slate-200"
                >
                  <option value="local">Автопоиск (без ИИ)</option>
                  <option value="ai">Умный поиск ИИ</option>
                  <option value="loudness">По паузам в речи</option>
                  {!isMovies && <option value="duration">Ровными кусками</option>}
                </select>
                <HelpTip title="Режимы нарезки">
                  <p><strong>Автопоиск (без ИИ):</strong> локально находит самые яркие моменты по речи и эмоциям без API-ключей.</p>
                  <p><strong>Умный поиск ИИ:</strong> отбирает лучшие истории, шутки и хуки через Qwen API.</p>
                  <p><strong>По паузам в речи:</strong> режет по естественным паузам, не обрывая фразы на полуслове.</p>
                  {!isMovies && <p><strong>Ровными кусками:</strong> нарезает всё видео подряд на одинаковые отрезки.</p>}
                </HelpTip>
              </div>

              <div className="flex items-center gap-1.5 bg-[#0D0F14] border border-[#232838] rounded-xl px-2.5 py-1">
                <span className="text-[11px] text-slate-400">
                  {config.mode === "duration" || config.mode === "loudness" ? "Сек:" : "Клипов:"}
                </span>
                <input
                  type="number"
                  min={1}
                  max={config.mode === "duration" || config.mode === "loudness" ? 180 : 200}
                  value={config.mode === "duration" || config.mode === "loudness" ? config.clip_len : config.ai_count}
                  onChange={(e) => {
                    const v = Math.max(1, Number(e.target.value) || 1);
                    if (config.mode === "duration" || config.mode === "loudness") {
                      onConfigChange({ clip_len: v });
                    } else {
                      onConfigChange({ ai_count: Math.min(200, v) });
                    }
                  }}
                  className="w-12 bg-transparent text-xs text-slate-100 focus:outline-none text-center"
                />
              </div>
            </>
          )}

          {isMovieParts && (
            <div className="flex flex-wrap items-center gap-2">
              <div className="flex items-center gap-1.5 bg-[#0D0F14] border border-[#232838] rounded-xl px-2.5 py-1">
                <span className="text-[11px] text-slate-400">Часть (сек):</span>
                <input
                  type="number"
                  min={45}
                  max={180}
                  value={config.movie_part_len ?? 75}
                  onChange={(e) =>
                    onConfigChange({
                      movie_part_len: Math.max(45, Math.min(180, Number(e.target.value) || 75)),
                    })
                  }
                  className="w-12 bg-transparent text-xs text-slate-100 focus:outline-none text-center"
                />
              </div>
              <div className="flex items-center gap-1.5 bg-[#0D0F14] border border-[#232838] rounded-xl px-2.5 py-1">
                <span className="text-[11px] text-slate-400">С мин:</span>
                <input
                  type="number"
                  min={0}
                  max={600}
                  value={config.movie_start_min ?? 0}
                  onChange={(e) =>
                    onConfigChange({
                      movie_start_min: Math.max(0, Number(e.target.value) || 0),
                    })
                  }
                  className="w-11 bg-transparent text-xs text-slate-100 focus:outline-none text-center"
                />
              </div>
              <div className="flex items-center gap-1.5 bg-[#0D0F14] border border-[#232838] rounded-xl px-2.5 py-1">
                <span className="text-[11px] text-slate-400">С части №:</span>
                <input
                  type="number"
                  min={1}
                  max={999}
                  value={config.movie_start_part ?? 1}
                  onChange={(e) =>
                    onConfigChange({
                      movie_start_part: Math.max(1, Number(e.target.value) || 1),
                    })
                  }
                  className="w-11 bg-transparent text-xs text-slate-100 focus:outline-none text-center"
                />
              </div>
              <label className="inline-flex items-center gap-1.5 text-xs text-slate-200 cursor-pointer bg-[#0D0F14] border border-[#232838] rounded-xl px-2.5 py-1">
                <input
                  type="checkbox"
                  checked={config.movie_part_badge !== false}
                  onChange={(e) => onConfigChange({ movie_part_badge: e.target.checked })}
                  className="rounded border-[#232838] bg-[#0D0F14]"
                />
                Подпись «Часть N» сверху
              </label>
            </div>
          )}
        </div>

        {isMovies ? (
          <div className="space-y-2">
            <div className="flex items-center gap-2">
              <div
                onDragOver={(e) => e.preventDefault()}
                onDrop={(e) => {
                  e.preventDefault();
                  const f = e.dataTransfer.files?.[0] as (File & { path?: string }) | undefined;
                  if (f?.path) {
                    onSourceChange(f.path);
                  } else if (f) {
                    onPickFile();
                  }
                }}
                onClick={onPickFile}
                className="flex-1 cursor-pointer rounded-xl border border-dashed border-[#343B52] hover:border-violet-500 bg-[#0D0F14] px-3 py-2 flex items-center justify-between gap-2 transition"
              >
                <div className="min-w-0 flex items-center gap-2">
                  <FolderUp className="w-4 h-4 text-violet-400 shrink-0" />
                  <span className={`text-xs truncate ${source ? "text-slate-100 font-medium" : "text-slate-400"}`}>
                    {source ? source : "Нажмите или перетащите фильм (.mp4, .mkv, .avi, .mov) — без копирования"}
                  </span>
                </div>
                <span className="px-2 py-0.5 rounded-md bg-[#191D28] text-[11px] text-slate-300 shrink-0">
                  Выбрать файл
                </span>
              </div>

              {isActive ? (
                <button
                  type="button"
                  onClick={onCancelProject}
                  className="px-4 py-2 rounded-xl bg-red-700 hover:bg-red-600 text-xs font-semibold text-white flex items-center gap-1.5 transition"
                >
                  <Square className="w-3.5 h-3.5 fill-current" />
                  Отмена
                </button>
              ) : (
                <button
                  type="button"
                  onClick={onStartProject}
                  className="px-4 py-2 rounded-xl bg-violet-600 hover:bg-violet-500 text-xs font-semibold text-white flex items-center gap-1.5 shadow-lg shadow-violet-950/50 transition"
                >
                  <Play className="w-3.5 h-3.5 fill-current" />
                  Начать нарезку
                </button>
              )}
            </div>

            {(audioTracksLoading || audioTracks.length > 0) && (
              <div className="flex flex-wrap items-center gap-2 text-xs">
                <span className="text-[11px] text-slate-400 shrink-0">Аудиодорожка:</span>
                {audioTracksLoading ? (
                  <span className="text-[11px] text-slate-400 inline-flex items-center gap-1">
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
                    className="flex-1 max-w-md bg-[#0D0F14] border border-[#232838] rounded-lg px-2.5 py-1 text-xs text-slate-200"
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
          </div>
        ) : (
          <div className="flex items-center gap-2">
            <input
              type="text"
              value={source}
              onChange={(e) => onSourceChange(e.target.value)}
              placeholder="Вставьте ссылку YouTube / Twitch или выберите локальный видеофайл…"
              className="flex-1 bg-[#0D0F14] border border-[#232838] focus:border-violet-500 rounded-xl px-3 py-2 text-xs text-slate-100 placeholder:text-slate-500 focus:outline-none"
            />
            <button
              type="button"
              onClick={onPickFile}
              className="px-3 py-2 rounded-xl bg-[#191D28] hover:bg-[#222836] border border-[#232838] text-xs font-medium text-slate-200 flex items-center gap-1.5 transition"
            >
              <FolderUp className="w-3.5 h-3.5 text-violet-400" />
              Файл
            </button>

            {isActive && source.trim() && project && source.trim() !== project.source_url_or_path && (
              <button
                type="button"
                onClick={onStartProject}
                className="px-3.5 py-2 rounded-xl bg-violet-600 hover:bg-violet-500 text-xs font-semibold text-white flex items-center gap-1.5 shadow-lg shadow-violet-950/50 transition"
                title="Добавить новую ссылку в очередь"
              >
                <Play className="w-3.5 h-3.5 fill-current" />
                В очередь
              </button>
            )}

            {isActive ? (
              <button
                type="button"
                onClick={onCancelProject}
                className="px-4 py-2 rounded-xl bg-red-700 hover:bg-red-600 text-xs font-semibold text-white flex items-center gap-1.5 transition"
              >
                <Square className="w-3.5 h-3.5 fill-current" />
                Отмена
              </button>
            ) : (
              <button
                type="button"
                onClick={onStartProject}
                className="px-4 py-2 rounded-xl bg-violet-600 hover:bg-violet-500 text-xs font-semibold text-white flex items-center gap-1.5 shadow-lg shadow-violet-950/50 transition"
              >
                <Play className="w-3.5 h-3.5 fill-current" />
                Начать нарезку
              </button>
            )}
          </div>
        )}

        {errorMsg && (
          <div className="text-xs text-red-400 bg-red-950/30 border border-red-900/40 rounded-lg px-3 py-1.5 flex items-center justify-between gap-2">
            <span className="break-words">{errorMsg}</span>
            <button
              type="button"
              onClick={() => void handleCopyErrorReport()}
              className="shrink-0 inline-flex items-center gap-1 px-2 py-0.5 rounded bg-red-900/40 hover:bg-red-800/50 border border-red-700/50 text-[11px] text-red-100"
            >
              <ClipboardCopy className="w-3 h-3" />
              {reportCopied ? "Отчёт скопирован" : "Скопировать отчёт об ошибке"}
            </button>
          </div>
        )}

        {/* 4-Stage Bar */}
        {project && (
          <div className="space-y-1.5 pt-1">
            <div className="flex items-center justify-between gap-2 text-xs">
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
                    className="flex-1 min-w-0 bg-[#0D0F14] border border-violet-500 rounded-lg px-2 py-1 text-xs text-white focus:outline-none"
                  />
                  <button type="submit" className="p-1 rounded-md bg-emerald-600 text-white" title="Сохранить">
                    <Check className="w-3.5 h-3.5" />
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setRenaming(false);
                      setRenameVal(project.title);
                    }}
                    className="p-1 rounded-md bg-[#1C2130] text-slate-300"
                    title="Отмена"
                  >
                    <X className="w-3.5 h-3.5" />
                  </button>
                </form>
              ) : (
                <div className="flex items-center gap-1.5 min-w-0 flex-1">
                  <span
                    className="font-semibold text-white truncate"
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
                    className="p-1 rounded-md text-slate-400 hover:text-white hover:bg-[#1C2130] shrink-0"
                    title="Переименовать проект"
                  >
                    <Pencil className="w-3 h-3" />
                  </button>
                </div>
              )}
              {(project.output_dir || clips.length > 0) && (
                <button
                  type="button"
                  onClick={() => onOpenProjectFolder(project.id)}
                  className="text-[11px] text-slate-400 hover:text-slate-200 inline-flex items-center gap-1 shrink-0"
                  title={project.output_dir ? `Открыть папку с клипами: ${project.output_dir}` : "Открыть папку с клипами"}
                >
                  <FolderOpen className="w-3.5 h-3.5" />
                  Папка
                </button>
              )}
              {clips.length > 0 && onBatchRerender && (
                <button
                  type="button"
                  disabled={
                    batchRerender?.project_id === project.id &&
                    (batchRerender.status === "running" || batchRerender.status === "restoring")
                  }
                  onClick={() => {
                    setRrCfg({
                      crop_mode: project.config?.crop_mode ?? config.crop_mode,
                      sub_style: project.config?.sub_style ?? config.sub_style,
                      sub_accent: project.config?.sub_accent ?? config.sub_accent,
                      sub_caps: project.config?.sub_caps ?? config.sub_caps,
                      banner_file: project.config?.banner_file ?? config.banner_file,
                      banner_mode: project.config?.banner_mode ?? config.banner_mode,
                      retention_preset: project.config?.retention_preset ?? config.retention_preset,
                    });
                    setRerenderModalOpen(true);
                  }}
                  className="text-[11px] px-2 py-1 rounded-lg bg-violet-600/20 hover:bg-violet-600/35 border border-violet-500/40 text-violet-200 inline-flex items-center gap-1 shrink-0 disabled:opacity-45"
                  title="Перерендерить клипы с новыми настройками"
                >
                  <RefreshCw className="w-3 h-3" />
                  {selectedBatchIds.length > 0
                    ? `Перерендерить выбранные (${selectedBatchIds.length})`
                    : "Перерендерить все"}
                </button>
              )}
            </div>
            {batchRerender && batchRerender.project_id === project.id && (
              <div className="rounded-lg bg-[#0D0F14] border border-[#232838] px-3 py-2 space-y-1.5">
                <div className="flex items-center justify-between gap-2 text-[11px]">
                  <span className="text-slate-200 font-medium truncate">
                    {batchRerender.stage} ({batchRerender.done}/{batchRerender.total})
                  </span>
                  {(batchRerender.status === "running" || batchRerender.status === "restoring") &&
                    onCancelBatchRerender && (
                      <button
                        type="button"
                        onClick={() => onCancelBatchRerender(project.id)}
                        className="px-2 py-0.5 rounded bg-red-950/50 hover:bg-red-900/60 border border-red-800/40 text-red-200 text-[10px] font-medium shrink-0"
                      >
                        Отменить
                      </button>
                    )}
                </div>
                <div className="h-1.5 rounded-full bg-[#1C2130] overflow-hidden">
                  <div
                    className={`h-full transition-all duration-300 ${
                      batchRerender.status === "error"
                        ? "bg-red-500"
                        : batchRerender.status === "done"
                        ? "bg-emerald-500"
                        : "bg-violet-500"
                    }`}
                    style={{ width: `${Math.round((batchRerender.progress || 0) * 100)}%` }}
                  />
                </div>
              </div>
            )}
            <div className="grid grid-cols-4 gap-1.5">
              {STAGES.map((label, i) => {
                const done = project.status === "ready" || stageIdx > i;
                const active = !isQueued && isActive && stageIdx === i;
                return (
                  <div
                    key={label}
                    className={`text-center py-1 rounded-lg text-[11px] font-medium border transition ${
                      done
                        ? "bg-emerald-500/15 border-emerald-500/40 text-emerald-300"
                        : active
                        ? "bg-violet-600/25 border-violet-500 text-violet-200"
                        : "bg-[#0D0F14] border-[#232838] text-slate-500"
                    }`}
                  >
                    {i + 1}. {label}
                  </div>
                );
              })}
            </div>
            <div className="space-y-1">
              <div className="flex items-center gap-2.5">
                <div className="flex-1 h-1.5 bg-[#0D0F14] rounded-full overflow-hidden border border-[#232838]">
                  <div
                    className={`h-full transition-all duration-300 ${
                      project.status === "error" || project.status === "failed"
                        ? "bg-red-500"
                        : project.status === "ready"
                        ? "bg-emerald-500"
                        : isQueued
                        ? "bg-amber-500/60"
                        : "bg-violet-500"
                    }`}
                    style={{ width: `${displayPct}%` }}
                  />
                </div>
                <span className="text-[11px] font-mono text-slate-300 tabular-nums shrink-0">
                  Общий: {displayPct}%
                </span>
                {!isQueued && isActive && (dlMetrics.speed || dlMetrics.eta || dlMetrics.pct !== null || project.stage) && (
                  <span
                    className="text-[11px] text-slate-400 truncate max-w-[260px]"
                    title={project.stage}
                  >
                    {stageIdx === 0 && (dlMetrics.pct !== null || dlMetrics.speed || dlMetrics.eta)
                      ? [
                          dlMetrics.pct !== null ? `Скачивание файла: ${dlMetrics.pct}%` : "Скачивание файла",
                          dlMetrics.speed,
                          dlMetrics.eta ? `ETA ${dlMetrics.eta}` : null,
                        ].filter(Boolean).join(" · ")
                      : project.stage}
                  </span>
                )}
                <button
                  type="button"
                  onClick={() => setShowLogs((v) => !v)}
                  className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[10px] font-medium border transition shrink-0 ${
                    showLogs
                      ? "bg-violet-600/20 border-violet-500/60 text-violet-200"
                      : "bg-[#0D0F14] border-[#232838] text-slate-400 hover:text-slate-200"
                  }`}
                  title="Показать подробный журнал процесса"
                >
                  <Terminal className="w-3 h-3" />
                  Лог{logs.length > 0 ? ` (${logs.length})` : ""}
                </button>
              </div>
              {lowSpeedWarning && isActive && !isQueued && stageIdx === 0 && (
                <div className="text-[11px] text-amber-300 bg-amber-950/35 border border-amber-600/40 rounded-lg px-2.5 py-1">
                  Низкая скорость сети (обычно из-за VPN или провайдера). Попробуйте сменить сервер VPN.
                </div>
              )}
              {project.status === "queued" && (
                <div className="mt-1.5 rounded-xl border border-amber-500/40 bg-amber-950/25 px-3 py-2.5 space-y-2">
                  <div className="text-xs text-amber-200 leading-snug">
                    {(() => {
                      const pos = Math.max(1, project.queue_position ?? 1);
                      const tot = Math.max(pos, project.queue_total ?? 1);
                      const blk = project.blocking_job;
                      if (blk) {
                        const blkPct = Math.round((blk.progress || 0) * 100);
                        return `⏳ В очереди (#${pos} из ${tot}) — сейчас обрабатывается: «${blk.title}» (${blkPct}%)`;
                      }
                      return `⏳ В очереди (#${pos} из ${tot}) — запуск начнётся автоматически`;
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
                        className="px-3 py-1.5 rounded-lg bg-amber-500 hover:bg-amber-400 disabled:opacity-50 text-[#0D0F14] font-semibold text-xs inline-flex items-center gap-1 transition"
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
                        className="px-2.5 py-1.5 rounded-lg bg-[#1A1E2B] hover:bg-[#23283A] border border-[#2B3248] text-xs font-medium text-slate-200 inline-flex items-center gap-1 transition"
                      >
                        <ArrowUpToLine className="w-3.5 h-3.5" />
                        В начало очереди
                      </button>
                    )}
                    <button
                      type="button"
                      disabled={queueBusy}
                      onClick={onCancelProject}
                      className="px-2.5 py-1.5 rounded-lg bg-red-950/60 hover:bg-red-900/70 border border-red-700/50 text-xs font-medium text-red-200 inline-flex items-center gap-1 transition"
                    >
                      <X className="w-3.5 h-3.5" />
                      Отменить
                    </button>
                  </div>
                </div>
              )}

              {needYtAuth ? (
                <div className="rounded-xl border border-amber-500/40 bg-amber-950/25 p-3 flex flex-wrap items-center justify-between gap-3">
                  <div className="text-xs text-amber-200 leading-snug max-w-xl">
                    YouTube запросил проверку на бота. Войдите один раз — дальше приложение будет подтягивать всё само.
                    {ytAuthErr && <div className="text-red-300 mt-1">{ytAuthErr}</div>}
                  </div>
                  <button
                    type="button"
                    disabled={ytAuthBusy}
                    onClick={handleYoutubeLoginRetry}
                    className="shrink-0 px-4 py-2 rounded-xl bg-amber-500 hover:bg-amber-400 disabled:opacity-50 text-[#0D0F14] font-semibold text-xs flex items-center gap-1.5 transition"
                  >
                    {ytAuthBusy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <KeyRound className="w-3.5 h-3.5" />}
                    {ytAuthBusy ? "Открываем окно входа…" : "🔑 Войти в YouTube"}
                  </button>
                </div>
              ) : (
                <div
                  className={`text-[11px] break-words leading-snug font-mono ${
                    project.status === "error" ? "text-red-300" : "text-slate-300"
                  }`}
                  title={project.error_text || project.stage || project.status}
                >
                  {project.error_text || project.stage || project.status}
                </div>
              )}
              {(project.status === "error" || project.status === "failed") && (
                <div className="pt-1">
                  <button
                    type="button"
                    onClick={() => void handleCopyErrorReport()}
                    className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-red-950/50 hover:bg-red-900/60 border border-red-700/50 text-[11px] font-medium text-red-200 transition"
                  >
                    <ClipboardCopy className="w-3.5 h-3.5" />
                    {reportCopied ? "Отчёт скопирован ✓" : "Скопировать отчёт об ошибке"}
                  </button>
                </div>
              )}
              {canResume && (
                <div className="flex flex-wrap items-center gap-2 pt-1">
                  <button
                    type="button"
                    onClick={() => onResumeProject(false)}
                    className="px-3.5 py-1.5 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-xs font-semibold text-white flex items-center gap-1.5 transition"
                  >
                    <Play className="w-3.5 h-3.5 fill-current" />
                    Продолжить с места остановки
                  </button>
                  <button
                    type="button"
                    onClick={() => onResumeProject(true)}
                    className="px-3 py-1.5 rounded-xl bg-[#1A1E2B] hover:bg-[#23283A] border border-[#2B3248] text-xs font-medium text-slate-200 flex items-center gap-1.5 transition"
                  >
                    <RotateCcw className="w-3.5 h-3.5" />
                    Начать сначала
                  </button>
                </div>
              )}
              {showLogs && (
                <div
                  ref={logBoxRef}
                  className="mt-1 max-h-28 overflow-y-auto rounded-lg bg-[#0D0F14] border border-[#232838] px-2.5 py-1.5 font-mono text-[10px] leading-relaxed text-slate-400 space-y-0.5"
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
            </div>

            {queuedJobs.length >= 1 && (
              <div className="mt-1.5 rounded-xl border border-[#232838] bg-[#0D0F14] overflow-hidden">
                <div className="px-3 py-1.5 flex items-center justify-between gap-2 bg-[#11141E]">
                  <button
                    type="button"
                    onClick={() => setQueueExpanded((v) => !v)}
                    className="flex items-center gap-1.5 text-[11px] font-semibold text-slate-200 hover:text-white"
                  >
                    {queueExpanded ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
                    <Clock className="w-3.5 h-3.5 text-amber-400" />
                    Очередь ({queuedJobs.length})
                  </button>
                  <button
                    type="button"
                    disabled={queueBusy}
                    onClick={async () => {
                      setQueueBusy(true);
                      try {
                        await onClearQueue();
                      } finally {
                        setQueueBusy(false);
                      }
                    }}
                    className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-red-950/40 hover:bg-red-900/50 border border-red-800/40 text-[10px] font-medium text-red-300 transition"
                  >
                    <Trash2 className="w-3 h-3" />
                    Очистить очередь
                  </button>
                </div>
                {queueExpanded && (
                  <div className="divide-y divide-[#1A1F2E] max-h-36 overflow-y-auto">
                    {queuedJobs.map((q) => (
                      <div key={q.id} className="px-3 py-1.5 flex items-center justify-between gap-2 text-[11px]">
                        <div className="min-w-0 flex items-center gap-2">
                          <span className="font-mono text-amber-400 shrink-0">#{q.queue_position}</span>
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
                            title="⚡ Запустить сейчас (поставит текущую задачу на паузу)"
                            className="px-1.5 py-0.5 rounded bg-amber-500/20 hover:bg-amber-500/35 text-amber-300 text-[10px] font-semibold"
                          >
                            ⚡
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
                              title="⏫ В начало очереди"
                              className="px-1.5 py-0.5 rounded bg-[#1A1E2B] hover:bg-[#252B3D] text-slate-300 text-[10px]"
                            >
                              ⏫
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
                            title="✕ Отменить"
                            className="px-1.5 py-0.5 rounded bg-red-950/50 hover:bg-red-900/60 text-red-300 text-[10px]"
                          >
                            ✕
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
          <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 rounded-xl bg-[#13161F] border border-[#232838]">
            <div className="flex items-center gap-2 text-xs">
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
                className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-sky-600 hover:bg-sky-500 text-xs font-semibold text-white transition"
                title="Сохранить проект в «📂 Мои проекты» Telegram-бота и отправить готовые клипы"
              >
                <Send className="w-3.5 h-3.5" />
                📤 Отправить в бота
              </button>
              <button
                type="button"
                onClick={onOpenBatchReels}
                className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-fuchsia-600 hover:bg-fuchsia-500 text-xs font-semibold text-white transition"
                title="Запланировать пакетную автозагрузку выбранных или всех готовых клипов в Instagram Reels"
              >
                <CalendarClock className="w-3.5 h-3.5" />
                {selectedBatchIds.length > 0
                  ? `📸 Автозагрузка в Reels (${selectedBatchIds.length})`
                  : "📸 Автозагрузка в Reels"}
              </button>
            </div>
          </div>
        )}
        {clips.length === 0 ? (
          <div className="h-full flex flex-col items-center justify-center text-center text-slate-500 space-y-2">
            <div className="w-12 h-12 rounded-2xl bg-[#151821] border border-[#232838] flex items-center justify-center text-violet-400">
              <Play className="w-5 h-5" />
            </div>
            <p className="text-sm font-medium text-slate-300">Нет активных клипов</p>
            <p className="text-xs max-w-md text-slate-500">
              Выберите видеофайл или ссылку сверху и нажмите «Начать нарезку», либо настройте слои и запустите 5-секундный тест-рендер справа.
            </p>
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-3">
            {clips.map((clip) => {
              const selected = clip.id === selectedClipId;
              const batchChecked = selectedBatchIds.includes(clip.id);
              const scorePct =
                clip.virality_score != null ? Math.min(99, Math.max(10, Math.round(clip.virality_score * 10))) : null;
              return (
                <div
                  key={clip.id}
                  onClick={() => onSelectClip(clip)}
                  className={`group rounded-xl border bg-[#151821] overflow-hidden cursor-pointer transition ${
                    selected
                      ? "border-violet-500 ring-1 ring-violet-500/40"
                      : "border-[#232838] hover:border-slate-600"
                  }`}
                >
                  <div className="relative aspect-video bg-[#0D0F14] overflow-hidden">
                    {clip.thumb_path ? (
                      <img
                        src={`/api/media/thumb/${clip.id}?v=${encodeURIComponent(clip.updated_at || clip.mp4_path)}`}
                        alt={clip.title}
                        className="w-full h-full object-cover"
                      />
                    ) : (
                      <div className="w-full h-full flex items-center justify-center text-xs text-slate-500">
                        {clip.status === "rendering" ? "Рендер FFmpeg…" : "Ожидание…"}
                      </div>
                    )}

                    <div className="absolute top-2 left-2 flex items-center gap-1.5">
                      <span className="px-1.5 py-0.5 rounded bg-black/70 text-[11px] font-semibold text-white">
                        #{clip.index_num + 1}
                      </span>
                      {scorePct != null && (
                        <span className="px-1.5 py-0.5 rounded bg-amber-500/90 text-[11px] font-bold text-black flex items-center gap-0.5">
                          <Flame className="w-3 h-3" /> {scorePct}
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
                            ? "bg-fuchsia-600 border-fuchsia-400 text-white"
                            : "bg-black/65 border-white/25 text-transparent hover:border-white/70"
                        }`}
                      >
                        <Check className="w-3.5 h-3.5" />
                      </button>
                    )}

                    <span className="absolute bottom-2 right-2 px-1.5 py-0.5 rounded bg-black/75 text-[11px] text-slate-200">
                      {clip.duration_sec.toFixed(1)} с
                    </span>
                  </div>

                  <div className="p-2.5 space-y-2">
                    <div className="text-xs font-medium text-slate-100 line-clamp-2 min-h-[2rem]">
                      {clip.title || `Клип #${clip.index_num + 1}`}
                    </div>

                    <div className="flex items-center justify-between text-[11px] text-slate-400">
                      <span
                        className={
                          clip.status === "ready"
                            ? "text-emerald-400"
                            : clip.status === "error"
                            ? "text-red-400"
                            : "text-violet-400"
                        }
                      >
                        {clip.status === "ready"
                          ? "Готов"
                          : clip.status === "error"
                          ? "Ошибка"
                          : "Рендер…"}
                      </span>
                      {clip.banner_window && (
                        <span className="flex items-center gap-1 text-violet-300">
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
                            className="text-[10px] px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-300 border border-emerald-500/30"
                            title={`${last.platforms.join(", ")}${dt ? ` · ${dt.toLocaleString()}` : ""}`}
                          >
                            {last.scheduled_at ? `🗓 Reels · ${timeTag}` : "✅ Reels"}
                          </span>
                        );
                      })()}
                    </div>

                    {clip.error_text && (
                      <div className="text-[11px] text-red-400 truncate" title={clip.error_text}>
                        {clip.error_text}
                      </div>
                    )}

                    <div className="flex items-center gap-1.5 pt-1" onClick={(e) => e.stopPropagation()}>
                      <button
                        type="button"
                        disabled={clip.status === "rendering"}
                        onClick={() => onEditClip(clip)}
                        className="flex-1 py-1.5 px-2 rounded-lg bg-violet-600/20 hover:bg-violet-600/35 border border-violet-500/40 text-[11px] font-medium text-violet-100 flex items-center justify-center gap-1 disabled:opacity-40 transition"
                        title="Подрезать таймлайн, поправить слова и запикать мат"
                      >
                        <Pencil className="w-3 h-3" />
                        Изменить
                      </button>
                      <button
                        type="button"
                        disabled={clip.status === "rendering"}
                        onClick={() => onRerenderClip(clip.id)}
                        className="py-1.5 px-2 rounded-lg bg-[#1C2130] hover:bg-violet-600/25 border border-[#232838] text-[11px] text-slate-200 flex items-center justify-center gap-1 disabled:opacity-40 transition"
                        title="Перерендерить с текущими настройками"
                      >
                        <RefreshCw className={`w-3 h-3 ${clip.status === "rendering" ? "animate-spin" : ""}`} />
                      </button>
                      <button
                        type="button"
                        disabled={!clip.mp4_path}
                        onClick={() => onRevealClip(clip)}
                        className="py-1.5 px-2 rounded-lg bg-[#1C2130] hover:bg-[#252C40] border border-[#232838] text-[11px] text-slate-200 disabled:opacity-40"
                        title="Показать в папке"
                      >
                        <FolderOpen className="w-3.5 h-3.5" />
                      </button>
                      <button
                        type="button"
                        disabled={!zernioOk || clip.status !== "ready"}
                        onClick={() => onPublishClip(clip)}
                        className="py-1.5 px-2 rounded-lg bg-[#1C2130] hover:bg-emerald-600/25 border border-[#232838] text-[11px] text-slate-200 disabled:opacity-35"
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

      {rerenderModalOpen && project && onBatchRerender && (
        <div
          className="fixed inset-0 z-50 bg-black/70 flex items-center justify-center p-4"
          onClick={() => setRerenderModalOpen(false)}
        >
          <div
            className="w-full max-w-md rounded-2xl bg-[#151821] border border-[#232838] p-4 space-y-3 shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold text-white">
                {selectedBatchIds.length > 0
                  ? `Перерендерить выбранные (${selectedBatchIds.length})`
                  : `Перерендерить все клипы (${clips.length})`}
              </h3>
              <button
                type="button"
                onClick={() => setRerenderModalOpen(false)}
                className="p-1 text-slate-400 hover:text-white"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="grid grid-cols-2 gap-2.5 text-xs">
              <div>
                <label className="block text-[11px] text-slate-400 mb-1">Кроп</label>
                <select
                  value={rrCfg.crop_mode || "blur"}
                  onChange={(e) => setRrCfg((p) => ({ ...p, crop_mode: e.target.value as StudioConfig["crop_mode"] }))}
                  className="w-full bg-[#0D0F14] border border-[#232838] rounded-lg px-2 py-1.5 text-slate-100"
                >
                  <option value="blur">Размытый фон</option>
                  <option value="center">Центр 9:16</option>
                  <option value="auto">Авто (лица)</option>
                  <option value="split">Сплит (вебка)</option>
                </select>
              </div>
              <div>
                <label className="block text-[11px] text-slate-400 mb-1">Залипалка</label>
                <select
                  value={rrCfg.retention_preset || ""}
                  onChange={(e) => setRrCfg((p) => ({ ...p, retention_preset: e.target.value }))}
                  className="w-full bg-[#0D0F14] border border-[#232838] rounded-lg px-2 py-1.5 text-slate-100"
                >
                  <option value="">Без залипалки</option>
                  {(assets?.retention_presets || []).map((rp) => (
                    <option key={rp.id} value={rp.id}>
                      {rp.name}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="block text-[11px] text-slate-400 mb-1">Субтитры</label>
                <select
                  value={rrCfg.sub_style || "Выкл"}
                  onChange={(e) => {
                    setRrCfg((p) => ({ ...p, sub_style: e.target.value as StudioConfig["sub_style"] }));
                  }}
                  className="w-full bg-[#0D0F14] border border-[#232838] rounded-lg px-2 py-1.5 text-slate-100"
                >
                  <option value="Выкл">Выкл</option>
                  <option value="Караоке">Караоке</option>
                  <option value="Фразы">Фразы</option>
                </select>
              </div>
              <div>
                <label className="block text-[11px] text-slate-400 mb-1">Баннер</label>
                <select
                  value={rrCfg.banner_file || ""}
                  onChange={(e) => setRrCfg((p) => ({ ...p, banner_file: e.target.value }))}
                  className="w-full bg-[#0D0F14] border border-[#232838] rounded-lg px-2 py-1.5 text-slate-100"
                >
                  <option value="">Без баннера</option>
                  {(assets?.banners || []).map((b) => (
                    <option key={b.name} value={b.name}>
                      {b.name}
                    </option>
                  ))}
                </select>
              </div>
            </div>
            <div className="flex items-center justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => setRerenderModalOpen(false)}
                className="px-3 py-1.5 rounded-lg bg-[#1C2130] text-xs text-slate-300"
              >
                Отмена
              </button>
              <button
                type="button"
                disabled={rrSubmitting}
                onClick={async () => {
                  setRrSubmitting(true);
                  try {
                    await onBatchRerender(
                      project.id,
                      selectedBatchIds.length > 0 ? selectedBatchIds : null,
                      rrCfg
                    );
                    setRerenderModalOpen(false);
                  } finally {
                    setRrSubmitting(false);
                  }
                }}
                className="px-4 py-1.5 rounded-lg bg-violet-600 hover:bg-violet-500 text-xs font-semibold text-white disabled:opacity-50"
              >
                {rrSubmitting ? "Запуск…" : "Запустить перерендер"}
              </button>
            </div>
          </div>
        </div>
      )}
    </main>
  );
};
