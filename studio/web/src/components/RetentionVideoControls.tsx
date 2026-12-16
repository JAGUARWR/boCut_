import React, { useRef, useState } from "react";
import { Eye, Sparkles, Trash2, Upload } from "lucide-react";
import { api } from "../api";
import type { RetentionPreset, RetentionVideoItem, StudioConfig } from "../types";
import { EMPTY_RETENTION, safeNum } from "../utils/configNorm";
import { RetentionGeneratorModal } from "./RetentionGeneratorModal";

interface Props {
  retentionVideo: string;
  retentionVideos?: string[];
  /** Сохранённый пресет (может быть задан без списка retention_videos в старых проектах). */
  retentionPreset?: string;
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
  retentionVideos,
  retentionPreset,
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
  const [generatorOpen, setGeneratorOpen] = useState(false);

  const safeRetentions = Array.isArray(retentions) ? retentions : [];
  const safePresets = Array.isArray(presets) ? presets : [];
  const curPct = Math.max(35, Math.min(65, Math.round(safeNum(retentionHeightPct, 50))));
  const selectedList = Array.isArray(retentionVideos)
    ? retentionVideos.filter((x): x is string => typeof x === "string" && x.length > 0)
    : [];
  const legacyPreset =
    retentionPreset && safePresets.some((p) => p.id === retentionPreset) ? retentionPreset : "";
  const effectiveSelected = selectedList.length > 0 ? selectedList : legacyPreset ? [legacyPreset] : [];
  const selectedSet = new Set(effectiveSelected);
  const activePreviewKey = String(previewKey || "").trim();
  const isOn = retentionEnabled !== false;

  // Сначала готовые стили, затем свои файлы: так видно, что доступно сразу.
  const items = [
    ...safePresets.map((p) => ({
      key: p.id,
      label: p.name,
      isPreset: true,
      size: 0,
      hint: p.description,
    })),
    ...safeRetentions.map((r) => ({
      key: r.name,
      label: r.name,
      isPreset: false,
      size: r.size,
      hint: "",
    })),
  ];

  const applySelection = (next: string[]) => {
    const presetId = next.find((name) => safePresets.some((p) => p.id === name)) || "";
    onChange({
      retention_videos: next,
      retention_preset: presetId,
      retention_enabled: next.length > 0,
      ...(next.length > 0 ? {} : { retention_video: "" }),
    });
  };

  const toggleItem = (name: string) => {
    if (effectiveSelected.length === 0) {
      applySelection([name]);
      return;
    }
    applySelection(
      selectedSet.has(name)
        ? effectiveSelected.filter((x) => x !== name)
        : [...effectiveSelected, name]
    );
  };

  const clearAll = () => {
    onChange({ ...EMPTY_RETENTION });
    onPreviewChange?.("");
  };

  const useGeneratedRetention = (item: RetentionVideoItem) => {
    const next = Array.from(new Set([...effectiveSelected, item.name]));
    applySelection(next);
    onPreviewChange?.(item.name);
  };

  const generatorModal = (
    <RetentionGeneratorModal
      open={generatorOpen}
      onClose={() => setGeneratorOpen(false)}
      onGenerated={(_item, all) => {
        onRetentionsUpdated?.(all);
      }}
      onUse={(item) => {
        useGeneratedRetention(item);
      }}
    />
  );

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
        applySelection(Array.from(new Set([...effectiveSelected, ...addedNames])));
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
      const next = effectiveSelected.filter((x) => x !== name);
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

  if (!isOn) {
    return (
      <>
        <div className={`${compact ? "p-3" : "p-4"} rounded-xl bg-[#09090B] border border-white/[0.08] space-y-2.5`}>
          <div className="text-[13px] text-[#9CA3AF] leading-relaxed">
            Залипалка выключена. Нижняя часть кадра остаётся чистой, пока вы не включите её снова.
          </div>
          <button
            type="button"
            onClick={() => setGeneratorOpen(true)}
            className="px-2.5 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[13px] text-[#F4F4F5] inline-flex items-center gap-1.5 transition-colors"
          >
            <Sparkles className="w-3.5 h-3.5" />
            Сгенерировать залипалку
          </button>
        </div>
        {generatorModal}
      </>
    );
  }

