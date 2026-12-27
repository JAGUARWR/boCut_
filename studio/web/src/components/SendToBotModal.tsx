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
    <div className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4">
      <div ref={dialogRef} role="dialog" aria-modal="true" aria-label="Отправка в Telegram" className="w-full max-w-2xl rounded-2xl bg-bg1 border border-line-strong shadow-none overflow-hidden flex flex-col max-h-[calc(var(--ui-vh)-32px)] modal-surface">
        <div className="px-5 py-4 border-b border-line flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div className="w-8 h-8 rounded-lg bg-accent/15 border border-accent/40 flex items-center justify-center text-accent">
              <Send className="w-4 h-4" />
            </div>
            <div>
              <h3 className="text-sm font-semibold text-text">Отправить проект в Telegram-бота</h3>
              <p className="text-[13px] text-text2">
                Клипы появятся в разделе «Мои проекты» бота. Файлы больше 49 МБ будут сжаты.
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Закрыть"
            className="p-1.5 rounded-lg text-text2 hover:text-text hover:bg-raised"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-5 overflow-y-auto space-y-4">
          {error && (
            <div className="rounded-xl bg-card border border-danger/30 px-3.5 py-2.5 text-[13px] text-danger flex items-center justify-between gap-2">
              <span>{error}</span>
              {(error.includes("TG_BOT_TOKEN") || error.includes("TG_ALLOWED_USER_IDS")) && (
                <button
                  type="button"
                  onClick={onOpenSettings}
                  className="shrink-0 inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-danger/20 hover:bg-danger/30 text-text"
                >
                  <Settings className="w-3 h-3" />
                  Настройки
                </button>
              )}
            </div>
          )}

          <div>
            <label className="block text-[13px] font-medium text-text2 mb-1.5">
              Название проекта в каталоге бота
            </label>
            <input
              type="text"
              value={projectName}
              disabled={Boolean(job)}
              onChange={(e) => setProjectName(e.target.value)}
              placeholder="Например: Evelone — Лучшие моменты стрима"
              className="w-full px-3 py-2 rounded-xl bg-bg0 border border-line text-[13px] text-text focus:outline-none focus:border-accent disabled:opacity-60"
            />
          </div>

          <div>
            <label className="block text-[13px] font-medium text-text2 mb-1.5">
              Шаблон хештегов и описания (добавится к каждому клипу)
            </label>
            <textarea
              rows={2}
              value={hashtagsTemplate}
              disabled={Boolean(job)}
              onChange={(e) => setHashtagsTemplate(e.target.value)}
              placeholder="#shorts #reels #нарезка"
              className="w-full px-3 py-2 rounded-xl bg-bg0 border border-line text-[13px] text-text focus:outline-none focus:border-accent disabled:opacity-60"
            />
          </div>

          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-[13px] font-medium text-text2">
                Готовые клипы ({selectedIds.length} из {readyClips.length})
              </span>
              {!job && (
                <div className="flex items-center gap-2 text-[13px]">
                  <button
                    type="button"
                    onClick={() => setSelectedIds(readyClips.map((c) => c.id))}
                    className="text-accent hover:text-accent"
                  >
                    Выбрать все
                  </button>
                  <span className="text-text3">·</span>
                  <button
                    type="button"
                    onClick={() => setSelectedIds([])}
                    className="text-text2 hover:text-text"
                  >
                    Снять все
                  </button>
                </div>
              )}
            </div>
            <div className="max-h-52 overflow-y-auto rounded-xl border border-line bg-bg0 divide-y divide-card">
              {readyClips.length === 0 ? (
                <div className="p-4 text-center text-[13px] text-text3">
                  В проекте пока нет готовых MP4-клипов.
                </div>
              ) : (
                readyClips.map((clip) => {
                  const checked = selectedIds.includes(clip.id);
                  const jobItem = job?.items.find((x) => x.clip_id === clip.id);
                  return (
                    <label
                      key={clip.id}
                      className="flex items-center justify-between gap-3 px-3 py-2 text-[13px] hover:bg-surface-1 cursor-pointer"
                    >
                      <span className="flex items-center gap-2.5 min-w-0">
                        <input
                          type="checkbox"
                          checked={checked}
                          disabled={Boolean(job)}
                          onChange={() => toggleClip(clip.id)}
                          className="accent-accent rounded"
                        />
                        <span className="text-text3 font-mono text-[13px] shrink-0">
                          #{clip.index_num + 1}
                        </span>
                        <span className="text-text truncate">{clip.title}</span>
                      </span>
                      <span className="shrink-0 text-[13px]">
                        {jobItem ? (
                          jobItem.status === "sent" ? (
                            <span className="text-text2">Отправлен</span>
                          ) : jobItem.status === "uploading" ? (
                            <span className="text-accent inline-flex items-center gap-1">
                              <Loader2 className="w-3 h-3 animate-spin" /> Загрузка…
                            </span>
                          ) : jobItem.status === "error" ? (
                            <span className="text-danger" title={jobItem.error}>
                              Ошибка
                            </span>
                          ) : (
                            <span className="text-text3">В очереди</span>
                          )
                        ) : (
                          <span className="text-text3 tabular-nums">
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
            <div className="rounded-xl bg-bg0 border border-line p-3.5 space-y-2">
              <div className="flex items-center justify-between text-[13px]">
                <span className="font-medium text-text flex items-center gap-1.5">
                  {job.status === "done" && <CheckCircle2 className="w-4 h-4 text-text2" />}
                  {job.status === "running" && <Loader2 className="w-4 h-4 text-accent animate-spin" />}
                  {job.status === "done"
                    ? `Отправлено в Telegram ${job.done}/${job.total} (${job.tag})`
                    : job.status === "cancelled"
                    ? "Отправка остановлена"
                    : job.status === "error"
                    ? `Ошибка отправки: ${job.error || "проверьте лог"}`
                    : `Отправка в Telegram (${job.done}/${job.total})…`}
                </span>
                <span className="font-mono text-text2">{pct}%</span>
              </div>
              <div className="h-1.5 rounded-full bg-card overflow-hidden">
                <div
                  className={`h-full transition-colors duration-300 ${
 job.status === "error"
 ? "bg-danger"
 : job.status === "done"
 ? "bg-success"
 : "bg-accent"
 }`}
                  style={{ width: `${pct}%` }}
                />
              </div>
            </div>
          )}
        </div>

        <div className="px-5 py-3.5 border-t border-line flex items-center justify-end gap-2 bg-bg1">
          {isRunning ? (
            <button
              type="button"
              onClick={handleCancel}
              className="px-4 py-2 rounded-xl bg-danger/80 hover:bg-danger text-[13px] font-semibold text-text inline-flex items-center gap-1.5"
            >
              <StopCircle className="w-3.5 h-3.5" />
              Остановить
            </button>
          ) : (
            <button
              type="button"
              onClick={onClose}
              className="px-4 py-2 rounded-xl bg-card hover:bg-raised text-[13px] font-medium text-text2"
            >
              {job ? "Закрыть" : "Отмена"}
            </button>
          )}
          {!job && (
            <button
              type="button"
              disabled={starting || selectedIds.length === 0}
              onClick={handleStart}
              className="px-4 py-2 rounded-xl bg-cta hover:bg-cta-hover disabled:opacity-45 text-[13px] font-semibold text-cta-ink inline-flex items-center gap-1.5 transition"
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
