import React, { useRef, useState } from "react";
import { Check, Sparkles, Trash2, Upload } from "lucide-react";
import { api } from "../api";
import type { RetentionPreset, RetentionVideoItem, StudioConfig } from "../types";
import { EMPTY_RETENTION, safeNum } from "../utils/configNorm";
import { RetentionLiveCanvas } from "./RetentionLiveCanvas";

const RetentionGeneratorModal = React.lazy(() =>
  import("./RetentionGeneratorModal").then(m => ({ default: m.RetentionGeneratorModal }))
);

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

interface RetentionCard {
  key: string;
  label: string;
  isPreset: boolean;
  size: number;
  hint: string;
  url: string;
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
  const [hoveredKey, setHoveredKey] = useState("");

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
  const items: RetentionCard[] = [
    ...safePresets.map((p) => ({
      key: p.id,
      label: p.name,
      isPreset: true,
      size: 0,
      hint: p.description,
      url: "",
    })),
    ...safeRetentions.map((r) => ({
      key: r.name,
      label: r.name,
      isPreset: false,
      size: r.size,
      hint: "",
      url: r.url || `/api/retentions/${encodeURIComponent(r.name)}`,
    })),
  ];

  const activeCardKey =
    [hoveredKey, activePreviewKey, effectiveSelected[0]].find(
      (key) => Boolean(key) && items.some((item) => item.key === key),
    ) || "";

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
      onPreviewChange?.(name);
      return;
    }
    if (selectedSet.has(name)) {
      applySelection(effectiveSelected.filter((x) => x !== name));
      if (activePreviewKey === name) {
        const nextPreview = effectiveSelected.find((x) => x !== name) || "";
        onPreviewChange?.(nextPreview);
      }
      return;
    }
    applySelection([...effectiveSelected, name]);
    onPreviewChange?.(name);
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

  const generatorModal = generatorOpen && (
    <React.Suspense fallback={<span role="status">Загрузка генератора…</span>}>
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
    </React.Suspense>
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
        onPreviewChange?.(addedNames[addedNames.length - 1]);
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
            <span className="text-[12.5px] text-[#9CA3AF] tabular-nums">
              Выбрано: {effectiveSelected.length}
            </span>
          </div>
          <div className="flex flex-wrap items-center gap-2">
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
          <div className="max-h-[430px] overflow-y-auto pr-1">
            <div className="grid grid-cols-2 gap-2.5">
              {items.map((r) => {
                const checked = selectedSet.has(r.key);
                const isActive = activeCardKey === r.key;
                return (
                  <div
                    key={r.key}
                    role="checkbox"
                    aria-checked={checked}
                    aria-label={`Выбрать ${r.label} для рендера`}
                    tabIndex={0}
                    onClick={() => toggleItem(r.key)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        toggleItem(r.key);
                      }
                    }}
                    onMouseEnter={() => setHoveredKey(r.key)}
                    onMouseLeave={() => setHoveredKey((cur) => (cur === r.key ? "" : cur))}
                    onFocus={() => setHoveredKey(r.key)}
                    onBlur={() => setHoveredKey((cur) => (cur === r.key ? "" : cur))}
                    className={`group relative rounded-xl border overflow-hidden cursor-pointer transition-colors outline-none focus-visible:ring-2 focus-visible:ring-white/40 ${
                      checked
                        ? "bg-[#141416] border-white/[0.22]"
                        : isActive
                        ? "bg-[#111113] border-white/[0.16]"
                        : "bg-[#111113] border-white/[0.07] hover:border-white/[0.16]"
                    }`}
                  >
                    <div className="relative aspect-video w-full overflow-hidden bg-[#04060C]">
                      {r.isPreset ? (
                        isActive ? (
                          <div className="absolute inset-0">
                            <RetentionLiveCanvas
                              preset={r.key}
                              aspect="half"
                              seed={42}
                              showControls={false}
                              className="w-full h-full"
                            />
                          </div>
                        ) : (
                          <img
                            src={`/api/retention/preview/${encodeURIComponent(r.key)}?size=thumb`}
                            alt={`Превью стиля ${r.label}`}
                            loading="lazy"
                            draggable={false}
                            className="w-full h-full object-cover"
                          />
                        )
                      ) : isActive ? (
                        <video
                          key={r.url}
                          src={r.url}
                          autoPlay
                          muted
                          loop
                          playsInline
                          preload="metadata"
                          className="w-full h-full object-contain bg-black"
                          onError={(e) => {
                            (e.currentTarget as HTMLVideoElement).style.opacity = "0.35";
                          }}
                        />
                      ) : (
                        <video
                          src={r.url}
                          muted
                          playsInline
                          preload="metadata"
                          className="w-full h-full object-contain bg-black"
                        />
                      )}
                      <span
                        className={`absolute top-1.5 right-1.5 w-5 h-5 rounded-full flex items-center justify-center transition-colors ${
                          checked
                            ? "bg-[#FAFAFA] text-[#09090B] border border-[#FAFAFA]"
                            : "bg-black/55 text-transparent border border-white/30 group-hover:border-white/60"
                        }`}
                        aria-hidden="true"
                      >
                        <Check className="w-3 h-3" strokeWidth={2.8} />
                      </span>
                    </div>
                    <div className="p-2 space-y-1.5">
                      <div className="flex items-center justify-between gap-1.5">
                        <span
                          className="text-[12.5px] font-medium text-[#F4F4F5] truncate"
                          title={r.label}
                        >
                          {r.label}
                        </span>
                      </div>
                      <div className="flex items-center justify-between gap-1.5">
                        <span
                          className={`px-1.5 py-0.5 rounded-md text-[11px] border whitespace-nowrap ${
                            r.isPreset
                              ? "bg-white/[0.06] border-white/[0.1] text-[#D4D4D8]"
                              : "bg-white/[0.04] border-white/[0.08] text-[#A1A1AA]"
                          }`}
                        >
                          {r.isPreset ? "Стиль" : "Свой ролик"}
                        </span>
                        <span className="flex items-center gap-1 min-w-0">
                          {!r.isPreset && r.size > 0 && (
                            <span className="text-[11px] text-[#71717A] truncate tabular-nums">
                              {fmtSize(r.size)}
                            </span>
                          )}
                          {!r.isPreset && (
                            <button
                              type="button"
                              disabled={busy}
                              title="Удалить залипалку"
                              aria-label={`Удалить ${r.label}`}
                              onClick={(e) => {
                                e.preventDefault();
                                e.stopPropagation();
                                void handleDelete(r.key);
                              }}
                              className="p-1 rounded-md text-[#9CA3AF] hover:text-[#F4F4F5] hover:bg-white/[0.06] disabled:opacity-50 transition-colors shrink-0"
                            >
                              <Trash2 className="w-3.5 h-3.5" />
                            </button>
                          )}
                        </span>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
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
