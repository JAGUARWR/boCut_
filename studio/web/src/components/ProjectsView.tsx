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
    <div className="flex-1 overflow-y-auto p-6 bg-bg0">
      <div className="max-w-5xl mx-auto space-y-4">
        <div className="flex items-center justify-between">
          <div>
            <h1 className="ui-page-title">Проекты</h1>
            <p className="ui-page-subtitle">
              Откройте готовые клипы или продолжите прерванную обработку.
            </p>
          </div>
          <button
            type="button"
            onClick={onRefresh}
            className="ui-btn ui-btn-secondary !min-h-[32px] !px-3 text-[13px]"
          >
            <RefreshCw className="w-3.5 h-3.5" />
            Обновить
          </button>
        </div>

        {renameErr && (
          <div className="text-[13px] text-danger bg-card border border-line rounded-xl px-3 py-2">
            {renameErr}
          </div>
        )}

        {projects.length === 0 ? (
          <div className="rounded-2xl border border-line bg-bg1 p-10 text-center text-sm text-text3">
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
                  className="rounded-xl border border-line bg-bg1 p-4 flex items-center justify-between gap-4 hover:border-line-strong transition"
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
                            className="flex-1 bg-bg0 border border-line-strong rounded-lg px-2 py-1 text-[13px] text-text focus:outline-none"
                          />
                          <button
                            type="submit"
                            className="p-1 rounded-md bg-card text-text"
                            title="Сохранить название"
                          >
                            <Check className="w-3.5 h-3.5" />
                          </button>
                          <button
                            type="button"
                            onClick={() => setEditingId(null)}
                            className="p-1 rounded-md bg-card text-text2"
                            title="Отмена"
                          >
                            <X className="w-3.5 h-3.5" />
                          </button>
                        </form>
                      ) : (
                        <>
                          <span className="text-sm font-semibold text-text truncate">{p.title}</span>
                          <button
                            type="button"
                            onClick={() => startRename(p)}
                            className="p-1 rounded-md text-text3 hover:text-text hover:bg-card shrink-0"
                            title="Переименовать проект"
                          >
                            <Pencil className="w-3.5 h-3.5" />
                          </button>
                        </>
                      )}
                      <span
                        className={`text-[12px] px-2 py-0.5 rounded-md border shrink-0 ${
 p.status === "ready"
 ? "bg-card border-line text-text2"
 : p.status === "error" || p.status === "failed"
 ? "bg-danger/10 border-danger/30 text-danger"
 : p.status === "cancelled" || p.status === "interrupted"
 ? "bg-card border-line text-text2"
 : "bg-raised border-line-strong text-text"
 }`}
                      >
                        {isQueued && p.queue_position
                          ? `${STATUS_LABEL[p.status] || p.status} (#${p.queue_position})`
                          : STATUS_LABEL[p.status] || p.status}
                      </span>
                    </div>
                    <div className="text-[13px] text-text2 truncate">{p.source_url_or_path}</div>
                    {p.output_dir && (
                      <div className="text-[13px] text-text3 truncate" title={p.output_dir}>
                        Папка: {p.output_dir}
                      </div>
                    )}
                    <div className="text-[13px] text-text3 flex items-center gap-3">
                      <span>Клипов: {p.ready_count ?? 0} / {p.clip_count ?? 0}</span>
                      <span>
                        Источник:{" "}
                        {p.source_mode === "movies"
                          ? "Фильм / Сериал"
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
                          className="px-2.5 py-1.5 rounded-lg bg-accent/10 hover:bg-accent/15 border border-accent/40 text-accent-strong text-[13px] font-medium inline-flex items-center gap-1 transition-colors"
                          title="Поставит текущую задачу на паузу с сохранением прогресса и сразу начнёт эту"
                        >
                          <Zap className="w-3.5 h-3.5" />
                          Запустить сейчас
                        </button>
                        {(p.queue_position ?? 1) > 1 && (
                          <button
                            type="button"
                            onClick={() => void onPrioritizeProject(p.id, false)}
                            className="px-2.5 py-1.5 rounded-xl bg-card hover:bg-raised border border-line-strong text-[13px] font-medium text-text inline-flex items-center gap-1"
                            title="Переместить в начало очереди"
                          >
                            <ArrowUpToLine className="w-3.5 h-3.5" />
                            В начало
                          </button>
                        )}
                        <button
                          type="button"
                          onClick={() => void onCancelProject(p.id)}
                          className="p-2 rounded-lg bg-card hover:bg-raised border border-line text-danger transition-colors"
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
                        className="px-3 py-1.5 rounded-lg bg-accent/10 hover:bg-accent/15 border border-accent/40 text-accent-strong text-[13px] font-medium flex items-center gap-1.5 transition-colors"
                        title="Продолжить с места остановки"
                      >
                        <Play className="w-3.5 h-3.5 fill-current" />
                        Продолжить
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => onOpenProject(p.id)}
                      className="ui-btn ui-btn-secondary !min-h-[32px] !px-3 text-[13px]"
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
                      className="ui-icon-btn border border-line bg-bg0 hover:text-danger"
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
