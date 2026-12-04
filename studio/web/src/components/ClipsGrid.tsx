import React, { useEffect, useRef, useState } from "react";
import {
  CalendarClock,
  Check,
  Flame,
  FolderOpen,
  FolderUp,
  KeyRound,
  Loader2,
  Pencil,
  Play,
  RefreshCw,
  Send,
  Square,
  Terminal,
  Volume2,
} from "lucide-react";
import { api, isYoutubeAuthError } from "../api";
import type { Clip, Project, StudioConfig } from "../types";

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
  onRerenderClip: (clipId: string) => void;
  onEditClip: (clip: Clip) => void;
  onRevealClip: (mp4Path: string) => void;
  onPublishClip: (clip: Clip) => void;
  selectedBatchIds: string[];
  onToggleBatchSelect: (clipId: string) => void;
  onSelectUnpublishedBatch: () => void;
  onClearBatchSelect: () => void;
  onOpenBatchReels: () => void;
  zernioOk: boolean;
  onYoutubeLoggedIn?: () => void;
  errorMsg: string;
}

const STAGES = ["Загрузка", "Речь", "Моменты", "Рендер"];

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
  onRerenderClip,
  onEditClip,
  onRevealClip,
  onPublishClip,
  selectedBatchIds,
  onToggleBatchSelect,
  onSelectUnpublishedBatch,
  onClearBatchSelect,
  onOpenBatchReels,
  zernioOk,
  onYoutubeLoggedIn,
  errorMsg,
}) => {
  const isActive = project?.status === "queued" || project?.status === "running";
  const stageIdx = project ? activeStageIndex(project.stage, project.status) : -1;
  const pct = project ? Math.round((project.progress || 0) * 100) : 0;
  const [showLogs, setShowLogs] = useState(false);
  const [ytAuthBusy, setYtAuthBusy] = useState(false);
  const [ytAuthErr, setYtAuthErr] = useState("");
  const logBoxRef = useRef<HTMLDivElement | null>(null);
  const needYtAuth = project?.status === "error" && isYoutubeAuthError(project.error_text);

  const handleYoutubeLoginRetry = async () => {
    setYtAuthBusy(true);
    setYtAuthErr("");
    try {
      await api.youtubeLogin();
      onYoutubeLoggedIn?.();
      onStartProject();
    } catch (e) {
      setYtAuthErr((e as Error).message);
    } finally {
      setYtAuthBusy(false);
    }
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
          <div className="inline-flex bg-[#0D0F14] p-1 rounded-xl border border-[#232838]">
            {[
              { id: "video" as const, label: "Видео / YouTube" },
              { id: "stream_vod" as const, label: "Стрим (VOD)" },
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

          <select
            value={config.mode}
            onChange={(e) => onConfigChange({ mode: e.target.value as StudioConfig["mode"] })}
            className="bg-[#0D0F14] border border-[#232838] rounded-xl px-2.5 py-1.5 text-xs text-slate-200"
          >
            <option value="local">Локальный скоринг</option>
            <option value="ai">ИИ-хайлайты (Qwen)</option>
            <option value="loudness">По паузам громкости</option>
            <option value="duration">По длительности</option>
          </select>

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
        </div>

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

        {errorMsg && (
          <div className="text-xs text-red-400 bg-red-950/30 border border-red-900/40 rounded-lg px-3 py-1.5">
            {errorMsg}
          </div>
        )}

        {/* 4-Stage Bar */}
        {project && (
          <div className="space-y-1.5 pt-1">
            <div className="grid grid-cols-4 gap-1.5">
              {STAGES.map((label, i) => {
                const done = project.status === "ready" || stageIdx > i;
                const active = isActive && stageIdx === i;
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
                      project.status === "error"
                        ? "bg-red-500"
                        : project.status === "ready"
                        ? "bg-emerald-500"
                        : "bg-violet-500"
                    }`}
                    style={{ width: `${pct}%` }}
                  />
                </div>
                <span className="text-[11px] font-mono text-slate-300 tabular-nums shrink-0">
                  {pct}%
                </span>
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
                    🔑 Войти в YouTube
                  </button>
                </div>
              ) : (
                <div
                  className="text-[11px] text-slate-300 break-words leading-snug font-mono"
                  title={project.error_text || project.stage || project.status}
                >
                  {project.error_text || project.stage || project.status}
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
                        src={`/api/media/thumb/${clip.id}?v=${encodeURIComponent(clip.mp4_path)}`}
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
                        onClick={() => onRevealClip(clip.mp4_path)}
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
    </main>
  );
};
