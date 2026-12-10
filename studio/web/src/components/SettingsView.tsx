import React, { useCallback, useEffect, useRef, useState } from "react";
import { Check, CheckCircle2, ChevronDown, Copy, Cpu, ExternalLink, Eye, EyeOff, FolderUp, HardDrive, KeyRound, Loader2, LogOut, Play, RefreshCw, Save, Send, Square, Trash2, Wrench, X } from "lucide-react";
import { api, nativePickFile, nativePickFolder } from "../api";
import type { CacheStats, HealthInfo, ModelsListResponse, RepairResult, RepairStatus, StudioSettings, ZernioAccount } from "../types";
import { HelpTip } from "./HelpTip";
import { CudaCard } from "./CudaCard";
import { VulkanCard } from "./VulkanCard";

interface Props {
  health: HealthInfo | null;
  onHealthRefresh: (refreshHw?: boolean) => Promise<HealthInfo | null | void>;
}

const PERF_MODES: Array<{
  id: StudioSettings["PERFORMANCE_MODE"];
  label: string;
  hint: string;
}> = [
  { id: "auto", label: "Авто", hint: "Подбирает баланс под ваше железо и RAM" },
  { id: "balanced", label: "Сбалансированный (GPU + CPU)", hint: "Речь на CPU+RAM, видео на GPU (снижен приоритет)" },
  { id: "quiet", label: "Тихий (фон)", hint: "Низкий приоритет, до 50% потоков, 1 поток рендера" },
  { id: "max", label: "Максимум", hint: "Полная мощность GPU и CPU без ограничений" },
];

