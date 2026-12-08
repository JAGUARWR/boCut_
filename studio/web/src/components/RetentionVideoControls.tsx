import React, { useRef, useState } from "react";
import { Trash2 } from "lucide-react";
import { api } from "../api";
import type { RetentionVideoItem, StudioConfig } from "../types";
import { safeNum } from "../utils/configNorm";

interface Props {
  retentionVideo: string;
  retentionVideos?: string[];
  retentionHeightPct: number;
  retentions: RetentionVideoItem[];
  onChange: (patch: Partial<StudioConfig>) => void;
  onRetentionsUpdated?: (items: RetentionVideoItem[]) => void;
  compact?: boolean;
}

function fmtSize(bytes: number): string {
  if (!bytes || bytes < 1024) return `${bytes || 0} Б`;
  const mb = bytes / (1024 * 1024);
  return mb >= 1 ? `${mb.toFixed(1)} МБ` : `${Math.round(bytes / 1024)} КБ`;
}

export function RetentionVideoControls({
  retentionVideo,
  retentionVideos,
  retentionHeightPct,
  retentions,
  onChange,
  onRetentionsUpdated,
  compact = false,
}: Props) {
  const fileRef = useRef<HTMLInputElement>(null);
  const [uploadStatus, setUploadStatus] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  const safeRetentions = Array.isArray(retentions) ? retentions : [];
  const curPct = Math.max(35, Math.min(65, Math.round(safeNum(retentionHeightPct, 50))));
  const selectedList = Array.isArray(retentionVideos)
    ? retentionVideos.filter((x): x is string => typeof x === "string" && x.length > 0)
    : [];
  const selectedSet = new Set(selectedList);

  const toggleItem = (name: string) => {
    const next = selectedSet.has(name)
      ? selectedList.filter((x) => x !== name)
      : [...selectedList, name];
    onChange({ retention_videos: next });
  };

  const selectAll = () => {
    onChange({ retention_videos: safeRetentions.map((r) => r.name) });
  };

  const clearAll = () => {
    onChange({ retention_videos: [], retention_video: "random" });
  };

  const handleUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files || []);
    e.target.value = "";
    if (!files.length) return;
    setBusy(true);
    setErr("");
    let latestRetentions = retentions;
    const addedNames: string[] = [];
    try {
      for (let i = 0; i < files.length; i += 1) {
        setUploadStatus(`Загружаю ${i + 1}/${files.length}...`);
        const res = await api.uploadRetention(files[i]);
        latestRetentions = res.retentions;
        if (res.uploaded?.name) {
          addedNames.push(res.uploaded.name);
        }
      }
      onRetentionsUpdated?.(latestRetentions);
      if (addedNames.length > 0) {
        const merged = Array.from(new Set([...selectedList, ...addedNames]));
        onChange({ retention_videos: merged });
      }
    } catch (error) {
      setErr(error instanceof Error ? error.message : "Ошибка загрузки");
    } finally {
      setBusy(false);
      setUploadStatus("");
    }
  };

  const handleDelete = async (name: string) => {
    setBusy(true);
    setErr("");
    try {
      const res = await api.deleteRetention(name);
      onRetentionsUpdated?.(res.retentions);
      const next = selectedList.filter((x) => x !== name);
      onChange({
        retention_videos: next,
        ...(retentionVideo === name ? { retention_video: "random" } : {}),
      });
    } catch (error) {
      setErr(error instanceof Error ? error.message : "Ошибка удаления");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className={`${
        compact ? "p-3" : "p-4"
      } rounded-xl bg-[#09090B] border border-white/[0.08] space-y-3`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span className="text-xs font-medium text-[#F3F4F6]">Залипалка (низ кадра)</span>
          <span className="px-1.5 py-0.5 rounded bg-[#18181B] border border-white/[0.08] text-[10px] text-[#9CA3AF] tabular-nums">
            Выбрано: {selectedList.length}
          </span>
        </div>
        <div className="flex items-center gap-1.5">
          {safeRetentions.length > 0 && (
            <>
              <button
                type="button"
                disabled={busy}
                onClick={selectAll}
                className="px-2 py-1 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[11px] text-[#9CA3AF] hover:text-[#F3F4F6] disabled:opacity-50"
              >
                Выбрать все
              </button>
              <button
                type="button"
                disabled={busy || selectedList.length === 0}
                onClick={clearAll}
                className="px-2 py-1 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[11px] text-[#9CA3AF] hover:text-[#F3F4F6] disabled:opacity-50"
              >
                Сбросить
              </button>
            </>
          )}
          <button
            type="button"
            disabled={busy}
            onClick={() => fileRef.current?.click()}
            className="px-2.5 py-1 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-xs text-[#F3F4F6] disabled:opacity-50"
          >
            {uploadStatus || "Загрузить свои"}
          </button>
          <input
            ref={fileRef}
            type="file"
            multiple
            accept="video/*,.mp4,.mov,.mkv,.webm"
            onChange={handleUpload}
            className="hidden"
          />
        </div>
      </div>

      {safeRetentions.length > 0 ? (
        <div className="max-h-40 overflow-y-auto space-y-1 pr-1">
          {safeRetentions.map((r) => {
            const checked = selectedSet.has(r.name);
            return (
              <div
                key={r.name}
                className={`flex items-center justify-between gap-2 px-2.5 py-1.5 rounded-lg border transition-colors ${
                  checked
                    ? "bg-[#18181B] border-white/[0.16] text-[#F3F4F6]"
                    : "bg-[#111113] border-white/[0.06] text-[#9CA3AF]"
                }`}
              >
                <label className="flex items-center gap-2 min-w-0 flex-1 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={() => toggleItem(r.name)}
                    className="rounded accent-[#E4E4E7] shrink-0"
                  />
                  <span className="text-xs truncate">{r.name}</span>
                </label>
                <div className="flex items-center gap-2 shrink-0">
                  <span className="text-[10px] text-[#6B7280] tabular-nums">{fmtSize(r.size)}</span>
                  <button
                    type="button"
                    disabled={busy}
                    title="Удалить залипалку"
                    onClick={() => handleDelete(r.name)}
                    className="p-1 rounded hover:bg-white/[0.08] text-[#6B7280] hover:text-[#F3F4F6] disabled:opacity-50"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      ) : (
        <div className="px-3 py-2.5 rounded-lg bg-[#111113] border border-dashed border-white/[0.08] text-[11px] text-[#6B7280]">
          Пока нет загруженных залипалок — нажмите «Загрузить свои» и выберите один или несколько видеофайлов.
        </div>
      )}

      <div className="space-y-1">
        <div className="flex items-center justify-between text-[11px] text-[#9CA3AF]">
          <span>Высота залипалки</span>
          <span className="tabular-nums text-[#F3F4F6]">{curPct}%</span>
        </div>
        <input
          type="range"
          min={35}
          max={65}
          step={1}
          value={curPct}
          onChange={(e) => onChange({ retention_height_pct: Number(e.target.value) })}
          className="w-full accent-[#F3F4F6]"
        />
      </div>

      {err && <div className="text-[11px] text-red-400">{err}</div>}
      <p className="text-[11px] text-[#6B7280] leading-snug">
        Сверху ролик целиком без обрезки, снизу — зацикленная залипалка со случайного момента
      </p>
    </div>
  );
}
