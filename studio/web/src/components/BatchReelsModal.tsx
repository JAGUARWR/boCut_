import { useDialog } from "../hooks/useDialog";
import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowDown,
  ArrowUp,
  CalendarClock,
  CheckCircle2,
  Loader2,
  RefreshCw,
  Rocket,
  Settings,
  Sparkles,
  StopCircle,
  X,
} from "lucide-react";
import { api } from "../api";
import type { BatchReelsJob, Clip, ZernioAccount } from "../types";

interface Props {
  open: boolean;
  clips: Clip[];
  onClose: () => void;
  onOpenSettings: () => void;
  onUpdated: (summary?: string) => void;
}

interface PreviewRow {
  clip_id: string;
  scheduled_local: string;
  caption: string;
}

function toLocalInputValue(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(
    d.getHours()
  )}:${pad(d.getMinutes())}`;
}

function isoToLocalInput(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return toLocalInputValue(new Date(Date.now() + 30 * 60000));
  return toLocalInputValue(d);
}

function localInputToIso(val: string): string | null {
  if (!val) return null;
  const d = new Date(val);
  if (Number.isNaN(d.getTime())) return null;
  return d.toISOString();
}

function presetStartMinutes(minutes: number): string {
  const d = new Date(Date.now() + minutes * 60000);
  d.setSeconds(0, 0);
  return toLocalInputValue(d);
}

function presetDayHour(daysOffset: number, hour: number): string {
  const d = new Date();
  d.setDate(d.getDate() + daysOffset);
  d.setHours(hour, 15, 0, 0);
  return toLocalInputValue(d);
}

function isAlreadyScheduledIg(clip: Clip): boolean {
  return (clip.published || []).some(
    (rec) => (rec.platforms || []).includes("instagram") && !rec.error
  );
}

export const BatchReelsModal: React.FC<Props> = ({
  open,
  clips,
  onClose,
  onOpenSettings,
  onUpdated,
}) => {
  const [accounts, setAccounts] = useState<ZernioAccount[]>([]);
  const [accountsErr, setAccountsErr] = useState("");
  const [loadingAccs, setLoadingAccs] = useState(false);
  const [accountId, setAccountId] = useState("");

  const [mode, setMode] = useState<"interval" | "spread_days">("interval");
  const [minHours, setMinHours] = useState(5);
  const [maxHours, setMaxHours] = useState(7);
  const [days, setDays] = useState(4);
  const [startInput, setStartInput] = useState(() => presetStartMinutes(30));
  const [activeHoursEnabled, setActiveHoursEnabled] = useState(true);

  const [captionMode, setCaptionMode] = useState<"template" | "title">("template");
  const [hashtagsTemplate, setHashtagsTemplate] = useState(
    "#reels #тренды #видео #рекомендации"
  );
  const [skipAlready, setSkipAlready] = useState(true);

  const [orderedIds, setOrderedIds] = useState<string[]>([]);
  const [rows, setRows] = useState<PreviewRow[]>([]);
  const [previewLoading, setPreviewLoading] = useState(false);

  const [job, setJob] = useState<BatchReelsJob | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const pollRef = useRef<number | null>(null);
  const scheduleRequest = useRef(0);
  const skipFilterEffectArmed = useRef(false);
  const initializedForOpenRef = useRef(false);

  const clipMap = useMemo(() => {
    const m = new Map<string, Clip>();
    for (const c of clips) m.set(c.id, c);
    return m;
  }, [clips]);

  const loadAccounts = async (refresh = false) => {
    setLoadingAccs(true);
    setAccountsErr("");
    try {
      const res = await api.getPublishAccounts(refresh);
      const igList = (res.accounts || []).filter((a) => a.platform === "instagram");
      setAccounts(igList);
      if (!res.ok && res.error) {
        setAccountsErr(res.error);
      } else if (igList.length > 0) {
        setAccountId((prev) =>
          prev && igList.some((a) => a.id === prev) ? prev : igList[0].id
        );
      }
    } catch (e) {
      setAccountsErr((e as Error).message);
    } finally {
      setLoadingAccs(false);
    }
  };

  const buildDefaultCaption = (clip: Clip | undefined, cMode: "template" | "title" | "ai", tags: string) => {
    if (!clip) return "";
    const title = (clip.title || `Клип #${clip.index_num + 1}`).trim();
    if (cMode === "title") return title;
    if (cMode === "template") return tags.trim() ? `${title}\n${tags.trim()}` : title;
    return "";
  };

  const refreshSchedule = async (idsToUse?: string[]) => {
    const request = ++scheduleRequest.current;
    const targetIds = idsToUse ?? orderedIds;
    if (targetIds.length === 0) {
      setRows([]);
      setPreviewLoading(false);
      return;
    }
    setPreviewLoading(true);
    setError("");
    try {
      const startIso = localInputToIso(startInput);
      const previewIds = skipAlready
        ? targetIds.filter((id) => {
            const clip = clipMap.get(id);
            return !clip || !isAlreadyScheduledIg(clip);
          })
        : targetIds;
      if (previewIds.length === 0) {
        if (request === scheduleRequest.current) {
          setRows([]);
          setPreviewLoading(false);
        }
        return;
      }
      const res = await api.schedulePreview({
        clip_ids: previewIds,
        mode,
        start_at: startIso,
        min_hours: Number(minHours) || 5,
        max_hours: Number(maxHours) || 7,
        days: Number(days) || 4,
        active_hours_enabled: activeHoursEnabled,
      });
      if (request !== scheduleRequest.current) return;
      setRows(
        (res.items || []).map((it) => ({
          clip_id: it.clip_id,
          scheduled_local: isoToLocalInput(it.scheduled_at),
          caption: buildDefaultCaption(clipMap.get(it.clip_id), captionMode, hashtagsTemplate),
        }))
      );
    } catch (e) {
      if (request === scheduleRequest.current) setError((e as Error).message);
    } finally {
      if (request === scheduleRequest.current) setPreviewLoading(false);
    }
  };

  // Project polling replaces clip objects even when the selection is unchanged.
  const selectionKey = JSON.stringify(clips.map(c => c.id));
  useEffect(() => {
    if (!open) {
      initializedForOpenRef.current = false;
      if (pollRef.current) {
        window.clearInterval(pollRef.current);
        pollRef.current = null;
      }
      return;
    }
    if (job || submitting || initializedForOpenRef.current) return;
    initializedForOpenRef.current = true;
    const ids = clips.map((c) => c.id);
    setOrderedIds(ids);
    setStartInput(presetStartMinutes(30));
    setJob(null);
    setError("");
    skipFilterEffectArmed.current = false;
    loadAccounts(false);
    if (ids.length > 0) {
      void refreshSchedule(ids);
    } else {
      setRows([]);
      setPreviewLoading(false);
    }
    // Инициализируем только при открытии окна, чтобы новые клипы не сбрасывали ручные правки.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, selectionKey]);

  useEffect(() => {
    if (!open || job || submitting) return;
    const ids = clips.map((c) => c.id);
    setOrderedIds((prev) => {
      const kept = prev.filter((id) => ids.includes(id));
      const added = ids.filter((id) => !kept.includes(id));
      if (kept.length === prev.length && added.length === 0) return prev;
      return [...kept, ...added];
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectionKey, open, job, submitting]);

  useEffect(() => {
    if (!open || job || submitting) return;
    if (!skipFilterEffectArmed.current) {
      skipFilterEffectArmed.current = true;
      return;
    }
    void refreshSchedule();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [skipAlready]);

  // Update captions when captionMode / template changes without losing adjusted times
  useEffect(() => {
    if (!open || job) return;
    setRows((prev) =>
      prev.map((row) => ({
        ...row,
        caption: buildDefaultCaption(clipMap.get(row.clip_id), captionMode, hashtagsTemplate),
      }))
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [captionMode, hashtagsTemplate]);

  useEffect(() => {
    return () => {
      if (pollRef.current) window.clearInterval(pollRef.current);
      pollRef.current = null;
      scheduleRequest.current++;
    };
  }, []);

  useEffect(() => {
    if (!open || job?.status !== "running") return;
    const jobId = job.job_id;
    if (pollRef.current) window.clearInterval(pollRef.current);
    let pending = false;
    const timer = window.setInterval(async () => {
      if (document.hidden || pending) return;
      pending = true;
      try {
        const nextJob = await api.getBatchReels(jobId);
        if (timer !== pollRef.current) return;
        setJob(nextJob);
        if (nextJob.status === "running") onUpdated();
        if (nextJob.status !== "running") {
          if (pollRef.current) {
            window.clearInterval(pollRef.current);
            pollRef.current = null;
          }
          const summary =
            nextJob.status === "cancelled"
              ? `⏹ Остановлено: запланировано ${nextJob.done} из ${nextJob.total}`
              : `✅ Автозагрузка Reels завершена: ${nextJob.done} запланировано, ${nextJob.skipped} пропущено, ${nextJob.failed} с ошибкой`;
          onUpdated(summary);
        }
      } catch {
        // retry on next tick
      } finally {
        pending = false;
      }
    }, 1000);
    pollRef.current = timer;
    return () => {
      window.clearInterval(timer);
      pollRef.current = null;
    };
  }, [open, job?.job_id, job?.status]);

  const dialogRef = useDialog(open, () => { if (!submitting) onClose(); });
  if (!open) return null;

  const moveRow = (idx: number, delta: -1 | 1) => {
    const nextIdx = idx + delta;
    if (nextIdx < 0 || nextIdx >= orderedIds.length) return;
    const nextIds = [...orderedIds];
    const [item] = nextIds.splice(idx, 1);
    nextIds.splice(nextIdx, 0, item);
    setOrderedIds(nextIds);
    void refreshSchedule(nextIds);
  };

  const handleStartBatch = async () => {
    if (accounts.length === 0) {
      setError("Instagram-аккаунт не подключён в Zernio. Нажмите «Открыть настройки Zernio».");
      return;
    }
    if (rows.length === 0) {
      setError("Нет выбранных клипов для планирования.");
      return;
    }
    const itemsPayload = rows.map((row) => ({
      clip_id: row.clip_id,
      scheduled_at: localInputToIso(row.scheduled_local),
      caption: row.caption.trim(),
    }));
    if (itemsPayload.some((it) => !it.scheduled_at)) {
      setError("Проверьте корректность даты и времени во всех строках расписания.");
      return;
    }

    setSubmitting(true);
    setError("");
    try {
      const selectedAcc = accounts.find((a) => a.id === accountId) || accounts[0];
      const created = await api.startBatchReels({
        items: itemsPayload,
        account_id: selectedAcc?.id || null,
        caption_mode: captionMode,
        hashtags_template: hashtagsTemplate.trim(),
        force: !skipAlready,
      });
      setJob(created);
      if (created.status !== "running") {
        onUpdated(
          `✅ Завершено: ${created.done} запланировано, ${created.skipped} пропущено, ${created.failed} с ошибкой`
        );
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSubmitting(false);
    }
  };

  const handleCancelJob = async () => {
    if (!job) return;
    try {
      const next = await api.cancelBatchReels(job.job_id);
      setJob(next);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const avgPerDay =
    rows.length > 0 && Number(days) > 0 ? (rows.length / Number(days)).toFixed(1) : "0";
  const processedCount = job ? job.done + job.failed + job.skipped : 0;
  const progressPct = job && job.total > 0 ? Math.round((processedCount / job.total) * 100) : 0;
  const jobItemMap = new Map((job?.items || []).map((it) => [it.clip_id, it]));

  return (
    <div className="fixed inset-0 z-50 bg-black/80  flex items-center justify-center p-4">
      <div ref={dialogRef} role="dialog" aria-modal="true" aria-label="Расписание публикаций" className="w-full max-w-4xl rounded-2xl border border-[#2A3045] bg-[#111113] shadow-2xl flex flex-col max-h-[calc(var(--ui-vh)-32px)] overflow-hidden">
        {/* Header */}
        <div className="px-5 py-3.5 border-b border-white/[0.07] flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <CalendarClock className="w-5 h-5 text-[#F4F4F5]" />
            <div>
              <h2 className="text-sm font-semibold text-white">
                Расписание публикаций в Instagram Reels
              </h2>
              <p className="text-[13px] text-slate-400">
                Выберите аккаунт, порядок клипов и время публикации.
              </p>
            </div>
          </div>
          <button
            type="button"
            disabled={submitting}
            onClick={onClose}
            aria-label="Закрыть"
            className="p-1.5 rounded-lg text-slate-400 hover:text-white hover:bg-[#1E2333] transition"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-5 space-y-4 overflow-y-auto">
          {/* Account section */}
          <div className="rounded-xl bg-[#09090B] border border-white/[0.07] p-3.5 space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-[13px] font-medium text-slate-300">
                Аккаунт Instagram Reels в Zernio
              </span>
              <button
                type="button"
                disabled={loadingAccs || Boolean(job)}
                onClick={() => loadAccounts(true)}
                className="flex items-center gap-1 text-[13px] text-slate-400 hover:text-slate-200 transition disabled:opacity-50"
              >
                <RefreshCw className={`w-3 h-3 ${loadingAccs ? "animate-spin" : ""}`} />
                Обновить
              </button>
            </div>

            {accounts.length > 0 ? (
              accounts.length === 1 ? (
                <div className="flex items-center justify-between px-3 py-2 rounded-lg bg-[#18181B] border border-white/[0.12] text-[13px] text-[#D4D4D8]">
                  <span className="font-semibold">
                    📸 @{accounts[0].username || accounts[0].display_name}
                  </span>
                  <span className="flex items-center gap-1 text-[13px] text-[#D4D4D8]">
                    <CheckCircle2 className="w-3.5 h-3.5" /> Подключён
                  </span>
                </div>
              ) : (
                <select
                  disabled={Boolean(job)}
                  value={accountId}
                  onChange={(e) => setAccountId(e.target.value)}
                  className="w-full px-3 py-2 rounded-lg bg-[#111113] border border-[#2A3045] text-[13px] text-slate-100 outline-none"
                >
                  {accounts.map((a) => (
                    <option key={a.id} value={a.id}>
                      @{a.username || a.display_name}
                    </option>
                  ))}
                </select>
              )
            ) : (
              <div className="flex items-center justify-between gap-3 px-3 py-2.5 rounded-lg bg-[#18181B] border border-white/[0.12] text-[13px] text-[#D4D4D8]">
                <span>
                  {accountsErr || "Instagram-аккаунт не подключён в Zernio. Добавьте ZERNIO_API_KEY в Настройках."}
                </span>
                <button
                  type="button"
                  onClick={() => {
                    onClose();
                    onOpenSettings();
                  }}
                  className="shrink-0 flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#18181B] border border-white/[0.12] text-[13px] font-medium text-[#D4D4D8] transition"
                >
                  <Settings className="w-3.5 h-3.5" />
                  Открыть настройки Zernio
                </button>
              </div>
            )}
          </div>

          {/* Schedule & Caption controls (locked once running) */}
          {!job && (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3.5">
              {/* Timing strategy */}
              <div className="rounded-xl bg-[#09090B] border border-white/[0.07] p-3.5 space-y-3">
                <div className="flex items-center justify-between">
                  <span className="text-[13px] font-semibold text-slate-200">Режим расписания</span>
                  <div className="inline-flex rounded-lg bg-[#111113] p-0.5 border border-white/[0.07]">
                    <button
                      type="button"
                      onClick={() => setMode("interval")}
                      className={`px-2.5 py-1 rounded-md text-[13px] font-medium transition ${
                        mode === "interval"
                          ? "bg-[#FAFAFA] text-[#09090B]"
                          : "text-slate-400 hover:text-slate-200"
                      }`}
                    >
                      По интервалу
                    </button>
                    <button
                      type="button"
                      onClick={() => setMode("spread_days")}
                      className={`px-2.5 py-1 rounded-md text-[13px] font-medium transition ${
                        mode === "spread_days"
                          ? "bg-[#FAFAFA] text-[#09090B]"
                          : "text-slate-400 hover:text-slate-200"
                      }`}
                    >
                      Раскидать на дни
                    </button>
                  </div>
                </div>

                {mode === "interval" ? (
                  <div className="space-y-2">
                    <div className="flex flex-wrap gap-1.5">
                      {[
                        { label: "4–6 ч", min: 4, max: 6 },
                        { label: "5–7 ч", min: 5, max: 7 },
                        { label: "2 раза в день", min: 10, max: 14 },
                      ].map((p) => (
                        <button
                          key={p.label}
                          type="button"
                          onClick={() => {
                            setMinHours(p.min);
                            setMaxHours(p.max);
                          }}
                          className={`px-2.5 py-1 rounded-lg text-[13px] border transition ${
                            minHours === p.min && maxHours === p.max
                              ? "bg-[#222226] border-white/[0.16] text-[#F4F4F5]"
                              : "bg-[#111113] border-[#262B3D] text-slate-300 hover:bg-[#1E2333]"
                          }`}
                        >
                          {p.label}
                        </button>
                      ))}
                    </div>
                    <div className="grid grid-cols-2 gap-2">
                      <div>
                        <label className="text-[13px] text-slate-400 block mb-1">От (часов)</label>
                        <input
                          type="number"
                          min={0.5}
                          step={0.5}
                          value={minHours}
                          onChange={(e) => setMinHours(Number(e.target.value))}
                          className="w-full px-2.5 py-1.5 rounded-lg bg-[#111113] border border-[#262B3D] text-[13px] text-slate-100 outline-none"
                        />
                      </div>
                      <div>
                        <label className="text-[13px] text-slate-400 block mb-1">До (часов)</label>
                        <input
                          type="number"
                          min={0.5}
                          step={0.5}
                          value={maxHours}
                          onChange={(e) => setMaxHours(Number(e.target.value))}
                          className="w-full px-2.5 py-1.5 rounded-lg bg-[#111113] border border-[#262B3D] text-[13px] text-slate-100 outline-none"
                        />
                      </div>
                    </div>
                  </div>
                ) : (
                  <div className="space-y-2">
                    <div>
                      <label className="text-[13px] text-slate-400 block mb-1">
                        Количество дней
                      </label>
                      <input
                        type="number"
                        min={1}
                        max={60}
                        value={days}
                        onChange={(e) => setDays(Math.max(1, Number(e.target.value) || 1))}
                        className="w-full px-2.5 py-1.5 rounded-lg bg-[#111113] border border-[#262B3D] text-[13px] text-slate-100 outline-none"
                      />
                    </div>
                    <p className="text-[13px] text-[#F4F4F5]">
                      ≈ {avgPerDay} постов в день ({rows.length} клипов на {days} дн.)
                    </p>
                  </div>
                )}

                <div className="space-y-1.5 pt-1 border-t border-[#1F2433]">
                  <div className="flex items-center justify-between">
                    <label className="text-[13px] text-slate-400">Начать с</label>
                    <div className="flex gap-1">
                      <button
                        type="button"
                        onClick={() => setStartInput(presetStartMinutes(30))}
                        className="px-2 py-0.5 rounded bg-[#111113] border border-[#262B3D] text-[12.5px] text-slate-300 hover:text-white"
                      >
                        +30 мин
                      </button>
                      <button
                        type="button"
                        onClick={() => setStartInput(presetDayHour(0, 18))}
                        className="px-2 py-0.5 rounded bg-[#111113] border border-[#262B3D] text-[12.5px] text-slate-300 hover:text-white"
                      >
                        Сегодня 18:00
                      </button>
                      <button
                        type="button"
                        onClick={() => setStartInput(presetDayHour(1, 10))}
                        className="px-2 py-0.5 rounded bg-[#111113] border border-[#262B3D] text-[12.5px] text-slate-300 hover:text-white"
                      >
                        Завтра 10:00
                      </button>
                    </div>
                  </div>
                  <input
                    type="datetime-local"
                    value={startInput}
                    onChange={(e) => setStartInput(e.target.value)}
                    className="w-full px-2.5 py-1.5 rounded-lg bg-[#111113] border border-[#262B3D] text-[13px] text-slate-100 outline-none"
                  />
                  <label className="flex items-center gap-2 text-[13px] text-slate-300 pt-1 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={activeHoursEnabled}
                      onChange={(e) => setActiveHoursEnabled(e.target.checked)}
                      className="rounded border-slate-600 accent-[#E4E4E7]"
                    />
                    Не публиковать ночью (09:00–23:00)
                  </label>
                </div>
              </div>

              {/* Captions & options */}
              <div className="rounded-xl bg-[#09090B] border border-white/[0.07] p-3.5 space-y-3">
                <span className="text-[13px] font-semibold text-slate-200 block">
                  Подписи для Reels
                </span>
                <div className="grid grid-cols-2 gap-1.5">
                  <button
                    type="button"
                    onClick={() => setCaptionMode("template")}
                    className={`px-2 py-1.5 rounded-lg text-[13px] border transition ${
                      captionMode === "template"
                        ? "bg-[#222226] border-white/[0.16] text-[#F4F4F5]"
                        : "bg-[#111113] border-[#262B3D] text-slate-400"
                    }`}
                  >
                    Заголовок + теги
                  </button>
                  <button
                    type="button"
                    onClick={() => setCaptionMode("title")}
                    className={`px-2 py-1.5 rounded-lg text-[13px] border transition ${
                      captionMode === "title"
                        ? "bg-[#222226] border-white/[0.16] text-[#F4F4F5]"
                        : "bg-[#111113] border-[#262B3D] text-slate-400"
                    }`}
                  >
                    Только заголовок
                  </button>
                </div>

                <div>
                  <label className="text-[13px] text-slate-400 block mb-1">
                    Шаблон хэштегов
                  </label>
                  <input
                    type="text"
                    value={hashtagsTemplate}
                    onChange={(e) => setHashtagsTemplate(e.target.value)}
                    placeholder="#reels #тренды #видео"
                    className="w-full px-2.5 py-1.5 rounded-lg bg-[#111113] border border-[#262B3D] text-[13px] text-slate-100 outline-none"
                  />
                </div>

                <label className="flex items-center gap-2 text-[13px] text-slate-300 pt-1 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={skipAlready}
                    onChange={(e) => setSkipAlready(e.target.checked)}
                    className="rounded border-slate-600 accent-emerald-500"
                  />
                  Пропускать уже запланированные в Reels
                </label>

                <button
                  type="button"
                  disabled={previewLoading}
                  onClick={() => refreshSchedule()}
                  className="w-full flex items-center justify-center gap-1.5 py-2 rounded-lg text-[13px] font-medium bg-[#1A1E2B] hover:bg-[#242B3E] border border-[#2D354C] text-slate-200 transition"
                >
                  {previewLoading ? (
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  ) : (
                    <RefreshCw className="w-3.5 h-3.5" />
                  )}
                  Пересчитать разброс
                </button>
              </div>
            </div>
          )}

          {/* Progress banner during/after run */}
          {job && (
            <div className="rounded-xl bg-[#09090B] border border-[#2A3045] p-3.5 space-y-2">
              <div className="flex items-center justify-between text-[13px]">
                <span className="font-semibold text-white">
                  {job.status === "running"
                    ? `Отправка в Zernio… (${processedCount} / ${job.total})`
                    : job.status === "cancelled"
                    ? `Остановлено (${processedCount} / ${job.total})`
                    : `Готово (${job.done} запланировано, ${job.skipped} пропущено, ${job.failed} с ошибкой)`}
                </span>
                <span className="text-slate-400">{progressPct}%</span>
              </div>
              <div className="w-full h-2 rounded-full bg-[#1C2130] overflow-hidden">
                <div
                  className={`h-full transition-all duration-300 ${
                    job.failed > 0 ? "bg-[#18181B]" : "bg-[#18181B]"
                  }`}
                  style={{ width: `${progressPct}%` }}
                />
              </div>
            </div>
          )}

          {/* Schedule preview / status table */}
          <div className="rounded-xl border border-white/[0.07] bg-[#09090B] overflow-hidden">
            <div className="px-3.5 py-2 border-b border-white/[0.07] flex items-center justify-between text-[13px] text-slate-400">
              <span>Очередь публикации ({rows.length} клипов)</span>
              <span>Время можно поправить вручную в любой строке</span>
            </div>
            <div className="max-h-64 overflow-y-auto divide-y divide-[#1D2230]">
              {rows.map((row, idx) => {
                const clip = clipMap.get(row.clip_id);
                const already = clip ? isAlreadyScheduledIg(clip) : false;
                const jItem = jobItemMap.get(row.clip_id);
                return (
                  <div
                    key={row.clip_id}
                    className="px-3.5 py-2 flex flex-wrap md:flex-nowrap items-center gap-2 text-[13px]"
                  >
                    <div className="flex items-center gap-1 shrink-0 w-16 text-slate-400">
                      <span className="font-mono text-[13px] w-6">#{idx + 1}</span>
                      {!job && (
                        <>
                          <button
                            type="button"
                            disabled={idx === 0}
                            onClick={() => moveRow(idx, -1)}
                            className="p-0.5 rounded hover:bg-[#1E2333] disabled:opacity-30"
                            title="Выше"
                          >
                            <ArrowUp className="w-3 h-3" />
                          </button>
                          <button
                            type="button"
                            disabled={idx === rows.length - 1}
                            onClick={() => moveRow(idx, 1)}
                            className="p-0.5 rounded hover:bg-[#1E2333] disabled:opacity-30"
                            title="Ниже"
                          >
                            <ArrowDown className="w-3 h-3" />
                          </button>
                        </>
                      )}
                    </div>

                    <div className="min-w-[140px] flex-1 truncate text-slate-200">
                      <span className="text-slate-400 mr-1">
                        #{(clip?.index_num ?? idx) + 1}
                      </span>
                      {clip?.title || `Клип ${(clip?.index_num ?? idx) + 1}`}
                      {already && !job && (
                        <span className="ml-2 px-1.5 py-0.5 rounded bg-[#18181B] text-[#D4D4D8] text-[12.5px]">
                          уже в Reels
                        </span>
                      )}
                    </div>

                    <input
                      type="datetime-local"
                      disabled={Boolean(job)}
                      value={row.scheduled_local}
                      onChange={(e) => {
                        const val = e.target.value;
                        setRows((prev) =>
                          prev.map((r) =>
                            r.clip_id === row.clip_id ? { ...r, scheduled_local: val } : r
                          )
                        );
                      }}
                      className="px-2 py-1 rounded-lg bg-[#111113] border border-[#262B3D] text-[13px] text-slate-200 outline-none shrink-0"
                    />

                    <input
                      type="text"
                      disabled={Boolean(job)}
                      value={row.caption}
                      placeholder="Подпись…"
                      onChange={(e) => {
                        const val = e.target.value;
                        setRows((prev) =>
                          prev.map((r) =>
                            r.clip_id === row.clip_id ? { ...r, caption: val } : r
                          )
                        );
                      }}
                      className="w-48 px-2 py-1 rounded-lg bg-[#111113] border border-[#262B3D] text-[13px] text-slate-200 outline-none"
                    />

                    {jItem && (
                      <span
                        title={jItem.error || ""}
                        className={`shrink-0 px-2 py-0.5 rounded text-[13px] font-medium ${
                          jItem.status === "scheduled" || jItem.status === "done"
                            ? "bg-[#18181B] text-[#D4D4D8]"
                            : jItem.status === "uploading"
                            ? "bg-[#18181B] text-[#F4F4F5]"
                            : jItem.status === "skipped"
                            ? "bg-slate-700/40 text-slate-300"
                            : jItem.status === "error" || jItem.status === "failed"
                            ? "bg-red-500/20 text-[#E57373]"
                            : "bg-slate-800 text-slate-400"
                        }`}
                      >
                        {jItem.status === "pending" && "⏳ ждёт"}
                        {jItem.status === "uploading" && "🔄 загрузка"}
                        {(jItem.status === "scheduled" || jItem.status === "done") && "✅ запланирован"}
                        {jItem.status === "skipped" && "⏭ пропущен"}
                        {(jItem.status === "error" || jItem.status === "failed") && `❌ ${jItem.error || "ошибка"}`}
                      </span>
                    )}
                  </div>
                );
              })}
            </div>
          </div>

          {error && (
            <div className="text-[13px] text-[#E57373] bg-[#18181B] border border-white/[0.07] rounded-lg px-3 py-2">
              {error}
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="px-5 py-3.5 border-t border-white/[0.07] bg-[#111113] flex items-center justify-between">
          <span className="text-[13px] text-slate-400">
            Между запросами к Zernio выдерживается пауза 1.5 сек во избежание лимитов API
          </span>
          <div className="flex items-center gap-2">
            {job && job.status === "running" ? (
              <button
                type="button"
                onClick={handleCancelJob}
                className="flex items-center gap-1.5 px-4 py-1.5 rounded-lg text-[13px] font-semibold bg-red-600 hover:bg-red-500 text-white transition"
              >
                <StopCircle className="w-3.5 h-3.5" />
                Остановить
              </button>
            ) : (
              <>
                <button
                  type="button"
                  disabled={submitting}
                  onClick={onClose}
                  className="px-3.5 py-1.5 rounded-lg text-[13px] font-medium bg-[#1A1E2B] hover:bg-[#23283A] border border-[#2B3248] text-slate-300 transition"
                >
                  {job ? "Закрыть" : "Отмена"}
                </button>
                {!job && (
                  <button
                    type="button"
                    disabled={submitting || previewLoading || accounts.length === 0 || rows.length === 0}
                    onClick={handleStartBatch}
                    className="flex items-center gap-1.5 px-4 py-1.5 rounded-lg text-[13px] font-semibold bg-white/[0.06] hover:bg-white/[0.06] text-white transition disabled:opacity-50"
                  >
                    {submitting ? (
                      <Loader2 className="w-3.5 h-3.5 animate-spin" />
                    ) : (
                      <Rocket className="w-3.5 h-3.5" />
                    )}
                    🚀 Запланировать {rows.length} Reels
                  </button>
                )}
              </>
            )}
          </div>
        </div>
      </div>
    </div>
  );
};
