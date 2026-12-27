import { useDialog } from "../hooks/useDialog";
import React, { useEffect, useState } from "react";
import { CalendarClock, CheckCircle2, Loader2, RefreshCw, Send, Sparkles, X } from "lucide-react";
import { api } from "../api";
import type { Clip, ZernioAccount } from "../types";

interface Props {
  clip: Clip | null;
  onClose: () => void;
  onPublished: (updatedClip: Clip | null, summary: string) => void;
  onOpenSettings?: () => void;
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

export const PublishModal: React.FC<Props> = ({ clip, onClose, onPublished, onOpenSettings }) => {
  const [accounts, setAccounts] = useState<ZernioAccount[]>([]);
  const [accountsErr, setAccountsErr] = useState("");
  const [loadingAccs, setLoadingAccs] = useState(false);

  const [accountId, setAccountId] = useState<string>("");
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

  useEffect(() => {
    if (!clip) return;
    const baseTitle = (clip.title || `Клип #${clip.index_num + 1}`).slice(0, 120);
    setCaption(`${baseTitle}\n#reels #тренды`);
    setMode("now");
    setScheduleInput(presetOffsetHours(3));
    setError("");
    loadAccounts(false);
  }, [clip]);

  const dialogRef = useDialog(Boolean(clip), () => { if (!submitting) onClose(); });
  if (!clip) return null;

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
    if (accounts.length === 0) {
      setError("Instagram-аккаунт не подключён в Zernio.");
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
      const selectedAcc = accounts.find((a) => a.id === accountId) || accounts[0];
      const res = await api.publishClip(clip.id, {
        platforms: ["instagram"],
        account_id: selectedAcc?.id || null,
        title: (clip.title || `Клип #${clip.index_num + 1}`).slice(0, 100),
        caption: caption.trim(),
        schedule_at: scheduleIso,
      });
      const accTag = selectedAcc ? ` (@${selectedAcc.username || selectedAcc.display_name})` : "";
      const msg =
        mode === "schedule" && res.scheduled_at
          ? `Reels запланирован на ${new Date(res.scheduled_at).toLocaleString()}${accTag}`
          : `Опубликовано в Instagram Reels${accTag}`;
      onPublished(res.clip || null, msg);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4">
      <div ref={dialogRef} role="dialog" aria-modal="true" aria-label="Публикация клипа" className="w-full max-w-xl max-h-[calc(var(--ui-vh)-32px)] rounded-2xl border border-line-strong bg-bg1 shadow-none flex flex-col overflow-hidden modal-surface">
        {/* Header */}
        <div className="px-4 py-3 border-b border-line flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Send className="w-4 h-4 text-text2" />
            <span className="text-sm font-semibold text-text">
              Публикация клипа #{clip.index_num + 1} в Instagram Reels
            </span>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Закрыть"
            className="p-1 rounded-lg text-text2 hover:text-text hover:bg-raised transition"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-4 space-y-3.5 min-h-0 overflow-y-auto">
          {/* Instagram Account */}
          <div className="space-y-1.5">
            <div className="flex items-center justify-between">
              <label className="text-[13px] font-medium text-text2">
                Instagram Reels (Zernio)
              </label>
              <button
                type="button"
                disabled={loadingAccs}
                onClick={() => loadAccounts(true)}
                className="flex items-center gap-1 text-[13px] text-text2 hover:text-text transition"
              >
                <RefreshCw className={`w-3 h-3 ${loadingAccs ? "animate-spin" : ""}`} />
                Обновить аккаунты
              </button>
            </div>

            {accounts.length > 0 ? (
              <div className="space-y-1.5">
                {accounts.length === 1 ? (
                  <div className="p-2.5 rounded-xl border bg-card border-line text-text flex items-center justify-between text-[13px]">
                    <span className="font-semibold">
                      @{accounts[0].username || accounts[0].display_name}
                    </span>
                    <CheckCircle2 className="w-4 h-4 text-text2" />
                  </div>
                ) : (
                  <select
                    value={accountId}
                    onChange={(e) => setAccountId(e.target.value)}
                    className="w-full px-3 py-2 rounded-xl bg-bg0 border border-line focus:border-accent text-[13px] text-text outline-none"
                  >
                    {accounts.map((a) => (
                      <option key={a.id} value={a.id}>
                        @{a.username || a.display_name}
                      </option>
                    ))}
                  </select>
                )}
              </div>
            ) : (
              <div className="p-3 rounded-xl border border-line bg-card text-[13px] text-text2 flex items-center justify-between gap-2">
                <span>
                  {accountsErr || "Instagram-аккаунт не подключён в Zernio. Добавьте ZERNIO_API_KEY в Настройках."}
                </span>
                {onOpenSettings && (
                  <button
                    type="button"
                    onClick={() => {
                      onClose();
                      onOpenSettings();
                    }}
                    className="shrink-0 px-2.5 py-1 rounded-lg bg-card hover:bg-card border border-line text-[13px] font-medium text-text2 transition"
                  >
                    Настройки Zernio
                  </button>
                )}
              </div>
            )}

            <p className="text-[13px] text-text2 leading-relaxed">
              YouTube Shorts и TikTok лучше загружать вручную (напрямую через приложение/студию) — так алгоритмы дают максимальные просмотры.
            </p>
          </div>

          {/* Caption */}
          <div className="space-y-1">
            <div className="flex items-center justify-between">
              <label className="text-[13px] font-medium text-text2">
                Описание и хэштеги Reels
              </label>
              <button
                type="button"
                disabled={genLoading}
                onClick={handleGenerateCaption}
                className="flex items-center gap-1 px-2 py-1 rounded-lg text-[13px] bg-card hover:bg-raised border border-line-strong text-text transition disabled:opacity-50"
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
              placeholder="Текст подписи и #reels #тренды"
              className="w-full px-3 py-2 rounded-xl bg-bg0 border border-line focus:border-accent text-[13px] text-text outline-none resize-none"
            />
          </div>

          {/* Publish Timing */}
          <div className="space-y-2 pt-1 border-t border-line">
            <label className="text-[13px] font-medium text-text2 block">
              Когда опубликовать
            </label>
            <div className="grid grid-cols-2 gap-1.5 bg-bg0 p-1 rounded-xl border border-line">
              <button
                type="button"
                onClick={() => setMode("now")}
                className={`py-1.5 rounded-lg text-[13px] font-medium transition ${
 mode === "now"
 ? "bg-card text-text"
 : "text-text2 hover:text-text"
 }`}
              >
                Сейчас
              </button>
              <button
                type="button"
                onClick={() => setMode("schedule")}
                className={`py-1.5 rounded-lg text-[13px] font-medium flex items-center justify-center gap-1.5 transition ${
 mode === "schedule"
 ? "bg-cta text-cta-ink"
 : "text-text2 hover:text-text"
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
                      className="px-2.5 py-1 rounded-lg text-[13px] bg-card hover:bg-raised border border-line-strong text-text transition"
                    >
                      {p.label}
                    </button>
                  ))}
                </div>
                <input
                  type="datetime-local"
                  value={scheduleInput}
                  onChange={(e) => setScheduleInput(e.target.value)}
                  className="w-full px-3 py-2 rounded-xl bg-bg0 border border-line focus:border-accent text-[13px] text-text outline-none"
                />
              </div>
            )}
          </div>

          {clip.published && clip.published.length > 0 && (
            <div className="rounded-xl bg-bg0 border border-line px-3 py-2 space-y-1">
              <div className="text-[13px] font-medium text-text2">История публикаций клипа:</div>
              {clip.published.map((rec, idx) => (
                <div key={idx} className="text-[13px] text-text2 flex items-center justify-between">
                  <span>{(Array.isArray(rec.platforms) ? rec.platforms : ["instagram"]).join(" + ")}</span>
                  <span className="text-text2">
                    {rec.scheduled_at
                      ? `${new Date(rec.scheduled_at).toLocaleString()}`
                      : rec.created_at
                        ? `${new Date(rec.created_at).toLocaleString()}`
                        : "Опубликовано"}
                  </span>
                </div>
              ))}
            </div>
          )}

          {error && (
            <div className="text-[13px] text-danger bg-card border border-line rounded-lg px-3 py-2">
              {error}
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="px-4 py-3 border-t border-line bg-bg1 flex items-center justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            className="px-3.5 py-1.5 rounded-lg text-[13px] font-medium bg-card hover:bg-raised border border-line-strong text-text2 transition"
          >
            Отмена
          </button>
          <button
            type="button"
            disabled={submitting}
            onClick={handleSubmit}
            className={`flex items-center gap-1.5 px-4 py-1.5 rounded-lg text-[13px] font-semibold text-text transition disabled:opacity-50 ${
 mode === "schedule"
 ? "bg-cta hover:bg-cta-hover text-cta-ink"
 : "bg-cta hover:bg-cta-hover text-cta-ink"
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
