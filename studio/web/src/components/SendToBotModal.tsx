import { useDialog } from "../hooks/useDialog";
import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  CheckCircle2,
  Loader2,
  Send,
  Settings,
  StopCircle,
  X,
} from "lucide-react";
import { api } from "../api";
import type { BotExportJob, Clip, Project } from "../types";

interface Props {
  open: boolean;
  project: Project | null;
  clips: Clip[];
  initialSelectedIds: string[];
  onClose: () => void;
  onOpenSettings: () => void;
  onCompleted: (summary: string) => void;
}

export const SendToBotModal: React.FC<Props> = ({
  open,
  project,
  clips,
  initialSelectedIds,
  onClose,
  onOpenSettings,
  onCompleted,
}) => {
  const readyClips = useMemo(
    () => clips.filter((c) => c.status === "ready" && Boolean(c.mp4_path)),
    [clips]
  );

  const [projectName, setProjectName] = useState("");
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [hashtagsTemplate, setHashtagsTemplate] = useState("#shorts #reels #clips");
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState("");
  const [job, setJob] = useState<BotExportJob | null>(null);
  const pollRef = useRef<number | null>(null);

  useEffect(() => {
    if (!open) return;
    setProjectName(project?.title || "Новый проект");
    const validInitial = initialSelectedIds.filter((id) =>
      readyClips.some((c) => c.id === id)
    );
    setSelectedIds(
      validInitial.length > 0 ? validInitial : readyClips.map((c) => c.id)
    );
    setError("");
    setJob(null);
    setStarting(false);
  }, [open, project?.id]);

  useEffect(() => {
    if (!open || !job || job.status !== "running") return;
    let pending = false;
    const timer = window.setInterval(async () => {
      if (pending || document.hidden) return;
      pending = true;
      try {
        const res = await api.botExportStatus(job.job_id);
        if (pollRef.current !== timer) return;
        setJob(res.job);
        if (res.job.status !== "running") {
          window.clearInterval(timer);
          if (res.job.status === "done") {
            onCompleted(
              `В Telegram отправлено клипов: ${res.job.done}/${res.job.total} (${res.job.tag})`
            );
          }
        }
      } catch {
        // retry on next tick
      } finally {
        pending = false;
      }
    }, 1000);
    pollRef.current = timer;
    return () => { window.clearInterval(timer); pollRef.current = null; };
  }, [open, job?.job_id, job?.status]);

  const dialogRef = useDialog(open && Boolean(project), () => { if (!starting) onClose(); });
  if (!open || !project) return null;

  const isRunning = job?.status === "running";

  const toggleClip = (id: string) => {
    setSelectedIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]
    );
  };

  const handleStart = async () => {
    if (selectedIds.length === 0) {
      setError("Выберите хотя бы один готовый клип.");
      return;
    }
    setStarting(true);
    setError("");
    try {
      const res = await api.exportProjectToBot({
        project_id: project.id,
        project_name: projectName.trim() || project.title,
        clip_ids: selectedIds,
        hashtags_template: hashtagsTemplate,
      });
      setJob(res.job);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setStarting(false);
    }
  };

  const handleCancel = async () => {
    if (!job) return;
    try {
      const res = await api.cancelBotExport(job.job_id);
      setJob(res.job);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  const pct = job && job.total > 0 ? Math.round(((job.done + job.failed) / job.total) * 100) : 0;

  return (
    <div className="fixed inset-0 z-50 bg-black/75  flex items-center justify-center p-4">
      <div ref={dialogRef} role="dialog" aria-modal="true" aria-label="Отправка в Telegram" className="w-full max-w-2xl rounded-2xl bg-[#141722] border border-[#2A3044] shadow-2xl overflow-hidden flex flex-col max-h-[calc(var(--ui-vh)-32px)]">
        <div className="px-5 py-4 border-b border-white/[0.07] flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div className="w-8 h-8 rounded-lg bg-sky-500/15 border border-sky-500/40 flex items-center justify-center text-sky-400">
              <Send className="w-4 h-4" />
            </div>
            <div>
              <h3 className="text-sm font-semibold text-white">Отправить проект в Telegram-бота</h3>
              <p className="text-[13px] text-slate-400">
                Клипы появятся в разделе «Мои проекты» бота. Файлы больше 49 МБ будут сжаты.
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Закрыть"
            className="p-1.5 rounded-lg text-slate-400 hover:text-white hover:bg-[#1D2232]"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-5 overflow-y-auto space-y-4">
          {error && (
            <div className="rounded-xl bg-[#18181B] border border-[#E57373]/30 px-3.5 py-2.5 text-[13px] text-[#E57373] flex items-center justify-between gap-2">
              <span>{error}</span>
              {(error.includes("TG_BOT_TOKEN") || error.includes("TG_ALLOWED_USER_IDS")) && (
                <button
                  type="button"
                  onClick={onOpenSettings}
                  className="shrink-0 inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-red-500/20 hover:bg-red-500/30 text-white"
                >
                  <Settings className="w-3 h-3" />
                  Настройки
                </button>
              )}
            </div>
          )}

          <div>
            <label className="block text-[13px] font-medium text-slate-300 mb-1.5">
              Название проекта в каталоге бота
            </label>
            <input
              type="text"
              value={projectName}
              disabled={Boolean(job)}
              onChange={(e) => setProjectName(e.target.value)}
              placeholder="Например: Evelone — Лучшие моменты стрима"
              className="w-full px-3 py-2 rounded-xl bg-[#09090B] border border-white/[0.07] text-[13px] text-white focus:outline-none focus:border-sky-500 disabled:opacity-60"
            />
          </div>

          <div>
            <label className="block text-[13px] font-medium text-slate-300 mb-1.5">
              Шаблон хештегов и описания (добавится к каждому клипу)
            </label>
            <textarea
              rows={2}
              value={hashtagsTemplate}
              disabled={Boolean(job)}
              onChange={(e) => setHashtagsTemplate(e.target.value)}
              placeholder="#shorts #reels #нарезка"
              className="w-full px-3 py-2 rounded-xl bg-[#09090B] border border-white/[0.07] text-[13px] text-white focus:outline-none focus:border-sky-500 disabled:opacity-60"
            />
          </div>

          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-[13px] font-medium text-slate-300">
                Готовые клипы ({selectedIds.length} из {readyClips.length})
              </span>
              {!job && (
                <div className="flex items-center gap-2 text-[13px]">
                  <button
                    type="button"
                    onClick={() => setSelectedIds(readyClips.map((c) => c.id))}
                    className="text-sky-400 hover:text-sky-300"
                  >
                    Выбрать все
                  </button>
                  <span className="text-slate-600">·</span>
                  <button
                    type="button"
                    onClick={() => setSelectedIds([])}
                    className="text-slate-400 hover:text-slate-200"
                  >
                    Снять все
                  </button>
                </div>
              )}
            </div>
            <div className="max-h-52 overflow-y-auto rounded-xl border border-white/[0.07] bg-[#09090B] divide-y divide-[#1A1F2E]">
              {readyClips.length === 0 ? (
                <div className="p-4 text-center text-[13px] text-slate-500">
                  В проекте пока нет готовых MP4-клипов.
                </div>
              ) : (
                readyClips.map((clip) => {
                  const checked = selectedIds.includes(clip.id);
                  const jobItem = job?.items.find((x) => x.clip_id === clip.id);
                  return (
                    <label
                      key={clip.id}
                      className="flex items-center justify-between gap-3 px-3 py-2 text-[13px] hover:bg-[#151A26] cursor-pointer"
                    >
                      <span className="flex items-center gap-2.5 min-w-0">
                        <input
                          type="checkbox"
                          checked={checked}
                          disabled={Boolean(job)}
                          onChange={() => toggleClip(clip.id)}
                          className="accent-sky-500 rounded"
                        />
                        <span className="text-slate-500 font-mono text-[13px] shrink-0">
                          #{clip.index_num + 1}
                        </span>
                        <span className="text-slate-200 truncate">{clip.title}</span>
                      </span>
                      <span className="shrink-0 text-[13px]">
                        {jobItem ? (
                          jobItem.status === "sent" ? (
                            <span className="text-[#D4D4D8]">✓ Отправлен</span>
                          ) : jobItem.status === "uploading" ? (
                            <span className="text-sky-400 inline-flex items-center gap-1">
                              <Loader2 className="w-3 h-3 animate-spin" /> Загрузка…
                            </span>
                          ) : jobItem.status === "error" ? (
                            <span className="text-[#E57373]" title={jobItem.error}>
                              Ошибка
                            </span>
                          ) : (
                            <span className="text-slate-500">В очереди</span>
                          )
                        ) : (
                          <span className="text-slate-500 tabular-nums">
                            {clip.duration_sec.toFixed(0)}с
                          </span>
                        )}
                      </span>
                    </label>
                  );
                })
              )}
            </div>
          </div>

          {job && (
            <div className="rounded-xl bg-[#09090B] border border-white/[0.07] p-3.5 space-y-2">
              <div className="flex items-center justify-between text-[13px]">
                <span className="font-medium text-white flex items-center gap-1.5">
                  {job.status === "done" && <CheckCircle2 className="w-4 h-4 text-[#D4D4D8]" />}
                  {job.status === "running" && <Loader2 className="w-4 h-4 text-sky-400 animate-spin" />}
                  {job.status === "done"
                    ? `Отправлено в Telegram ${job.done}/${job.total} (${job.tag})`
                    : job.status === "cancelled"
                    ? "Отправка остановлена"
                    : job.status === "error"
                    ? `Ошибка отправки: ${job.error || "проверьте лог"}`
                    : `Отправка в Telegram (${job.done}/${job.total})…`}
                </span>
                <span className="font-mono text-slate-400">{pct}%</span>
              </div>
              <div className="h-1.5 rounded-full bg-[#191E2B] overflow-hidden">
                <div
                  className={`h-full transition-all duration-300 ${
                    job.status === "error"
                      ? "bg-red-500"
                      : job.status === "done"
                      ? "bg-emerald-500"
                      : "bg-sky-500"
                  }`}
                  style={{ width: `${pct}%` }}
                />
              </div>
            </div>
          )}
        </div>

        <div className="px-5 py-3.5 border-t border-white/[0.07] flex items-center justify-end gap-2 bg-[#11131B]">
          {isRunning ? (
            <button
              type="button"
              onClick={handleCancel}
              className="px-4 py-2 rounded-xl bg-red-600/80 hover:bg-red-500 text-[13px] font-semibold text-white inline-flex items-center gap-1.5"
            >
              <StopCircle className="w-3.5 h-3.5" />
              Остановить
            </button>
          ) : (
            <button
              type="button"
              onClick={onClose}
              className="px-4 py-2 rounded-xl bg-[#1B2030] hover:bg-[#23283A] text-[13px] font-medium text-slate-300"
            >
              {job ? "Закрыть" : "Отмена"}
            </button>
          )}
          {!job && (
            <button
              type="button"
              disabled={starting || selectedIds.length === 0}
              onClick={handleStart}
              className="px-4 py-2 rounded-xl bg-sky-600 hover:bg-sky-500 disabled:opacity-45 text-[13px] font-semibold text-white inline-flex items-center gap-1.5 transition"
            >
              {starting ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <Send className="w-3.5 h-3.5" />
              )}
              Отправить ({selectedIds.length})
            </button>
          )}
        </div>
      </div>
    </div>
  );
};
