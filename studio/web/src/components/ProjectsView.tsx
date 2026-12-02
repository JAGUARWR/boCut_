import React from "react";
import { FolderOpen, RefreshCw, Trash2 } from "lucide-react";
import type { Project } from "../types";

interface Props {
  projects: Project[];
  onRefresh: () => void;
  onOpenProject: (projectId: string) => void;
  onDeleteProject: (projectId: string) => void;
}

export const ProjectsView: React.FC<Props> = ({
  projects,
  onRefresh,
  onOpenProject,
  onDeleteProject,
}) => {
  return (
    <div className="flex-1 overflow-y-auto p-6 bg-[#0D0F14]">
      <div className="max-w-5xl mx-auto space-y-4">
        <div className="flex items-center justify-between">
          <div>
            <h1 className="text-lg font-bold text-white">История проектов</h1>
            <p className="text-xs text-slate-400">
              Проекты, нарезки и распознанные субтитры хранятся в studio.db
            </p>
          </div>
          <button
            type="button"
            onClick={onRefresh}
            className="px-3 py-1.5 rounded-xl bg-[#151821] hover:bg-[#1C2130] border border-[#232838] text-xs text-slate-200 flex items-center gap-1.5"
          >
            <RefreshCw className="w-3.5 h-3.5" />
            Обновить
          </button>
        </div>

        {projects.length === 0 ? (
          <div className="rounded-2xl border border-[#232838] bg-[#151821] p-10 text-center text-sm text-slate-500">
            Проектов пока нет. Запустите первую нарезку во вкладке «Студия».
          </div>
        ) : (
          <div className="space-y-2.5">
            {projects.map((p) => (
              <div
                key={p.id}
                className="rounded-xl border border-[#232838] bg-[#151821] p-4 flex items-center justify-between gap-4 hover:border-slate-600 transition"
              >
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="flex items-center gap-2">
                    <span className="text-sm font-semibold text-white truncate">{p.title}</span>
                    <span
                      className={`text-[11px] px-2 py-0.5 rounded-full border ${
                        p.status === "ready"
                          ? "bg-emerald-500/15 border-emerald-500/40 text-emerald-300"
                          : p.status === "error"
                          ? "bg-red-500/15 border-red-500/40 text-red-300"
                          : "bg-violet-500/15 border-violet-500/40 text-violet-300"
                      }`}
                    >
                      {p.status}
                    </span>
                  </div>
                  <div className="text-xs text-slate-400 truncate">{p.source_url_or_path}</div>
                  <div className="text-[11px] text-slate-500 flex items-center gap-3">
                    <span>Клипов: {p.ready_count ?? 0} / {p.clip_count ?? 0}</span>
                    <span>Режим: {p.source_mode}</span>
                    <span>{new Date(p.created_at).toLocaleString()}</span>
                  </div>
                </div>

                <div className="flex items-center gap-2 shrink-0">
                  <button
                    type="button"
                    onClick={() => onOpenProject(p.id)}
                    className="px-3 py-1.5 rounded-xl bg-violet-600 hover:bg-violet-500 text-xs font-medium text-white flex items-center gap-1.5"
                  >
                    <FolderOpen className="w-3.5 h-3.5" />
                    Открыть
                  </button>
                  <button
                    type="button"
                    onClick={() => onDeleteProject(p.id)}
                    className="p-2 rounded-xl bg-[#0D0F14] hover:bg-red-950/50 border border-[#232838] text-slate-400 hover:text-red-400"
                    title="Удалить проект"
                  >
                    <Trash2 className="w-4 h-4" />
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
};