export const SettingsView: React.FC<Props> = ({ health, onHealthRefresh }) => {
  const [form, setForm] = useState<StudioSettings | null>(null);
  const [saving, setSaving] = useState(false);
  const [savedMsg, setSavedMsg] = useState("");
  const [errMsg, setErrMsg] = useState("");
  const [ytLoading, setYtLoading] = useState(false);
  const [ytAuthBusy, setYtAuthBusy] = useState(false);
  const [ytMsg, setYtMsg] = useState("");
  const [ytErr, setYtErr] = useState("");
  const [botBusy, setBotBusy] = useState(false);
  const [showZernioKey, setShowZernioKey] = useState(false);
  const [zernioBusy, setZernioBusy] = useState(false);
  const [zernioAccounts, setZernioAccounts] = useState<ZernioAccount[]>([]);
  const [zernioStatusMsg, setZernioStatusMsg] = useState("");
  const [cacheStats, setCacheStats] = useState<CacheStats | null>(null);
  const [cacheBusy, setCacheBusy] = useState(false);
  const [cacheMsg, setCacheMsg] = useState("");
  const [copiedBotHandle, setCopiedBotHandle] = useState<string | null>(null);
  const [proxyTesting, setProxyTesting] = useState(false);
  const [proxyTestMsg, setProxyTestMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [diagCopying, setDiagCopying] = useState(false);
  const [diagCopied, setDiagCopied] = useState(false);
  const [sysChecking, setSysChecking] = useState(false);
  const [sysCheckProgress, setSysCheckProgress] = useState<{ pct: number; stage: string } | null>(null);
  const [sysCheckResult, setSysCheckResult] = useState<{ ok: boolean; text: string } | null>(null);
  const [repairBusy, setRepairBusy] = useState(false);
  const [repairStatus, setRepairStatus] = useState<RepairStatus | null>(null);
  const [repairResult, setRepairResult] = useState<RepairResult | null>(null);
  const [modelsInfo, setModelsInfo] = useState<ModelsListResponse | null>(null);
  const [modelBusyKey, setModelBusyKey] = useState<string | null>(null);
  const copyTimerRef = useRef<number | null>(null);
  const savedTimerRef = useRef<number | null>(null);
  const sysCheckTimerRef = useRef<number | null>(null);
  const repairPollRef = useRef<number | null>(null);

  const stopRepairPolling = useCallback(() => {
    if (repairPollRef.current !== null) {
      window.clearInterval(repairPollRef.current);
      repairPollRef.current = null;
    }
  }, []);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current);
      if (savedTimerRef.current !== null) window.clearTimeout(savedTimerRef.current);
      if (sysCheckTimerRef.current !== null) window.clearTimeout(sysCheckTimerRef.current);
      stopRepairPolling();
    };
  }, [stopRepairPolling]);

  const handleCopyBotHandle = (handle: string) => {
    try {
      void navigator.clipboard.writeText(handle);
    } catch {
      /* ignore clipboard fallback */
    }
    setCopiedBotHandle(handle);
    setTimeout(() => {
      setCopiedBotHandle((cur) => (cur === handle ? null : cur));
    }, 1500);
  };

  const load = async () => {
    try {
      const [res, st, mods] = await Promise.all([
        api.getSettings(),
        api.getCacheStats().catch(() => null),
        api.getModels().catch(() => null),
      ]);
      setForm(res.settings);
      if (st) setCacheStats(st);
      if (mods) setModelsInfo(mods);
    } catch (e) {
      setErrMsg((e as Error).message);
    }
  };

  const hasDownloadingModels = Boolean(
    modelBusyKey !== null || modelsInfo?.models.some((m) => m.status === "downloading")
  );

  useEffect(() => {
    if (!modelsInfo?.models.some((m) => m.status === "downloading")) return;
    const t = window.setInterval(() => {
      api.getModels().then((m) => setModelsInfo(m)).catch(() => {});
    }, 800);
    return () => window.clearInterval(t);
  }, [modelsInfo]);

  const startRepairPolling = useCallback(() => {
    stopRepairPolling();
    repairPollRef.current = window.setInterval(() => {
      void api
        .repairStatus()
        .then(async (st) => {
          setRepairStatus(st);
          setRepairResult({ ok: Boolean(st.ok), steps: st.steps || [] });
          if (!st.running) {
            stopRepairPolling();
            setRepairBusy(false);
            if (st.error) {
              setErrMsg(st.error);
            } else {
              await onHealthRefresh(true);
            }
          }
        })
        .catch(() => {
          /* ignore transient poll error */
        });
    }, 450);
  }, [onHealthRefresh, stopRepairPolling]);

  useEffect(() => {
    load();
    void api
      .repairStatus()
      .then((st) => {
        if (st.running) {
          setRepairStatus(st);
          setRepairResult({ ok: Boolean(st.ok), steps: st.steps || [] });
          setRepairBusy(true);
          startRepairPolling();
        }
      })
      .catch(() => {});
  }, [startRepairPolling]);

  if (!form) {
    return (
      <div className="flex-1 p-6 bg-[#09090B] text-sm text-slate-400">
        Загрузка настроек…
      </div>
    );
  }

  const updateField = <K extends keyof StudioSettings>(key: K, val: StudioSettings[K]) => {
    setForm((prev) => (prev ? { ...prev, [key]: val } : prev));
  };

  const handleClearSecret = async (
    key: "ZERNIO_API_KEY" | "TG_BOT_TOKEN"
  ) => {
    setSaving(true);
    setErrMsg("");
    try {
      const res = await api.saveSettings({ [`clear_${key}`]: true });
      setForm(res.settings);
      await onHealthRefresh(false);
      setSavedMsg("Ключ очищен");
      setTimeout(() => setSavedMsg(""), 3000);
    } catch (e) {
      setErrMsg((e as Error).message);
    } finally {
      setSaving(false);
    }
  };

  const handleSave = async () => {
    setSaving(true);
    setSavedMsg("");
    setErrMsg("");
    try {
      const res = await api.saveSettings({
        TG_BOT_TOKEN: form.TG_BOT_TOKEN,
        TG_ALLOWED_USER_IDS: form.TG_ALLOWED_USER_IDS,
        ZERNIO_API_KEY: form.ZERNIO_API_KEY,
        STORAGE_ROOT: form.STORAGE_ROOT,
        OUTPUT_DIR: form.OUTPUT_DIR,
        SOURCE_CACHE_MAX_GB: form.SOURCE_CACHE_MAX_GB ?? "20",
        SOURCE_CACHE_TTL_DAYS: form.SOURCE_CACHE_TTL_DAYS ?? "7",
        YTDLP_COOKIES_BROWSER: form.YTDLP_COOKIES_BROWSER,
        YTDLP_COOKIES_FILE: form.YTDLP_COOKIES_FILE,
        YTDLP_MAX_QUALITY: form.YTDLP_MAX_QUALITY || "1080p",
        YTDLP_AUTO_VOD_MINUTES: form.YTDLP_AUTO_VOD_MINUTES ?? "25",
        CUSTOM_PROXY: form.CUSTOM_PROXY ?? "",
        WHISPER_MODEL: form.WHISPER_MODEL || "auto",
        PERFORMANCE_MODE: form.PERFORMANCE_MODE,
      });
      setForm(res.settings);
      await onHealthRefresh(false);
      setSavedMsg("Настройки сохранены в .env");
      setTimeout(() => setSavedMsg(""), 3500);
    } catch (e) {
      setErrMsg((e as Error).message);
    } finally {
      setSaving(false);
    }
  };

  const handleUpdateYtdlp = async () => {
    setYtLoading(true);
    setYtMsg("");
    setYtErr("");
    try {
      const res = await api.updateYtdlp();
      await onHealthRefresh();
      setYtMsg(`✅ Загрузчик yt-dlp обновлён до ${res.version}`);
    } catch (e) {
      setYtErr((e as Error).message);
    } finally {
      setYtLoading(false);
    }
  };

  const handleTestProxy = async () => {
    setProxyTesting(true);
    setProxyTestMsg(null);
    try {
      const res = await api.testProxy(form?.CUSTOM_PROXY || "");
      const used = res.proxy ? `через ${res.proxy}` : "напрямую";
      setProxyTestMsg({
        ok: res.ok,
        text: res.ok
          ? `YouTube доступен (${used}, ${res.detail})`
          : `YouTube недоступен (${used}): ${res.detail}`,
      });
    } catch (e) {
      setProxyTestMsg({ ok: false, text: (e as Error).message });
    } finally {
      setProxyTesting(false);
    }
  };

  const handleCopyDiagnostics = async () => {
    setDiagCopying(true);
    setErrMsg("");
    try {
      const res = await api.getDiagnosticsReport();
      await navigator.clipboard.writeText(res.report);
      setDiagCopied(true);
      setTimeout(() => setDiagCopied(false), 2500);
    } catch (e) {
      setErrMsg((e as Error).message);
    } finally {
      setDiagCopying(false);
    }
  };

  const handleCheckSystem = async () => {
    if (sysChecking) return;
    if (sysCheckTimerRef.current !== null) {
      window.clearTimeout(sysCheckTimerRef.current);
      sysCheckTimerRef.current = null;
    }
    setSysChecking(true);
    setSysCheckResult(null);
    setSysCheckProgress({ pct: 25, stage: "Проверка FFmpeg, кодеров и железа…" });
    try {
      const fresh = (await onHealthRefresh(true)) || null;
      setSysCheckProgress({ pct: 80, stage: "Обновление статуса…" });
      const [mods, st] = await Promise.all([
        api.getModels().catch(() => null),
        api.getCacheStats().catch(() => null),
      ]);
      if (mods) setModelsInfo(mods);
      if (st) setCacheStats(st);
      setSysCheckProgress({ pct: 100, stage: "Готово" });
      const effective = fresh || health;
      if (fresh) {
        const hhmm = new Date().toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
        const ffLabel = fresh.ffmpeg_ok ? "FFmpeg OK" : "FFmpeg не найден";
        const encLabel = fresh.encoder_badge || (fresh.nvenc ? "NVENC" : "CPU");
        setSysCheckResult({
          ok: Boolean(fresh.ffmpeg_ok),
          text: `Система проверена · ${ffLabel} · ${encLabel} · ${hhmm}`,
        });
      } else if (effective) {
        setSysCheckResult({
          ok: false,
          text: "Не удалось перепроверить систему — проверьте связь с сервером студии",
        });
      } else {
        setSysCheckResult({ ok: false, text: "Не удалось получить статус системы" });
      }
      sysCheckTimerRef.current = window.setTimeout(() => {
        setSysCheckResult(null);
        sysCheckTimerRef.current = null;
      }, 5000);
    } catch (e) {
      setSysCheckResult({
        ok: false,
        text: (e as Error).message || "Ошибка проверки системы",
      });
      sysCheckTimerRef.current = window.setTimeout(() => {
        setSysCheckResult(null);
        sysCheckTimerRef.current = null;
      }, 6000);
    } finally {
      setSysChecking(false);
      setSysCheckProgress(null);
    }
  };

  const handleRepairSystem = async () => {
    setRepairBusy(true);
    setErrMsg("");
    setRepairResult(null);
    setRepairStatus(null);
    try {
      const st = await api.repairStart();
      setRepairStatus(st);
      setRepairResult({ ok: Boolean(st.ok), steps: st.steps || [] });
      if (st.running) {
        startRepairPolling();
      } else {
        setRepairBusy(false);
        if (st.error) {
          setErrMsg(st.error);
        } else {
          await onHealthRefresh(true);
        }
      }
    } catch (e) {
      setErrMsg((e as Error).message);
      setRepairBusy(false);
    }
  };

  const handleToggleBot = async () => {
    setBotBusy(true);
    setErrMsg("");
    try {
      if (health?.bot_running) {
        await api.stopBot();
      } else {
        await handleSave();
        await api.startBot();
      }
      await onHealthRefresh();
    } catch (e) {
      setErrMsg((e as Error).message);
    } finally {
      setBotBusy(false);
    }
  };

  const handleSelectPerfMode = async (mode: StudioSettings["PERFORMANCE_MODE"]) => {
    updateField("PERFORMANCE_MODE", mode);
    try {
      const res = await api.saveSettings({ PERFORMANCE_MODE: mode });
      setForm(res.settings);
      await onHealthRefresh(false);
    } catch (e) {
      setErrMsg((e as Error).message);
    }
  };

  const handleCheckZernio = async () => {
    setZernioBusy(true);
    setZernioStatusMsg("");
    try {
      // Save key if the user pasted a fresh value before verifying
      if (form.ZERNIO_API_KEY && !form.ZERNIO_API_KEY.includes("*")) {
        const saved = await api.saveSettings({ ZERNIO_API_KEY: form.ZERNIO_API_KEY });
        setForm(saved.settings);
      }
      const res = await api.getPublishAccounts(true);
      const igList = (res.accounts || []).filter((a) => a.platform === "instagram");
      setZernioAccounts(igList);
      await onHealthRefresh(false);
      if (igList.length > 0) {
        setZernioStatusMsg(
          `Подключено: ${igList.map((a) => `@${a.username || a.display_name}`).join(", ")}`
        );
      } else {
        setZernioStatusMsg(
          res.error || "Ключ проверен, но Instagram-аккаунты пока не подключены в Zernio."
        );
      }
    } catch (e) {
      setZernioStatusMsg((e as Error).message);
    } finally {
      setZernioBusy(false);
    }
  };

  const hw = health?.hardware;

  const renderSecret = (
    value: string,
    saved: boolean | undefined,
    placeholder: string,
    onChange: (v: string) => void,
    onClear: () => void
  ) => (
    <div className="flex gap-1.5">
      <input
        type="password"
        value={(value || "").includes("•") ? "" : value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={saved ? `Ключ сохранён (${value || "••••"}) — введите новый для замены` : placeholder}
        className="flex-1 bg-[#09090B] border border-white/[0.07] rounded-lg px-3 py-2 text-xs text-slate-100"
      />
      {saved && (
        <button
          type="button"
          disabled={saving}
          onClick={onClear}
          className="px-2.5 rounded-lg bg-[#09090B] hover:bg-[#18181B] border border-white/[0.07] text-[11px] text-slate-300 hover:text-[#E57373]"
          title="Очистить сохранённый ключ"
        >
          Очистить
        </button>
      )}
    </div>
  );

  return (
    <div className="flex-1 overflow-y-auto p-6 bg-[#09090B]">
      <div className="max-w-4xl mx-auto space-y-4">
        <div className="flex items-center justify-between">
          <div>
            <h1 className="text-lg font-bold text-white">Настройки boCut Studio</h1>
            <p className="text-xs text-slate-400">
              Локальный режим работает без ключей. API-ключи и бот — опционально.
            </p>
          </div>
          <button
            type="button"
            disabled={sysChecking}
            onClick={() => void handleCheckSystem()}
            className="px-3 py-1.5 rounded-xl bg-[#111113] hover:bg-[#18181B] border border-white/[0.07] text-xs text-slate-200 flex items-center gap-1.5 transition disabled:opacity-60"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${sysChecking ? "animate-spin" : ""}`} />
            {sysChecking ? "Проверка системы…" : "Проверить систему"}
          </button>
        </div>

        {(sysCheckProgress || sysCheckResult) && (
          <div className="rounded-xl border border-white/[0.07] bg-[#111113] px-3.5 py-2.5 space-y-1.5">
            {sysCheckProgress ? (
              <>
                <div className="flex items-center justify-between text-[11px] text-[#A1A1AA]">
                  <span className="truncate">{sysCheckProgress.stage}</span>
                  <span className="tabular-nums text-[#F4F4F5]">{sysCheckProgress.pct}%</span>
                </div>
                <div className="h-[3px] w-full rounded-full bg-[#27272A] overflow-hidden">
                  <div
                    className="h-full bg-[#FAFAFA] transition-[width] duration-300"
                    style={{ width: `${sysCheckProgress.pct}%` }}
                  />
                </div>
              </>
            ) : sysCheckResult ? (
              <div className={`text-xs flex items-center gap-1.5 ${sysCheckResult.ok ? "text-[#D4D4D8]" : "text-[#E57373]"}`}>
                {sysCheckResult.ok ? (
                  <CheckCircle2 className="w-3.5 h-3.5 shrink-0" />
                ) : (
                  <X className="w-3.5 h-3.5 shrink-0" />
                )}
                <span>{sysCheckResult.text}</span>
              </div>
            ) : null}
          </div>
        )}

        {/* Status Grid */}
        {health && (
          <div className="grid grid-cols-2 md:grid-cols-4 gap-2.5">
            {[
              { label: "FFmpeg", val: health.ffmpeg_ok ? "OK" : "Не найден", ok: health.ffmpeg_ok },
              {
                label: "Кодировщик",
                val: health.encoder_badge || (health.nvenc ? "NVENC" : "CPU"),
                ok: health.ffmpeg_ok,
              },
              { label: "JS-рантайм", val: health.js_runtime ? health.js_runtime.toUpperCase() : "Нет", ok: Boolean(health.js_runtime) },
              { label: "Zernio (Reels)", val: health.zernio_ok ? "Готов" : "Не настроен", ok: health.zernio_ok },
            ].map((s) => (
              <div key={s.label} className="rounded-xl border border-white/[0.07] bg-[#111113] p-3">
                <div className="text-[11px] text-slate-400">{s.label}</div>
                <div className={`text-xs font-semibold mt-0.5 ${s.ok ? "text-[#D4D4D8]" : "text-[#D4D4D8]"}`}>
                  {s.val}
                </div>
              </div>
            ))}
          </div>
        )}

        {/* Hardware & Performance Mode */}
        <section className="rounded-xl border border-white/[0.07] bg-[#111113] p-4 space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-white flex items-center gap-2">
              <Cpu className="w-4 h-4 text-[#F4F4F5]" />
              Производительность и железо
              <HelpTip title="Режимы нагрузки на ПК">
                <p><strong>Авто:</strong> подбирает оптимальный баланс под ваш CPU, GPU и ОЗУ.</p>
                <p><strong>Сбалансированный:</strong> рендер через видеокарту с пониженным приоритетом.</p>
                <p><strong>Тихий (фон):</strong> использует ≤50% потоков и 1 воркер — ПК не тормозит во время нарезки.</p>
                <p><strong>Максимум:</strong> максимальная скорость без ограничений.</p>
              </HelpTip>
            </h2>
            {hw?.plan?.summary && (
              <span className="text-[11px] font-medium text-[#D4D4D8]">{hw.plan.summary}</span>
            )}
          </div>

          {hw && (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5 text-xs bg-[#09090B] border border-white/[0.07] rounded-xl p-3">
              <div>
                <div className="text-[10px] uppercase tracking-wider text-slate-500">Процессор</div>
                <div className="text-slate-200 font-medium truncate" title={hw.cpu_name}>
                  {hw.cpu_name} ({hw.cpu_physical_cores} яд. / {hw.cpu_logical_cores} пот.)
                </div>
              </div>
              <div>
                <div className="text-[10px] uppercase tracking-wider text-slate-500">Оперативная память</div>
                <div className="text-slate-200 font-medium">
                  Свободно {hw.ram_available_gb} из {hw.ram_total_gb} ГБ RAM
                </div>
              </div>
              <div>
                <div className="text-[10px] uppercase tracking-wider text-slate-500">Видеокарта</div>
                <div className="text-slate-200 font-medium truncate">
                  {hw.gpu_name
                    ? hw.gpu_vram_total_gb > 0
                      ? hw.gpu_vram_free_gb > 0
                        ? `${hw.gpu_name} (${hw.gpu_vram_free_gb.toFixed(1)}/${hw.gpu_vram_total_gb.toFixed(1)} ГБ VRAM)`
                        : `${hw.gpu_name} (${hw.gpu_vram_total_gb.toFixed(1)} ГБ VRAM)`
                      : hw.gpu_name
                    : "Встроенная графика / только CPU"}
                </div>
              </div>
              <div>
                <div className="text-[10px] uppercase tracking-wider text-slate-500">Энкодеры FFmpeg</div>
                <div className="flex flex-wrap gap-1 mt-0.5">
                  {hw.encoder_badges.map((b) => (
                    <span
                      key={b}
                      className="px-1.5 py-0.5 rounded bg-[#181C27] border border-[#262C3F] text-[10px] text-slate-200"
                    >
                      {b}
                    </span>
                  ))}
                </div>
              </div>
            </div>
          )}

          <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
            {PERF_MODES.map((m) => {
              const active = (form.PERFORMANCE_MODE || "auto") === m.id;
              return (
                <button
                  key={m.id}
                  type="button"
                  onClick={() => handleSelectPerfMode(m.id)}
                  className={`p-2.5 rounded-xl border text-left transition ${
                    active
                      ? "bg-[#18181B] border-white/[0.16] text-white"
                      : "bg-[#09090B] border-white/[0.07] text-slate-400 hover:text-slate-200"
                  }`}
                >
                  <div className="text-xs font-semibold">{m.label}</div>
                  <div className="text-[10px] text-slate-400 mt-0.5 leading-snug">{m.hint}</div>
                </button>
              );
            })}
          </div>

          {hw?.plan && (
            <div className="text-[11px] text-slate-300 flex flex-wrap items-center justify-between gap-2">
              <span>
                Текущее распределение: <strong className="text-white">{hw.plan.summary}</strong>
                {hw.plan.ffmpeg_threads > 0 ? ` · потоки FFmpeg ≤ ${hw.plan.ffmpeg_threads}` : ""}
                {hw.plan.below_normal ? " · пониженный приоритет" : ""}
                {` · воркеров: ${hw.plan.workers}`}
              </span>
              {hw.plan.ram_warning && (
                <span className="text-[#D4D4D8]">{hw.plan.ram_warning}</span>
              )}
            </div>
          )}
        </section>

        {/* Instagram Reels / Zernio */}
        <section className="rounded-xl border border-white/[0.07] bg-[#111113] p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-white flex items-center gap-2">
              <Send className="w-4 h-4 text-[#F4F4F5]" />
              Автопостинг Instagram Reels (Zernio)
            </h2>
            <span
              className={`text-[11px] font-medium px-2 py-0.5 rounded-full border ${
                zernioAccounts.length > 0
                  ? "bg-[#18181B] border-white/[0.12] text-[#D4D4D8]"
                  : health?.zernio_ok
                  ? "bg-[#18181B] border-white/[0.12] text-[#D4D4D8]"
                  : "bg-[#18181B] border-white/[0.12] text-[#D4D4D8]"
              }`}
            >
              {zernioAccounts.length > 0
                ? `Подключён ${zernioAccounts.map((a) => `@${a.username || a.display_name}`).join(", ")}`
                : health?.zernio_ok
                ? "Ключ активен"
                : "Не настроен"}
            </span>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-3 gap-3 items-end">
            <div className="md:col-span-2">
              <label className="block text-[11px] text-slate-400 mb-1">
                ZERNIO_API_KEY{" "}
                {(form.ZERNIO_API_KEY_SET || form.ZERNIO_API_KEY_configured) && (
                  <span className="text-[#D4D4D8]">· сохранён</span>
                )}
              </label>
              <div className="flex gap-1.5">
                <input
                  type={showZernioKey ? "text" : "password"}
                  value={(form.ZERNIO_API_KEY || "").includes("•") ? "" : form.ZERNIO_API_KEY || ""}
                  onChange={(e) => updateField("ZERNIO_API_KEY", e.target.value)}
                  placeholder={
                    (form.ZERNIO_API_KEY_SET || form.ZERNIO_API_KEY_configured)
                      ? `Ключ сохранён (${form.ZERNIO_API_KEY || "••••"}) — введите новый для замены`
                      : "Вставьте API-ключ Zernio (zk_…)"
                  }
                  className="flex-1 bg-[#09090B] border border-white/[0.07] rounded-lg px-3 py-2 text-xs text-slate-100 outline-none focus:border-white/[0.12]"
                />
                <button
                  type="button"
                  onClick={() => setShowZernioKey((v) => !v)}
                  className="px-2.5 rounded-lg bg-[#09090B] border border-white/[0.07] text-slate-400 hover:text-white"
                  title={showZernioKey ? "Скрыть ключ" : "Показать ключ"}
                >
                  {showZernioKey ? <EyeOff className="w-3.5 h-3.5" /> : <Eye className="w-3.5 h-3.5" />}
                </button>
                {(form.ZERNIO_API_KEY_SET || form.ZERNIO_API_KEY_configured) && (
                  <button
                    type="button"
                    disabled={saving}
                    onClick={() => void handleClearSecret("ZERNIO_API_KEY")}
                    className="px-2.5 rounded-lg bg-[#09090B] hover:bg-[#18181B] border border-white/[0.07] text-[11px] text-slate-300 hover:text-[#E57373]"
                    title="Очистить сохранённый ключ"
                  >
                    Очистить
                  </button>
                )}
              </div>
            </div>
            <button
              type="button"
              disabled={zernioBusy}
              onClick={handleCheckZernio}
              className="px-3.5 py-2 rounded-lg bg-white/[0.06] hover:bg-white/[0.06] border border-white/[0.12] text-xs font-medium text-[#F4F4F5] flex items-center justify-center gap-1.5 transition disabled:opacity-50"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${zernioBusy ? "animate-spin" : ""}`} />
              Проверить подключение
            </button>
          </div>

          {zernioStatusMsg && (
            <p
              className={`text-[11px] ${
                zernioAccounts.length > 0 ? "text-[#D4D4D8]" : "text-[#D4D4D8]"
              }`}
            >
              {zernioStatusMsg}
            </p>
          )}

          <div className="rounded-lg bg-[#09090B] border border-white/[0.07] p-3 text-[11px] text-slate-400 space-y-1">
            <div className="text-slate-300 font-medium">Как подключить за 2 минуты:</div>
            <div>1. Зарегистрируйтесь на zernio.com и создайте API-ключ в разделе API Keys.</div>
            <div>2. В личном кабинете Zernio подключите ваш Instagram (Business или Creator).</div>
            <div>3. Вставьте ключ выше и нажмите «Проверить подключение» — Node.js не требуется.</div>
            <div className="text-slate-500 pt-1">
              💡 YouTube Shorts и TikTok лучше загружать вручную — так алгоритмы дают лучший охват.
            </div>
          </div>
        </section>

        {/* YouTube */}
        <section className="rounded-xl border border-white/[0.07] bg-[#111113] p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2.5">
              <h2 className="text-sm font-semibold text-white">YouTube</h2>
              <span
                className={`text-[11px] font-medium px-2.5 py-0.5 rounded-full border ${
                  health?.youtube_auth_ok
                    ? "bg-[#18181B] border-white/[0.12] text-[#D4D4D8]"
                    : "bg-slate-800/60 border-[#2A3045] text-slate-400"
                }`}
              >
                {health?.youtube_auth_ok ? "✅ YouTube подключён" : "Не подключён"}
              </span>
            </div>
            {health?.ytdlp_version && (
              <span className="text-[11px] text-slate-400">yt-dlp: {health.ytdlp_version}</span>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            <button
              type="button"
              disabled={ytAuthBusy}
              onClick={async () => {
                setYtAuthBusy(true);
                setYtMsg("");
                setYtErr("");
                try {
                  const res = await api.youtubeLogin();
                  await load();
                  await onHealthRefresh(false);
                  if (!res.logged_in) {
                    setYtErr(res.error || "Вход в YouTube не завершён — авторизуйтесь в открытом окне перед закрытием.");
                    return;
                  }
                  setYtMsg(`✅ Вход в YouTube выполнен (сохранено куки: ${res.cookies_count})`);
                } catch (e) {
                  setYtErr((e as Error).message);
                } finally {
                  setYtAuthBusy(false);
                }
              }}
              className="px-4 py-2 rounded-xl bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] font-semibold text-xs flex items-center gap-2 transition disabled:opacity-50"
            >
              {ytAuthBusy ? <Loader2 className="w-4 h-4 animate-spin" /> : <KeyRound className="w-4 h-4" />}
              {ytAuthBusy
                ? "Открываем окно входа…"
                : health?.youtube_auth_ok
                ? "🔑 Перевойти в YouTube"
                : "🔑 Войти в YouTube"}
            </button>

            {health?.youtube_auth_ok && (
              <button
                type="button"
                disabled={ytAuthBusy}
                onClick={async () => {
                  setYtAuthBusy(true);
                  setYtMsg("");
                  setYtErr("");
                  try {
                    await api.youtubeLogout();
                    await load();
                    await onHealthRefresh(false);
                    setYtMsg("Сессия YouTube очищена");
                  } catch (e) {
                    setYtErr((e as Error).message);
                  } finally {
                    setYtAuthBusy(false);
                  }
                }}
                className="px-3 py-2 rounded-xl bg-[#09090B] hover:bg-[#1A1F2E] border border-white/[0.07] text-xs text-slate-300 flex items-center gap-1.5 transition"
              >
                <LogOut className="w-3.5 h-3.5" />
                Выйти
              </button>
            )}

            {ytMsg && <span className="text-xs text-[#D4D4D8]">{ytMsg}</span>}
            {ytErr && <span className="text-xs text-[#E57373]">{ytErr}</span>}

            <button
              type="button"
              disabled={ytLoading || ytAuthBusy}
              onClick={handleUpdateYtdlp}
              className="px-3 py-2 rounded-xl bg-[#09090B] hover:bg-[#18181B] border border-white/[0.07] text-xs text-slate-200 flex items-center gap-1.5 transition disabled:opacity-50"
              title="Скачать свежую версию yt-dlp.exe без переустановки boCut"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${ytLoading ? "animate-spin" : ""}`} />
              {ytLoading ? "Обновление yt-dlp…" : "🔄 Обновить загрузчик (yt-dlp)"}
            </button>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-3 pt-1">
            <div>
              <label className="flex items-center gap-1.5 text-[11px] text-slate-400 mb-1">
                <span>Максимальное качество загрузки</span>
                <HelpTip title="Качество скачиваемого видео">
                  По умолчанию скачивается не выше 1080p — этого достаточно для Shorts/Reels 1080×1920 и экономит трафик и время (4K не выкачивается зря).
                </HelpTip>
              </label>
              <select
                value={form.YTDLP_MAX_QUALITY || "1080p"}
                onChange={(e) => updateField("YTDLP_MAX_QUALITY", e.target.value as "720p" | "1080p" | "max")}
                className="w-full bg-[#09090B] border border-white/[0.07] rounded-lg px-3 py-2 text-xs text-slate-100"
              >
                <option value="720p">720p (быстрее)</option>
                <option value="1080p">1080p (по умолчанию)</option>
                <option value="max">Макс (вплоть до 4K)</option>
              </select>
            </div>
            <div>
              <label className="flex items-center gap-1.5 text-[11px] text-slate-400 mb-1">
                <span>Авто быстрый VOD-режим длинных видео (мин)</span>
                <HelpTip title="Быстрый режим для длинных видео">
                  Если видео в режиме «Видео / YouTube» длиннее порога (по умолчанию 25 мин), boCut сначала скачает только звук, найдёт лучшие моменты и вырежет только нужные фрагменты. Поставьте 0, чтобы отключить.
                </HelpTip>
              </label>
              <input
                type="number"
                min={0}
                max={300}
                value={form.YTDLP_AUTO_VOD_MINUTES ?? "25"}
                onChange={(e) => updateField("YTDLP_AUTO_VOD_MINUTES", e.target.value)}
                className="w-full bg-[#09090B] border border-white/[0.07] rounded-lg px-3 py-2 text-xs text-slate-100"
              />
            </div>
          </div>

          <p className="text-[11px] text-slate-400">
            Обычно YouTube скачивается автоматически. Если появилась проверка на бота — нажмите «Войти в YouTube» один раз.
          </p>

          <details className="rounded-xl bg-[#09090B] border border-white/[0.07] p-3">
            <summary className="cursor-pointer text-xs font-medium text-slate-300 flex items-center justify-between select-none">
              <span>Расширенные настройки (вручную)</span>
              <ChevronDown className="w-3.5 h-3.5 text-slate-500" />
            </summary>
            <div className="pt-3 space-y-3">
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                <div>
                  <label className="flex items-center gap-1.5 text-[11px] text-slate-400 mb-1">
                    <span>Куки из браузера</span>
                    <HelpTip title="Куки из браузера (DPAPI)">
                      В современных Chrome и Edge на Windows прямое чтение куки обычно заблокировано защитой DPAPI (App-Bound Encryption). Рекомендуем оставить «Выкл» и использовать кнопку «🔑 Войти в YouTube» выше или файл cookies.txt.
                    </HelpTip>
                  </label>
                  <select
                    value={form.YTDLP_COOKIES_BROWSER || ""}
                    onChange={(e) => updateField("YTDLP_COOKIES_BROWSER", e.target.value)}
                    className="w-full bg-[#111113] border border-white/[0.07] rounded-lg px-3 py-2 text-xs text-slate-100"
                  >
                    <option value="">Выкл (рекомендуется)</option>
                    <option value="firefox">firefox</option>
                    <option value="edge">edge (Windows DPAPI может блокировать)</option>
                    <option value="chrome">chrome (Windows DPAPI может блокировать)</option>
                    <option value="brave">brave</option>
                    <option value="opera">opera</option>
                  </select>
                  {["chrome", "edge", "brave", "opera"].includes((form.YTDLP_COOKIES_BROWSER || "").toLowerCase()) && (
                    <p className="mt-1 text-[11px] text-[#D4D4D8]">
                      ⚠️ В новых Chrome/Edge на Windows чтение куки обычно заблокировано DPAPI — лучше «Выкл» и кнопка «🔑 Войти в YouTube».
                    </p>
                  )}
                </div>
                <div>
                  <label className="block text-[11px] text-slate-400 mb-1">Файл cookies.txt</label>
                  <div className="flex gap-1.5">
                    <input
                      type="text"
                      value={form.YTDLP_COOKIES_FILE}
                      onChange={(e) => updateField("YTDLP_COOKIES_FILE", e.target.value)}
                      placeholder="Путь к cookies.txt"
                      className="flex-1 bg-[#111113] border border-white/[0.07] rounded-lg px-3 py-2 text-xs text-slate-100"
                    />
                    <button
                      type="button"
                      onClick={async () => {
                        const p = await nativePickFile("Выберите cookies.txt");
                        if (p) updateField("YTDLP_COOKIES_FILE", p);
                      }}
                      className="px-2.5 rounded-lg bg-[#1C2130] border border-white/[0.07] text-xs text-slate-200"
                    >
                      <FolderUp className="w-3.5 h-3.5" />
                    </button>
                  </div>
                </div>
              </div>
              <div className="flex items-center gap-3">
                <button
                  type="button"
                  disabled={ytLoading}
                  onClick={handleUpdateYtdlp}
                  className="px-3 py-1.5 rounded-xl bg-[#1C2130] hover:bg-[#222226] border border-white/[0.07] text-xs text-slate-200 disabled:opacity-50"
                >
                  {ytLoading ? "Обновление…" : "🔄 Обновить загрузчик (yt-dlp)"}
                </button>
              </div>
            </div>
          </details>
        </section>

        {/* Telegram Bot */}
        <section className="rounded-xl border border-white/[0.07] bg-[#111113] p-4 space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-white">Telegram-бот (необязательно)</h2>
            <span className={`text-xs font-medium ${health?.bot_running ? "text-[#D4D4D8]" : "text-slate-400"}`}>
              {health?.bot_running ? "Работает" : "Остановлен"}
            </span>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div>
              <label className="block text-[11px] text-slate-400 mb-1">
                TG_BOT_TOKEN{" "}
                {(form.TG_BOT_TOKEN_SET || form.TG_BOT_TOKEN_configured) && (
                  <span className="text-[#D4D4D8]">· сохранён</span>
                )}
              </label>
              <div className="flex gap-1.5">
                <input
                  type="password"
                  value={(form.TG_BOT_TOKEN || "").includes("•") ? "" : form.TG_BOT_TOKEN}
                  onChange={(e) => updateField("TG_BOT_TOKEN", e.target.value)}
                  placeholder={
                    (form.TG_BOT_TOKEN_SET || form.TG_BOT_TOKEN_configured)
                      ? `Ключ сохранён (${form.TG_BOT_TOKEN || "••••"}) — введите новый для замены`
                      : "Токен от @BotFather"
                  }
                  className="flex-1 bg-[#09090B] border border-white/[0.07] rounded-lg px-3 py-2 text-xs text-slate-100"
                />
                {(form.TG_BOT_TOKEN_SET || form.TG_BOT_TOKEN_configured) && (
                  <button
                    type="button"
                    disabled={saving}
                    onClick={() => void handleClearSecret("TG_BOT_TOKEN")}
                    className="px-2.5 rounded-lg bg-[#09090B] hover:bg-[#18181B] border border-white/[0.07] text-[11px] text-slate-300 hover:text-[#E57373]"
                    title="Очистить сохранённый токен"
                  >
                    Очистить
                  </button>
                )}
              </div>
              <div className="mt-1.5 flex items-center gap-1.5 text-[11px] text-[#A1A1AA]">
                <span>Создать токен:</span>
                <button
                  type="button"
                  onClick={() => handleCopyBotHandle("@BotFather")}
                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[#F4F4F5] font-mono text-[11px] transition-colors"
                  title="Скопировать @BotFather"
                >
                  {copiedBotHandle === "@BotFather" ? (
                    <>
                      <Check className="w-3 h-3 text-[#D4D4D8]" />
                      <span>Скопировано ✓</span>
                    </>
                  ) : (
                    <>
                      <span>@BotFather</span>
                      <Copy className="w-3 h-3 text-[#71717A]" />
                    </>
                  )}
                </button>
                <a
                  href="https://t.me/BotFather"
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center p-1 rounded bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[#A1A1AA] hover:text-[#F4F4F5] transition-colors"
                  title="Открыть @BotFather в Telegram"
                >
                  <ExternalLink className="w-3 h-3" />
                </a>
              </div>
            </div>
            <div>
              <label className="block text-[11px] text-slate-400 mb-1">TG_ALLOWED_USER_IDS</label>
              <input
                type="text"
                value={form.TG_ALLOWED_USER_IDS}
                onChange={(e) => updateField("TG_ALLOWED_USER_IDS", e.target.value)}
                placeholder="user_id через запятую"
                className="w-full bg-[#09090B] border border-white/[0.07] rounded-lg px-3 py-2 text-xs text-slate-100"
              />
              <div className="mt-1.5 flex items-center gap-1.5 text-[11px] text-[#A1A1AA]">
                <span>Узнать свой user_id:</span>
                <button
                  type="button"
                  onClick={() => handleCopyBotHandle("@Getmyid_bot")}
                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[#F4F4F5] font-mono text-[11px] transition-colors"
                  title="Скопировать @Getmyid_bot"
                >
                  {copiedBotHandle === "@Getmyid_bot" ? (
                    <>
                      <Check className="w-3 h-3 text-[#D4D4D8]" />
                      <span>Скопировано ✓</span>
                    </>
                  ) : (
                    <>
                      <span>@Getmyid_bot</span>
                      <Copy className="w-3 h-3 text-[#71717A]" />
                    </>
                  )}
                </button>
                <a
                  href="https://t.me/Getmyid_bot"
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center p-1 rounded bg-[#18181B] hover:bg-[#222226] border border-white/[0.08] text-[#A1A1AA] hover:text-[#F4F4F5] transition-colors"
                  title="Открыть @Getmyid_bot в Telegram"
                >
                  <ExternalLink className="w-3 h-3" />
                </a>
              </div>
            </div>
          </div>
          <button
            type="button"
            disabled={botBusy}
            onClick={handleToggleBot}
            className={`px-3 py-1.5 rounded-xl text-xs font-medium text-white flex items-center gap-1.5 ${
              health?.bot_running ? "bg-red-700 hover:bg-red-600" : "bg-[#1C2130] hover:bg-[#FAFAFA] text-[#09090B] border border-white/[0.07]"
            }`}
          >
            {health?.bot_running ? <Square className="w-3.5 h-3.5" /> : <Play className="w-3.5 h-3.5" />}
            {health?.bot_running ? "Остановить бота" : "Запустить бота"}
          </button>
        </section>

        {/* Storage */}
        <section className="rounded-xl border border-white/[0.07] bg-[#111113] p-4 space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-white">Хранение данных (HDD)</h2>
            {health && (
              <span className="text-[11px] text-slate-400">
                Свободно: HDD {health.free_storage_gb} ГБ · Система {health.free_system_gb} ГБ
              </span>
            )}
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div>
              <label className="block text-[11px] text-slate-400 mb-1">STORAGE_ROOT</label>
              <div className="flex gap-1.5">
                <input
                  type="text"
                  value={form.STORAGE_ROOT}
                  onChange={(e) => updateField("STORAGE_ROOT", e.target.value)}
                  placeholder="Папка на HDD"
                  className="flex-1 bg-[#09090B] border border-white/[0.07] rounded-lg px-3 py-2 text-xs text-slate-100"
                />
                <button
                  type="button"
                  onClick={async () => {
                    const p = await nativePickFolder();
                    if (p) updateField("STORAGE_ROOT", p);
                  }}
                  className="px-2.5 rounded-lg bg-[#1C2130] border border-white/[0.07] text-xs text-slate-200"
                >
                  <FolderUp className="w-3.5 h-3.5" />
                </button>
              </div>
            </div>
            <div>
              <label className="block text-[11px] text-slate-400 mb-1">OUTPUT_DIR (опционально)</label>
              <input
                type="text"
                value={form.OUTPUT_DIR}
                onChange={(e) => updateField("OUTPUT_DIR", e.target.value)}
                placeholder="Пусто = STORAGE_ROOT/output"
                className="w-full bg-[#09090B] border border-white/[0.07] rounded-lg px-3 py-2 text-xs text-slate-100"
              />
            </div>
          </div>
        </section>

        <section className="rounded-2xl bg-[#111113] border border-white/[0.07] p-4 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-white flex items-center gap-2">
              <HardDrive className="w-4 h-4 text-[#F4F4F5]" />
              Кэш исходных видео
            </h2>
            <button
              type="button"
              disabled={cacheBusy}
              onClick={async () => {
                if (!window.confirm("Очистить кэш скачанных исходников? Активные задачи не будут затронуты.")) {
                  return;
                }
                setCacheBusy(true);
                setCacheMsg("");
                try {
                  const res = await api.clearSourceCache();
                  setCacheStats(res.stats);
                  const freedGb = (res.freed_bytes / (1024 ** 3)).toFixed(2);
                  setCacheMsg(`Очищено записей: ${res.cleared_count} (освобождено ${freedGb} ГБ)`);
                } catch (e) {
                  setErrMsg((e as Error).message);
                } finally {
                  setCacheBusy(false);
                }
              }}
              className="px-3 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.07] text-xs text-[#D4D4D8] hover:text-[#E57373] inline-flex items-center gap-1.5 disabled:opacity-50"
            >
              <Trash2 className="w-3.5 h-3.5" />
              {cacheBusy ? "Очистка…" : "Очистить кэш"}
            </button>
          </div>
          <div className="text-xs text-slate-300 flex flex-wrap items-center gap-3">
            <span>
              Занято:{" "}
              <strong>{((cacheStats?.total_bytes ?? 0) / (1024 ** 3)).toFixed(2)} ГБ</strong>{" "}
              из {form.SOURCE_CACHE_MAX_GB ?? cacheStats?.max_gb ?? 20} ГБ, файлов:{" "}
              <strong>{cacheStats?.count ?? 0}</strong>
            </span>
            {cacheStats?.path && (
              <span className="text-[11px] text-slate-500 truncate max-w-full" title={cacheStats.path}>
                ({cacheStats.path})
              </span>
            )}
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div>
              <label className="block text-[11px] text-slate-400 mb-1">
                Максимум кэша, ГБ (0 = без лимита)
              </label>
              <input
                type="number"
                min={0}
                step={1}
                value={form.SOURCE_CACHE_MAX_GB ?? "20"}
                onChange={(e) => updateField("SOURCE_CACHE_MAX_GB", e.target.value)}
                className="w-full bg-[#09090B] border border-white/[0.07] rounded-lg px-3 py-2 text-xs text-slate-100"
              />
            </div>
            <div>
              <label className="block text-[11px] text-slate-400 mb-1">
                Хранить дней (0 = бессрочно)
              </label>
              <input
                type="number"
                min={0}
                step={1}
                value={form.SOURCE_CACHE_TTL_DAYS ?? "7"}
                onChange={(e) => updateField("SOURCE_CACHE_TTL_DAYS", e.target.value)}
                className="w-full bg-[#09090B] border border-white/[0.07] rounded-lg px-3 py-2 text-xs text-slate-100"
              />
            </div>
          </div>
          {cacheMsg && <div className="text-xs text-[#D4D4D8]">{cacheMsg}</div>}
        </section>

        {/* Локальные модели */}
        <section className="bg-[#111113] border border-white/[0.07] rounded-2xl p-4 space-y-3">
          <div>
            <h2 className="text-sm font-semibold text-white">Локальные модели</h2>
            <p className="text-xs text-[#A1A1AA]">
              Модели не вшиваются в установщик и скачиваются один раз в локальный кэш при первом использовании.
            </p>
          </div>
          <div className="space-y-1.5">
            <label className="block text-[11px] text-slate-400">Модель распознавания речи (Whisper)</label>
            <select
              value={form.WHISPER_MODEL || "auto"}
              onChange={(e) =>
                updateField("WHISPER_MODEL", e.target.value as StudioSettings["WHISPER_MODEL"])
              }
              className="w-full bg-[#09090B] border border-white/[0.07] rounded-lg px-3 py-2 text-xs text-slate-100"
            >
              <option value="auto">Авто (по видеокарте)</option>
              <option value="small">small (быстро, для CPU и слабых GPU)</option>
              <option value="medium">medium (баланс скорости и качества)</option>
              <option value="large-v3-turbo">large-v3-turbo (максимальная точность русского)</option>
            </select>
            {modelsInfo?.whisper && (
              <div className="text-[11px] text-[#A1A1AA] tabular-nums">
                Сейчас: {modelsInfo.whisper.effective}
                {modelsInfo.whisper.gpu_name
                  ? ` · ${modelsInfo.whisper.gpu_name} (${Math.round(modelsInfo.whisper.vram_mb / 1024)} ГБ)`
                  : ""}
              </div>
            )}
          </div>

          {modelsInfo?.models.map((m) => {
            const isDownloading = m.status === "downloading";
            const busy = modelBusyKey === m.key || isDownloading;
            const pct = Math.max(0, Math.min(100, Math.round(m.progress_pct ?? 0)));
            const dlMb = m.downloaded_mb ?? 0;
            const totMb = m.total_mb ?? 0;
            const statusText = m.bundled
              ? `Встроена (готова · ${(m.size_bytes / (1024 * 1024)).toFixed(0)} МБ)`
              : m.status === "installed"
              ? `Готова (${(m.size_bytes / (1024 * 1024)).toFixed(0)} МБ)`
              : isDownloading
              ? totMb > 0 && dlMb > 0
                ? `Скачивается… ${pct}% (${dlMb.toFixed(0)} / ${totMb.toFixed(0)} МБ)`
                : pct > 0
                ? `Скачивается… ${pct}%`
                : m.stage || "Подготовка загрузки…"
              : "Скачается при первом запуске";
            return (
              <div
                key={m.key}
                className="rounded-xl bg-[#09090B] border border-white/[0.07] px-3 py-2.5 space-y-2"
              >
                <div className="flex items-center justify-between gap-3">
                  <div className="min-w-0">
                    <div className="text-xs font-medium text-[#FAFAFA] truncate">
                      {m.name} (~{m.approx_mb} МБ)
                    </div>
                    <div className="text-[11px] text-[#71717A] tabular-nums">{statusText}</div>
                    {m.error && <div className="text-[11px] text-[#E57373] truncate">{m.error}</div>}
                  </div>
                  {m.bundled ? (
                    <span className="shrink-0 px-2.5 py-1 rounded-md bg-[#18181B] border border-white/[0.07] text-[11px] text-[#D4D4D8]">
                      Встроена (готова)
                    </span>
                  ) : m.status === "installed" ? (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={async () => {
                        setModelBusyKey(m.key);
                        setErrMsg("");
                        try {
                          await api.deleteModel(m.key);
                          const next = await api.getModels();
                          setModelsInfo(next);
                        } catch (e) {
                          setErrMsg((e as Error).message || "Не удалось удалить модель");
                        } finally {
                          setModelBusyKey(null);
                        }
                      }}
                      className="shrink-0 px-3 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#27272A] border border-white/[0.1] text-xs text-zinc-200 disabled:opacity-50"
                    >
                      Удалить
                    </button>
                  ) : (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={async () => {
                        setModelBusyKey(m.key);
                        setErrMsg("");
                        try {
                          await api.downloadModel(m.key);
                          const next = await api.getModels();
                          setModelsInfo(next);
                        } catch (e) {
                          setErrMsg((e as Error).message || "Не удалось скачать модель");
                        } finally {
                          setModelBusyKey(null);
                        }
                      }}
                      className="shrink-0 px-3 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#27272A] border border-white/[0.1] text-xs text-zinc-200 inline-flex items-center gap-1.5 disabled:opacity-50"
                    >
                      {busy && <Loader2 className="w-3 h-3 animate-spin" />}
                      {isDownloading && pct > 0
                        ? `Загрузка ${pct}%`
                        : busy
                        ? "Загрузка…"
                        : "Скачать сейчас"}
                    </button>
                  )}
                </div>
<<<<<<< HEAD
                {m.bundled ? (
                  <span className="shrink-0 px-2.5 py-1 rounded-md bg-[#18181B] border border-white/[0.07] text-[11px] text-[#D4D4D8]">
                    Встроена (готова)
                  </span>
                ) : m.status === "installed" ? (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={async () => {
                      setModelBusyKey(m.key);
                      try {
                        await api.deleteModel(m.key);
                        const next = await api.getModels();
                        setModelsInfo(next);
                      } finally {
                        setModelBusyKey(null);
                      }
                    }}
                    className="shrink-0 px-3 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#27272A] border border-white/[0.1] text-xs text-zinc-200 disabled:opacity-50"
                  >
                    Удалить
                  </button>
                ) : (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={async () => {
                      setModelBusyKey(m.key);
                      try {
                        await api.downloadModel(m.key);
                        const next = await api.getModels();
                        setModelsInfo(next);
                      } finally {
                        setModelBusyKey(null);
                      }
                    }}
                    className="shrink-0 px-3 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#27272A] border border-white/[0.1] text-xs text-zinc-200 inline-flex items-center gap-1.5 disabled:opacity-50"
                  >
                    {busy && <Loader2 className="w-3 h-3 animate-spin" />}
                    {busy ? "Загрузка…" : "Скачать сейчас"}
                  </button>
=======
                {isDownloading && (
                  <div className="h-[3px] w-full rounded-full bg-[#27272A] overflow-hidden">
                    <div
                      className="h-full bg-[#FAFAFA] transition-[width] duration-300"
                      style={{ width: `${pct}%` }}
                    />
                  </div>
>>>>>>> 80d5b14 (feat(ui,hardware): live progress for system check, model downloads and repair + fix >4GB Windows VRAM)
                )}
              </div>
            );
          })}
        </section>

        {/* Сеть и прокси */}
        <section className="bg-[#111113] border border-white/[0.07] rounded-2xl p-4 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold text-white">Сеть и прокси (необязательно)</h2>
              <p className="text-xs text-[#A1A1AA]">
                Если YouTube не открывается или выдаёт DNS-ошибку, укажите локальный прокси VPN или нажмите «Проверить» для автопоиска портов (7890, 10808, 2080, 1080).
              </p>
            </div>
          </div>
          <div className="flex flex-col sm:flex-row gap-2">
            <input
              type="text"
              value={form.CUSTOM_PROXY ?? ""}
              onChange={(e) => updateField("CUSTOM_PROXY", e.target.value)}
              placeholder="http://127.0.0.1:7890 или socks5://127.0.0.1:10808"
              className="flex-1 bg-[#09090B] border border-white/[0.07] rounded-lg px-3 py-2 text-xs text-slate-100 placeholder:text-zinc-600"
            />
            <button
              type="button"
              disabled={proxyTesting}
              onClick={() => void handleTestProxy()}
              className="px-3.5 py-2 rounded-lg bg-[#18181B] hover:bg-[#27272A] border border-white/[0.1] text-xs font-medium text-zinc-200 flex items-center justify-center gap-1.5 disabled:opacity-50"
            >
              {proxyTesting ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RefreshCw className="w-3.5 h-3.5" />}
              Проверить
            </button>
          </div>
          {proxyTestMsg && (
            <div className={`text-xs ${proxyTestMsg.ok ? "text-emerald-400" : "text-[#E57373]"}`}>
              {proxyTestMsg.text}
            </div>
          )}
        </section>

        {/* Ускорение речи на GPU (NVIDIA CUDA / AMD-Intel Vulkan) */}
        <CudaCard />
        <VulkanCard
          onChanged={async () => {
            await onHealthRefresh(true);
            await load();
          }}
        />

        {/* Диагностика и починка */}
        <section className="bg-[#111113] border border-white/[0.07] rounded-2xl p-4 space-y-3">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
            <div>
              <h2 className="text-sm font-semibold text-white">Диагностика и починка</h2>
              <p className="text-xs text-[#A1A1AA]">
                Останавливает зависшие процессы FFmpeg/yt-dlp, обновляет yt-dlp.exe и правила загрузки, сбрасывает битый кэш WebView2 и проверяет сеть и кодеры.
              </p>
            </div>
            <button
              type="button"
              disabled={repairBusy}
              onClick={() => void handleRepairSystem()}
              className="shrink-0 px-3.5 py-2 rounded-lg bg-[#18181B] hover:bg-[#27272A] border border-white/[0.1] text-xs font-medium text-[#FAFAFA] flex items-center justify-center gap-1.5 disabled:opacity-50"
            >
              {repairBusy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Wrench className="w-3.5 h-3.5" />}
              {repairBusy ? "Выполняю…" : "Починить"}
            </button>
          </div>
          {(repairBusy || repairStatus?.running || repairResult) && (
            <div className="rounded-xl bg-[#09090B] border border-white/[0.07] p-3 space-y-2">
              {(repairBusy || repairStatus?.running) && repairStatus && (
                <div className="space-y-1.5 pb-1">
                  <div className="flex items-center justify-between text-[11px] text-[#A1A1AA]">
                    <span className="truncate">
                      Шаг {repairStatus.current_step_index} из {repairStatus.total_steps} ·{" "}
                      {repairStatus.current_step_label || "Выполняется…"}
                    </span>
                    <span className="tabular-nums text-[#F4F4F5]">
                      {Math.max(0, Math.min(100, Math.round(repairStatus.progress_pct ?? 0)))}%
                    </span>
                  </div>
                  <div className="h-[3px] w-full rounded-full bg-[#27272A] overflow-hidden">
                    <div
                      className="h-full bg-[#FAFAFA] transition-[width] duration-300"
                      style={{
                        width: `${Math.max(0, Math.min(100, Math.round(repairStatus.progress_pct ?? 0)))}%`,
                      }}
                    />
                  </div>
                </div>
              )}
              {(repairResult?.steps || []).map((step) => (
                <div key={step.id} className="flex items-start gap-2 text-xs">
                  {step.ok ? (
                    <Check className="w-3.5 h-3.5 mt-0.5 shrink-0 text-[#D4D4D8]" />
                  ) : (
                    <X className="w-3.5 h-3.5 mt-0.5 shrink-0 text-[#E57373]" />
                  )}
                  <div className="min-w-0">
                    <span className="font-medium text-[#FAFAFA]">{step.label}: </span>
                    <span className={step.ok ? "text-[#A1A1AA]" : "text-[#E57373]"}>{step.detail}</span>
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>

        {errMsg && (
          <div className="text-xs text-[#E57373] bg-[#18181B] border border-white/[0.07] rounded-xl p-3">
            {errMsg}
          </div>
        )}

        <div className="flex flex-wrap items-center gap-3 pb-6">
          <button
            type="button"
            disabled={saving}
            onClick={handleSave}
            className="px-5 py-2.5 rounded-xl bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-xs font-semibold flex items-center gap-2 disabled:opacity-50"
          >
            <Save className="w-4 h-4" />
            {saving ? "Сохранение…" : "Сохранить настройки в .env"}
          </button>
          <button
            type="button"
            disabled={diagCopying}
            onClick={() => void handleCopyDiagnostics()}
            className="px-4 py-2.5 rounded-xl bg-[#18181B] hover:bg-[#27272A] border border-white/[0.1] text-xs font-medium text-zinc-200 flex items-center gap-2 disabled:opacity-50"
          >
            {diagCopying ? (
              <Loader2 className="w-4 h-4 animate-spin" />
            ) : diagCopied ? (
              <Check className="w-4 h-4 text-emerald-400" />
            ) : (
              <Copy className="w-4 h-4" />
            )}
            {diagCopied ? "Отчёт скопирован" : "Скопировать отчёт об ошибке"}
          </button>
          {savedMsg && (
            <span className="text-xs text-[#D4D4D8] flex items-center gap-1">
              <CheckCircle2 className="w-4 h-4" />
              {savedMsg}
            </span>
          )}
        </div>
      </div>
    </div>
  );
};
