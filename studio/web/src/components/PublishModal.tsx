import React, { useEffect, useState } from "react";
import { CalendarClock, CheckCircle2, Loader2, RefreshCw, Send, Sparkles, X } from "lucide-react";
import { api } from "../api";
import type { Clip, ZernioAccount } from "../types";

interface Props {
  clip: Clip | null;
  onClose: () => void;
  onPublished: (updatedClip: Clip | null, summary: string) => void;
}

function toLocalInputValue(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function presetOffsetHours(hours: number): string {
  const d = new Date(Date.now() + hours * 3600 * 1000);
  d.setSeconds(0, 0);
  return toLocalInputValue(d);
}

function presetTomorrowHour(hour: number): string {
  const d = new Date();
  d.setDate(d.getDate() + 1);
  d.setHours(hour, 0, 0, 0);
  return toLocalInputValue(d);
}

const PLATFORM_META: Array<{ id: string; label: string; badge: string }> = [
  { id: "youtube", label: "YouTube Shorts", badge: "▶️" },
  { id: "instagram", label: "Instagram Reels", badge: "📸" },
];

export const PublishModal: React.FC<Props> = ({ clip, onClose, onPublished }) => {
  const [accounts, setAccounts] = useState<ZernioAccount[]>([]);
  const [accountsErr, setAccountsErr] = useState("");
  const [loadingAccs, setLoadingAccs] = useState(false);

  const [selected, setSelected] = useState<string[]>(["youtube", "instagram"]);
  const [title, setTitle] = useState("");
  const [caption, setCaption] = useState("");
  const [mode, setMode] = useState<"now" | "schedule">("now");
  const [scheduleInput, setScheduleInput] = useState(() => presetOffsetHours(3));

  const [genLoading, setGenLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  const loadAccounts = async (refresh = false) => {
    setLoadingAccs(true);
    setAccountsErr("");
    try {
      const res = await api.getPublishAccounts(refresh);
      setAccounts(res.accounts || []);
      if (!res.ok && res.error) {
        setAccountsErr(res.error);
      } else if (res.platforms?.length) {
        const available = PLATFORM_META.map((p) => p.id).filter((id) =>
          res.platforms.includes(id)
        );
        if (available.length > 0) {
          setSelected(available);
        }
      }
    } catch (e) {
      setAccountsErr((e as Error).message);
    } finally {
      setLoadingAccs(false);
    }
  };

  useEffect(() => {
    if (!clip) return;
    const baseTitle = (clip.title || `Клип #${clip.index_num + 1}`).slice(0, 100);
    setTitle(baseTitle);
    setCaption(`${baseTitle}\n#shorts #reels`);
    setMode("now");
    setScheduleInput(presetOffsetHours(3));
    setError("");
    loadAccounts(false);
  }, [clip]);

  if (!clip) return null;

  const togglePlatform = (id: string) => {
    setSelected((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]
    );
  };

  const handleGenerateCaption = async () => {
    setGenLoading(true);
    setError("");
    try {
      const res = await api.generateClipCaption(clip.id);
      if (res.caption) setCaption(res.caption);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setGenLoading(false);
    }
  };

  const handleSubmit = async () => {
    if (selected.length === 0) {
      setError("Выберите хотя бы одну платформу (YouTube Shorts или Instagram Reels).");
      return;
    }
    let scheduleIso: string | null = null;
    if (mode === "schedule") {
      if (!scheduleInput) {
        setError("Укажите дату и время отложенной публикации.");
        return;
      }
      const parsed = new Date(scheduleInput);
      if (Number.isNaN(parsed.getTime())) {
        setError("Некорректная дата/время публикации.");
        return;
      }
      if (parsed.getTime() < Date.now() - 60000) {
        setError("Время отложенной публикации уже прошло.");
        return;
      }
      scheduleIso = parsed.toISOString();
    }

    setSubmitting(true);
    setError("");
    try {
      const res = await api.publishClip(clip.id, {
        platforms: selected,
        title: title.trim(),
        caption: caption.trim(),
        schedule_at: scheduleIso,
      });
      const names = selected
        .map((id) => PLATFORM_META.find((p) => p.id === id)?.label || id)
        .join(", ");
      const msg =
        mode === "schedule" && res.scheduled_at
          ? `🗓 Запланировано на ${new Date(res.scheduled_at).toLocaleString()} (${names})`
          : `✅ Опубликовано в ${names}`;
      onPublished(res.clip || null, msg);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSubmitting(false);
    }
  };

  const accFor = (platform: string) =>
    accounts.filter((a) => a.platform === platform);

  return (
    <div className="fixed inset-0 z-50 bg-black/75 backdrop-blur-sm flex items-center justify-center p-4">
      <div className="w-full max-w-xl rounded-2xl border border-[#2A3045] bg-[#13161F] shadow-2xl flex flex-col overflow-hidden">
        {/* Header */}
        <div className="px-4 py-3 border-b border-[#232838] flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Send className="w-4 h-4 text-emerald-400" />
            <span className="text-sm font-semibold text-white">
              Публикация клипа #{clip.index_num + 1}
            </span>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="p-1 rounded-lg text-slate-400 hover:text-white hover:bg-[#1E2333] transition"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-4 space-y-3.5 max-h-[75vh] overflow-y-auto">
          {/* Platforms */}
          <div className="space-y-1.5">
            <div className="flex items-center justify-between">
              <label className="text-xs font-medium text-slate-300">
                Платформы Zernio
              </label>
              <button
                type="button"
                disabled={loadingAccs}
                onClick={() => loadAccounts(true)}
                className="flex items-center gap-1 text-[11px] text-slate-400 hover:text-slate-200 transition"
              >
                <RefreshCw className={`w-3 h-3 ${loadingAccs ? "animate-spin" : ""}`} />
                Обновить аккаунты
              </button>
            </div>

            <div className="grid grid-cols-2 gap-2">
              {PLATFORM_META.map((p) => {
                const list = accFor(p.id);
                const active = selected.includes(p.id);
                const connected = list.length > 0;
                return (
                  <button
                    key={p.id}
                    type="button"
                    onClick={() => togglePlatform(p.id)}
                    className={`p-2.5 rounded-xl border text-left transition ${
                      active
                        ? "bg-emerald-500/15 border-emerald-500/60 text-white"
                        : "bg-[#0D0F14] border-[#232838] text-slate-400 hover:text-slate-200"
                    }`}
                  >
                    <div className="flex items-center justify-between text-xs font-semibold">
                      <span>
                        {p.badge} {p.label}
                      </span>
                      {active && <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400" />}
                    </div>
                    <div className="text-[11px] mt-0.5 truncate text-slate-400">
                      {connected
                        ? list.map((a) => `@${a.username || a.display_name}`).join(", ")
                        : "Не подключён в Zernio"}
                    </div>
                  </button>
                );
              })}
            </div>
            {accountsErr && (
              <p className="text-[11px] text-amber-400">{accountsErr}</p>
            )}
          </div>

          {/* YouTube Shorts Title */}
          <div className="space-y-1">
            <div className="flex items-center justify-between text-xs">
              <label className="font-medium text-slate-300">
                Заголовок (для YouTube Shorts)
              </label>
              <span className="text-[11px] text-slate-500">{title.length}/100</span>
            </div>
            <input
              type="text"
              maxLength={100}
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="Цепляющий заголовок Shorts"
              className="w-full px-3 py-2 rounded-xl bg-[#0D0F14] border border-[#232838] focus:border-violet-500 text-xs text-slate-100 outline-none"
            />
          </div>

          {/* Caption */}
          <div className="space-y-1">
            <div className="flex items-center justify-between">
              <label className="text-xs font-medium text-slate-300">
                Описание и хэштеги
              </label>
              <button
                type="button"
                disabled={genLoading}
                onClick={handleGenerateCaption}
                className="flex items-center gap-1 px-2 py-1 rounded-lg text-[11px] bg-violet-600/20 hover:bg-violet-600/35 border border-violet-500/40 text-violet-200 transition disabled:opacity-50"
              >
                {genLoading ? (
                  <Loader2 className="w-3 h-3 animate-spin" />
                ) : (
                  <Sparkles className="w-3 h-3" />
                )}
                Подпись (ИИ)
              </button>
            </div>
            <textarea
              rows={3}
              value={caption}
              onChange={(e) => setCaption(e.target.value)}
              placeholder="Текст подписи и #shorts #reels"
              className="w-full px-3 py-2 rounded-xl bg-[#0D0F14] border border-[#232838] focus:border-violet-500 text-xs text-slate-100 outline-none resize-none"
            />
          </div>

          {/* Publish Timing */}
          <div className="space-y-2 pt-1 border-t border-[#232838]">
            <label className="text-xs font-medium text-slate-300 block">
              Когда опубликовать
            </label>
            <div className="grid grid-cols-2 gap-1.5 bg-[#0D0F14] p-1 rounded-xl border border-[#232838]">
              <button
                type="button"
                onClick={() => setMode("now")}
                className={`py-1.5 rounded-lg text-xs font-medium transition ${
                  mode === "now"
                    ? "bg-emerald-600 text-white"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                Сейчас
              </button>
              <button
                type="button"
                onClick={() => setMode("schedule")}
                className={`py-1.5 rounded-lg text-xs font-medium flex items-center justify-center gap-1.5 transition ${
                  mode === "schedule"
                    ? "bg-violet-600 text-white"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                <CalendarClock className="w-3.5 h-3.5" />
                Отложить (по времени)
              </button>
            </div>

            {mode === "schedule" && (
              <div className="space-y-2 pt-1">
                <div className="flex flex-wrap gap-1.5">
                  {[
                    { label: "+1 ч", value: () => presetOffsetHours(1) },
                    { label: "+3 ч", value: () => presetOffsetHours(3) },
                    { label: "+6 ч", value: () => presetOffsetHours(6) },
                    { label: "Завтра 12:00", value: () => presetTomorrowHour(12) },
                    { label: "Завтра 18:00", value: () => presetTomorrowHour(18) },
                  ].map((p) => (
                    <button
                      key={p.label}
                      type="button"
                      onClick={() => setScheduleInput(p.value())}
                      className="px-2.5 py-1 rounded-lg text-[11px] bg-[#1A1E2B] hover:bg-[#252C40] border border-[#2B3248] text-slate-200 transition"
                    >
                      {p.label}
                    </button>
                  ))}
                </div>
                <input
                  type="datetime-local"
                  value={scheduleInput}
                  onChange={(e) => setScheduleInput(e.target.value)}
                  className="w-full px-3 py-2 rounded-xl bg-[#0D0F14] border border-[#232838] focus:border-violet-500 text-xs text-slate-100 outline-none"
                />
              </div>
            )}
          </div>

          {clip.published && clip.published.length > 0 && (
            <div className="rounded-xl bg-[#0D0F14] border border-[#232838] px-3 py-2 space-y-1">
              <div className="text-[11px] font-medium text-slate-400">История публикаций клипа:</div>
              {clip.published.map((rec, idx) => (
                <div key={idx} className="text-[11px] text-slate-300 flex items-center justify-between">
                  <span>{rec.platforms.join(" + ")}</span>
                  <span className="text-slate-400">
                    {rec.scheduled_at
                      ? `🗓 ${new Date(rec.scheduled_at).toLocaleString()}`
                      : `✅ ${new Date(rec.created_at).toLocaleString()}`}
                  </span>
                </div>
              ))}
            </div>
          )}

          {error && (
            <div className="text-xs text-red-400 bg-red-950/30 border border-red-900/40 rounded-lg px-3 py-2">
              {error}
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="px-4 py-3 border-t border-[#232838] bg-[#13161F] flex items-center justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            className="px-3.5 py-1.5 rounded-lg text-xs font-medium bg-[#1A1E2B] hover:bg-[#23283A] border border-[#2B3248] text-slate-300 transition"
          >
            Отмена
          </button>
          <button
            type="button"
            disabled={submitting}
            onClick={handleSubmit}
            className={`flex items-center gap-1.5 px-4 py-1.5 rounded-lg text-xs font-semibold text-white transition disabled:opacity-50 ${
              mode === "schedule"
                ? "bg-violet-600 hover:bg-violet-500"
                : "bg-emerald-600 hover:bg-emerald-500"
            }`}
          >
            {submitting ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
            ) : mode === "schedule" ? (
              <CalendarClock className="w-3.5 h-3.5" />
            ) : (
              <Send className="w-3.5 h-3.5" />
            )}
            {mode === "schedule" ? "Запланировать" : "Опубликовать"}
          </button>
        </div>
      </div>
    </div>
  );
};