  return (
    <>
    <div
      className={`${compact ? "p-3" : "p-4"} rounded-xl bg-[#09090B] border border-white/[0.08] space-y-3`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-baseline gap-2">
          <span className="text-[13px] font-medium text-[#F4F4F5]">Ролики залипалки</span>
          <span className="text-[12.5px] text-[#9CA3AF] tabular-nums">Выбрано: {effectiveSelected.length}</span>
        </div>
        <div className="flex items-center gap-2">
          {items.length > 0 && (
            <button
              type="button"
              disabled={busy || effectiveSelected.length === 0}
              onClick={clearAll}
              className="text-[12.5px] text-[#9CA3AF] hover:text-[#F4F4F5] disabled:opacity-40 transition-colors"
            >
              Сбросить
            </button>
          )}
          <button
            type="button"
            disabled={busy}
            onClick={() => setGeneratorOpen(true)}
            className="px-2.5 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[13px] text-[#F4F4F5] inline-flex items-center gap-1.5 disabled:opacity-50 transition-colors"
          >
            <Sparkles className="w-3.5 h-3.5" />
            Сгенерировать залипалку
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => fileRef.current?.click()}
            className="px-2.5 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[13px] text-[#F4F4F5] inline-flex items-center gap-1.5 disabled:opacity-50 transition-colors"
          >
            <Upload className="w-3.5 h-3.5" />
            {uploadStatus || "Загрузить своё"}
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
        <div className="max-h-60 overflow-y-auto space-y-1 pr-1">
          {items.map((r) => {
            const checked = selectedSet.has(r.key);
            const isPreviewed = activePreviewKey === r.key;
            return (
              <label
                key={r.key}
                className={`flex items-center gap-2.5 px-3 py-2 rounded-lg border cursor-pointer transition-colors ${
                  isPreviewed
                    ? "bg-[#16181D] border-white/[0.2]"
                    : checked
                    ? "bg-[#141416] border-white/[0.16] hover:border-white/[0.22]"
                    : "bg-[#111113] border-white/[0.06] hover:border-white/[0.14]"
                }`}
              >
                <input
                  type="checkbox"
                  checked={checked}
                  aria-label={`Выбрать ${r.label} для рендера`}
                  onChange={() => toggleItem(r.key)}
                  className="rounded accent-[#E4E4E7] shrink-0 cursor-pointer"
                />
                <span className="min-w-0 flex-1">
                  <span className="block text-[13px] text-[#F4F4F5] truncate">{r.label}</span>
                  <span className="block text-[12.5px] text-[#9CA3AF] truncate">
                    {r.isPreset ? "Готовый стиль" : `Свой файл${r.size ? ` · ${fmtSize(r.size)}` : ""}`}
                  </span>
                </span>
                <button
                  type="button"
                  onClick={(e) => {
                    e.preventDefault();
                    onPreviewChange?.(r.key);
                  }}
                  title="Показать в предпросмотре"
                  aria-label={`Показать ${r.label} в предпросмотре`}
                  className={`p-1.5 rounded-md transition-colors ${
                    isPreviewed
                      ? "text-[#F4F4F5] bg-white/[0.08]"
                      : "text-[#9CA3AF] hover:text-[#F4F4F5] hover:bg-white/[0.06]"
                  }`}
                >
                  <Eye className="w-3.5 h-3.5" />
                </button>
                {!r.isPreset && (
                  <button
                    type="button"
                    disabled={busy}
                    title="Удалить залипалку"
                    aria-label={`Удалить ${r.label}`}
                    onClick={(e) => {
                      e.preventDefault();
                      void handleDelete(r.key);
                    }}
                    className="p-1.5 rounded-md text-[#9CA3AF] hover:text-[#F4F4F5] hover:bg-white/[0.06] disabled:opacity-50 transition-colors"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                )}
              </label>
            );
          })}
        </div>
      ) : (
        <div className="px-3 py-2.5 rounded-lg bg-[#111113] border border-dashed border-white/[0.08] text-[13px] text-[#9CA3AF] leading-relaxed">
          Пока нет ни стилей, ни своих файлов. Загрузите видео через «Загрузить своё».
        </div>
      )}

      {cropMode !== "webcam_retention" && selectedList.length > 0 && (
        <div className="space-y-1.5 pt-1">
          <div className="flex items-center justify-between text-[13px] text-[#A1A1AA]">
            <span>Высота залипалки</span>
            <span className="tabular-nums text-[#F4F4F5]">{curPct}%</span>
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
          <p className="text-[12.5px] text-[#9CA3AF] leading-relaxed">
            Сверху — кадр видео или вебка, снизу — залипалка. По умолчанию она стартует с 0:00;
            случайный старт включается флажком. Можно комбинировать готовые стили и свои файлы.
          </p>
        </div>
      )}

      {cropMode === "webcam_retention" && selectedList.length > 0 && (
        <p className="text-[12.5px] text-[#9CA3AF] leading-relaxed">
          Высота залипалки здесь зависит от доли вебки на шаге 1 («Доля вебки»), отдельный ползунок
          не используется.
        </p>
      )}

      {err && <div className="text-[13px] text-[#E57373] leading-relaxed">{err}</div>}
      {(cropMode === "full_retention" || cropMode === "webcam_retention") &&
        effectiveSelected.length === 0 && (
        <div className="text-[12.5px] text-[#9CA3AF] leading-relaxed">
          Для этой раскладки выберите хотя бы один ролик залипалки, иначе низ кадра останется пустым.
        </div>
      )}
    </div>
    {generatorModal}
    </>
  );
}
