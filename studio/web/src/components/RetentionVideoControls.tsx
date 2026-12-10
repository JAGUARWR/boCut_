import React, { useEffect, useRef, useState } from "react";
import { Eye, Trash2 } from "lucide-react";
import { api } from "../api";
import type { RetentionPreset, RetentionVideoItem, StudioConfig } from "../types";
import { EMPTY_RETENTION, safeNum } from "../utils/configNorm";

interface Props {
  retentionVideo: string;
  retentionVideos?: string[];
  retentionHeightPct: number;
  retentions: RetentionVideoItem[];
  presets?: RetentionPreset[];
  /** Ключ залипалки, открытой сейчас в предпросмотре (не влияет на выбор для рендера). */
  previewKey?: string | null;
  onPreviewChange?: (key: string) => void;
  /** Текущая раскладка: в full_retention нельзя оставлять пустой низ кадра. */
  cropMode?: string;
  /** Явно выключенная залипалка не должна автоподставлять базовый стиль. */
  retentionEnabled?: boolean;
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
  presets,
  previewKey,
  onPreviewChange,
  cropMode,
  retentionEnabled = true,
  onChange,
  onRetentionsUpdated,
  compact = false,
}: Props) {
  const fileRef = useRef<HTMLInputElement>(null);
  const [uploadStatus, setUploadStatus] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  const safeRetentions = Array.isArray(retentions) ? retentions : [];
  const safePresets = Array.isArray(presets) ? presets : [];
  const curPct = Math.max(35, Math.min(65, Math.round(safeNum(retentionHeightPct, 50))));
  const selectedList = Array.isArray(retentionVideos)
    ? retentionVideos.filter((x): x is string => typeof x === "string" && x.length > 0)
    : [];
  const selectedSet = new Set(selectedList);
  const activePreviewKey = String(previewKey || "").trim();

  // Базовые стили идут первыми, чтобы встроенные залипалки было видно сразу.
  const items = [
    ...safePresets.map((p) => ({
      key: p.id,
      label: p.name,
      isPreset: true,
      size: 0,
      accent: p.accent,
      hint: p.description,
    })),
    ...safeRetentions.map((r) => ({
      key: r.name,
      label: r.name,
      isPreset: false,
      size: r.size,
      accent: "",
      hint: "",
    })),
  ];

  const firstPresetId = safePresets[0]?.id || "";
  const selectedPresetId =
    selectedList.find((name) => safePresets.some((p) => p.id === name)) ||
    (safePresets.some((p) => p.id === retentionVideo) ? retentionVideo : "");

  const applySelection = (next: string[]) => {
    const presetId = next.find((name) => safePresets.some((p) => p.id === name)) || "";
    // Выбор всегда перезаписывает оба поля: иначе старый пресет остаётся
    // в приоритете после переключения на свои файлы (и наоборот).
    onChange({
      retention_videos: next,
      retention_preset: presetId,
      retention_enabled: next.length > 0,
      ...(next.length > 0 ? {} : { retention_video: "" }),
    });
  };

  const toggleItem = (name: string) => {
    applySelection(
      selectedSet.has(name) ? selectedList.filter((x) => x !== name) : [...selectedList, name]
    );
  };

  const selectAll = () => applySelection(items.map((r) => r.key));

  const clearAll = () => {
    onChange({ ...EMPTY_RETENTION });
    onPreviewChange?.("");
  };

  // «Из коробки»: включили «Фулл + Залипалка» и ничего не выбрали — берём базовый стиль.
  // После явного «Без залипалки» (retentionEnabled === false) не навязываем его снова.
  useEffect(() => {
    if (retentionEnabled === false) return;
    if (cropMode !== "full_retention" || selectedList.length > 0 || !firstPresetId) return;
    onChange({ retention_videos: [firstPresetId], retention_preset: firstPresetId, retention_enabled: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cropMode, selectedList.length, firstPresetId, retentionEnabled]);

  const handleUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files || []);
    e.target.value = "";
    if (!files.length) return;
    setBusy(true);
    setErr("");
    setUploadStatus(`Загружаю ${files.length}…`);
    try {
      const res = await api.uploadRetentions(files);
      onRetentionsUpdated?.(res.retentions);
      const addedNames = (res.uploaded_items || []).map((r) => r.name);
      if (!addedNames.length && res.uploaded?.name) addedNames.push(res.uploaded.name);
      if (addedNames.length > 0) {
        applySelection(Array.from(new Set([...selectedList, ...addedNames])));
      }
      if (res.errors && res.errors.length > 0) {
        setErr(res.errors.join("; "));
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
      if (activePreviewKey === name) {
        onPreviewChange?.("");
      }
      onChange({
        ...EMPTY_RETENTION,
        retention_videos: next,
        retention_preset: next.find((x) => safePresets.some((p) => p.id === x)) || "",
        retention_enabled: next.length > 0,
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
          {items.length > 0 && (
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

      {items.length > 0 ? (
        <div className="max-h-56 overflow-y-auto space-y-1 pr-1">
          {items.map((r) => {
            const checked = selectedSet.has(r.key);
            const isPreviewed = activePreviewKey === r.key;
            return (
              <div
                key={r.key}
                role="button"
                tabIndex={0}
                onClick={() => onPreviewChange?.(r.key)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    onPreviewChange?.(r.key);
                  }
                }}
                title={onPreviewChange ? "Нажмите на строку, чтобы открыть предпросмотр справа" : (r.hint || r.label)}
                className={`flex items-center justify-between gap-2 px-2.5 py-1.5 rounded-lg border transition-colors cursor-pointer ${
                  isPreviewed
                    ? "bg-[#191E26] border-[#38BDF8]/55 ring-1 ring-[#38BDF8]/25 text-[#F3F4F6]"
                    : checked
                    ? "bg-[#18181B] border-white/[0.16] text-[#F3F4F6] hover:border-white/[0.24]"
                    : "bg-[#111113] border-white/[0.06] text-[#9CA3AF] hover:border-white/[0.14] hover:text-[#D4D4D8]"
                }`}
              >
                <div className="flex items-center gap-2 min-w-0 flex-1">
                  <input
                    type="checkbox"
                    checked={checked}
                    aria-label={`Выбрать ${r.label} для рендера`}
                    onClick={(e) => e.stopPropagation()}
                    onKeyDown={(e) => e.stopPropagation()}
                    onChange={() => toggleItem(r.key)}
                    className="rounded accent-[#E4E4E7] shrink-0 cursor-pointer"
                  />
                  <span
                    className="shrink-0 px-1.5 py-0.5 rounded text-[9px] uppercase tracking-wide border"
                    style={
                      r.isPreset
                        ? { borderColor: `${r.accent}55`, color: r.accent || "#9CA3AF" }
                        : { borderColor: "rgba(255,255,255,0.12)", color: "#9CA3AF" }
                    }
                  >
                    {r.isPreset ? "Базовая" : "Своя"}
                  </span>
                  <span className="text-xs truncate" title={r.hint || r.label}>
                    {r.label}
                  </span>
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  {isPreviewed && (
                    <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-[#38BDF8]/15 border border-[#38BDF8]/30 text-[10px] text-[#7DD3FC]">
                      <Eye className="w-3 h-3" />
                      Превью
                    </span>
                  )}
                  {!r.isPreset && (
                    <span className="text-[10px] text-[#6B7280] tabular-nums">{fmtSize(r.size)}</span>
                  )}
                  {!r.isPreset && (
                    <button
                      type="button"
                      disabled={busy}
                      title="Удалить залипалку"
                      onClick={(e) => {
                        e.stopPropagation();
                        void handleDelete(r.key);
                      }}
                      className="p-1 rounded hover:bg-white/[0.08] text-[#6B7280] hover:text-[#F3F4F6] disabled:opacity-50"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      ) : (
        <div className="px-3 py-2.5 rounded-lg bg-[#111113] border border-dashed border-white/[0.08] text-[11px] text-[#6B7280]">
          Нет доступных залипалок — нажмите «Загрузить свои» и выберите один или несколько видеофайлов.
        </div>
      )}

      {selectedPresetId && (
        <div className="text-[11px] text-[#6B7280]">
          Базовый стиль для рендера: <span className="text-[#D4D4D8]">{selectedPresetId}</span>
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
        Сверху ролик целиком без обрезки, снизу — зацикленная залипалка со случайного момента. Базовые стили
        и свои файлы можно комбинировать.
      </p>
    </div>
  );
}
