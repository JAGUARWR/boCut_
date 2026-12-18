import React, { useState } from "react";
import { ArrowUpToLine, Check, FolderOpen, Pencil, Play, RefreshCw, Trash2, X, Zap } from "lucide-react";
import type { Project } from "../types";

interface Props {
  projects: Project[];
  onRefresh: () => void;
  onOpenProject: (projectId: string) => void;
  onRenameProject: (projectId: string, title: string) => Promise<void>;
  onResumeProject: (projectId: string) => void;
  onPrioritizeProject: (projectId: string, forceNow: boolean) => Promise<void>;
  onCancelProject: (projectId: string) => Promise<void>;
  onDeleteProject: (projectId: string) => void;
}

const STATUS_LABEL: Record<string, string> = {
  queued: "В очереди",
  running: "В работе",
  ready: "Готов",
  cancelled: "Отменено",
  interrupted: "Прервано",
  error: "Ошибка",
  failed: "Ошибка",
};

export const ProjectsView: React.FC<Props> = ({
  projects,
  onRefresh,
  onOpenProject,
  onRenameProject,
  onResumeProject,
  onPrioritizeProject,
  onCancelProject,
  onDeleteProject,
}) => {
  const [editingId, setEditingId] = useState<string | null>(null);
  const [draftTitle, setDraftTitle] = useState("");
  const [renameErr, setRenameErr] = useState("");

  const startRename = (p: Project) => {
    setEditingId(p.id);
    setDraftTitle(p.title);
    setRenameErr("");
  };

  const commitRename = async (projectId: string) => {
    const clean = draftTitle.trim();
    if (!clean) return;
    setRenameErr("");
    try {
      await onRenameProject(projectId, clean);
      setEditingId(null);
    } catch (e) {
      setRenameErr((e as Error).message);
    }
  };

  return (
    <div className="flex-1 overflow-y-auto p-6 bg-[#09090B]">
      <div className="max-w-5xl mx-auto space-y-4">
        <div className="flex items-center justify-between">
          <div>
            <h1 className="text-lg font-bold text-white">История проектов</h1>
            <p className="text-[13px] text-slate-400">
              Откройте готовые клипы или продолжите прерванную обработку.
            </p>
          </div>
          <button
            type="button"
            onClick={onRefresh}
            className="px-3 py-1.5 rounded-xl bg-[#111113] hover:bg-[#1C2130] border border-white/[0.07] text-[13px] text-slate-200 flex items-center gap-1.5"
          >
            <RefreshCw className="w-3.5 h-3.5" />
            Обновить
          </button>
        </div>

        {renameErr && (
          <div className="text-[13px] text-[#E57373] bg-[#18181B] border border-white/[0.07] rounded-xl px-3 py-2">
            {renameErr}
          </div>
        )}

        {projects.length === 0 ? (
          <div className="rounded-2xl border border-white/[0.07] bg-[#111113] p-10 text-center text-sm text-slate-500">
            Проектов пока нет. Запустите первую нарезку во вкладке «Студия».
          </div>
        ) : (
          <div className="space-y-2.5">
            {projects.map((p) => {
              const isEditing = editingId === p.id;
              const resumable =
                p.status === "error" ||
                p.status === "failed" ||
                p.status === "cancelled" ||
                p.status === "interrupted";
              const isQueued = p.status === "queued";
              return (
                <div
                  key={p.id}
                  className="rounded-xl border border-white/[0.07] bg-[#111113] p-4 flex items-center justify-between gap-4 hover:border-slate-600 transition"
                >
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex items-center gap-2">
                      {isEditing ? (
                        <form
                          onSubmit={(e) => {
                            e.preventDefault();
                            void commitRename(p.id);
                          }}
                          className="flex items-center gap-1.5 flex-1 max-w-md"
                        >
                          <input
                            type="text"
                            value={draftTitle}
                            onChange={(e) => setDraftTitle(e.target.value)}
                            autoFocus
                            className="flex-1 bg-[#09090B] border border-white/[0.16] rounded-lg px-2 py-1 text-[13px] text-white focus:outline-none"
                          />
                          <button
                            type="submit"
                            className="p-1 rounded-md bg-[#18181B] text-white"
                            title="Сохранить название"
                          >
                            <Check className="w-3.5 h-3.5" />
                          </button>
                          <button
                            type="button"
                            onClick={() => setEditingId(null)}
                            className="p-1 rounded-md bg-[#1C2130] text-slate-300"
                            title="Отмена"
                          >
                            <X className="w-3.5 h-3.5" />
                          </button>
                        </form>
                      ) : (
                        <>
                          <span className="text-sm font-semibold text-white truncate">{p.title}</span>
                          <button
                            type="button"
                            onClick={() => startRename(p)}
                            className="p-1 rounded-md text-slate-500 hover:text-white hover:bg-[#1C2130] shrink-0"
                            title="Переименовать проект"
                          >
                            <Pencil className="w-3.5 h-3.5" />
                          </button>
                        </>
                      )}
                      <span
                        className={`text-[13px] px-2 py-0.5 rounded-full border shrink-0 ${
                          p.status === "ready"
                            ? "bg-[#18181B] border-white/[0.12] text-[#D4D4D8]"
                            : p.status === "error" || p.status === "failed"
                            ? "bg-red-500/15 border-white/[0.07] text-[#E57373]"
                            : p.status === "cancelled" || p.status === "interrupted"
                            ? "bg-[#18181B] border-white/[0.12] text-[#D4D4D8]"
                            : "bg-[#18181B] border-white/[0.16] text-[#F4F4F5]"
                        }`}
                      >
                        {isQueued && p.queue_position
                          ? `${STATUS_LABEL[p.status] || p.status} (#${p.queue_position})`
                          : STATUS_LABEL[p.status] || p.status}
                      </span>
                    </div>
                    <div className="text-[13px] text-slate-400 truncate">{p.source_url_or_path}</div>
                    {p.output_dir && (
                      <div className="text-[13px] text-slate-500 truncate" title={p.output_dir}>
                        Папка: {p.output_dir}
                      </div>
                    )}
                    <div className="text-[13px] text-slate-500 flex items-center gap-3">
                      <span>Клипов: {p.ready_count ?? 0} / {p.clip_count ?? 0}</span>
                      <span>
                        Источник:{" "}
                        {p.source_mode === "movies"
                          ? "🎬 Фильмы"
                          : p.source_mode === "stream_vod" || p.source_mode === "stream"
                          ? "Стрим (VOD)"
                          : "Видео"}
                      </span>
                      <span>{new Date(p.created_at).toLocaleString()}</span>
                    </div>
                  </div>

                  <div className="flex items-center gap-2 shrink-0 flex-wrap justify-end">
                    {isQueued && (
                      <>
                        <button
                          type="button"
                          onClick={() => void onPrioritizeProject(p.id, true)}
                          className="px-2.5 py-1.5 rounded-xl bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-[13px] font-semibold text-[#09090B] inline-flex items-center gap-1"
                          title="Поставит текущую задачу на паузу с сохранением прогресса и сразу начнёт эту"
                        >
                          <Zap className="w-3.5 h-3.5" />
                          Запустить сейчас
                        </button>
                        {(p.queue_position ?? 1) > 1 && (
                          <button
                            type="button"
                            onClick={() => void onPrioritizeProject(p.id, false)}
                            className="px-2.5 py-1.5 rounded-xl bg-[#1A1E2B] hover:bg-[#23283A] border border-[#2B3248] text-[13px] font-medium text-slate-200 inline-flex items-center gap-1"
                            title="Переместить в начало очереди"
                          >
                            <ArrowUpToLine className="w-3.5 h-3.5" />
                            В начало
                          </button>
                        )}
                        <button
                          type="button"
                          onClick={() => void onCancelProject(p.id)}
                          className="p-2 rounded-xl bg-[#18181B] hover:bg-[#222226] border border-white/[0.07] text-[#E57373]"
                          title="Убрать из очереди"
                        >
                          <X className="w-3.5 h-3.5" />
                        </button>
                      </>
                    )}
                    {resumable && (
                      <button
                        type="button"
                        onClick={() => onResumeProject(p.id)}
                        className="px-3 py-1.5 rounded-xl bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-[13px] font-medium flex items-center gap-1.5"
                        title="Продолжить с места остановки"
                      >
                        <Play className="w-3.5 h-3.5 fill-current" />
                        Продолжить
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => onOpenProject(p.id)}
                      className="px-3 py-1.5 rounded-xl bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-[13px] font-medium flex items-center gap-1.5"
                    >
                      <FolderOpen className="w-3.5 h-3.5" />
                      Открыть
                    </button>
                    <button
                      type="button"
                      onClick={async () => {
                        if (!window.confirm("Удалить проект «" + p.title + "» из истории? Его обработка остановится. Видеофайлы останутся на диске.")) return;
                        setRenameErr("");
                        try {
                          await onDeleteProject(p.id);
                        } catch (e) {
                          setRenameErr(e instanceof Error ? e.message : "Не удалось удалить проект");
                        }
                      }}
                      className="p-2 rounded-xl bg-[#09090B] hover:bg-[#18181B] border border-white/[0.07] text-slate-400 hover:text-[#E57373]"
                      title="Удалить проект"
                    >
                      <Trash2 className="w-4 h-4" />
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
};
