import React, { useEffect, useState } from "react";
import { CheckCircle2, ChevronDown, Cpu, Eye, EyeOff, FolderUp, KeyRound, LogOut, Play, RefreshCw, Save, Send, Square } from "lucide-react";
import { api, nativePickFile, nativePickFolder } from "../api";
import type { HealthInfo, StudioSettings, ZernioAccount } from "../types";

interface Props {
  health: HealthInfo | null;
  onHealthRefresh: (refreshHw?: boolean) => Promise<void>;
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
  const [botBusy, setBotBusy] = useState(false);
  const [showZernioKey, setShowZernioKey] = useState(false);
  const [zernioBusy, setZernioBusy] = useState(false);
  const [zernioAccounts, setZernioAccounts] = useState<ZernioAccount[]>([]);
  const [zernioStatusMsg, setZernioStatusMsg] = useState("");

  const load = async () => {
    try {
      const res = await api.getSettings();
      setForm(res.settings);
    } catch (e) {
      setErrMsg((e as Error).message);
    }
  };

  useEffect(() => {
    load();
  }, []);

  if (!form) {
    return (
      <div className="flex-1 p-6 bg-[#0D0F14] text-sm text-slate-400">
        Загрузка настроек…
      </div>
    );
  }

  const updateField = <K extends keyof StudioSettings>(key: K, val: StudioSettings[K]) => {
    setForm((prev) => (prev ? { ...prev, [key]: val } : prev));
  };

  const handleSave = async () => {
    setSaving(true);
    setSavedMsg("");
    setErrMsg("");
    try {
      const res = await api.saveSettings({
        DASHSCOPE_API_KEY: form.DASHSCOPE_API_KEY,
        DASHSCOPE_BASE_URL: form.DASHSCOPE_BASE_URL,
        DASHSCOPE_MODEL: form.DASHSCOPE_MODEL,
        DASHSCOPE_VL_MODEL: form.DASHSCOPE_VL_MODEL,
        TG_BOT_TOKEN: form.TG_BOT_TOKEN,
        TG_ALLOWED_USER_IDS: form.TG_ALLOWED_USER_IDS,
        ZERNIO_API_KEY: form.ZERNIO_API_KEY,
        STORAGE_ROOT: form.STORAGE_ROOT,
        OUTPUT_DIR: form.OUTPUT_DIR,
        YTDLP_COOKIES_BROWSER: form.YTDLP_COOKIES_BROWSER,
        YTDLP_COOKIES_FILE: form.YTDLP_COOKIES_FILE,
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
    try {
      const res = await api.updateYtdlp();
      await onHealthRefresh();
      setYtMsg(`yt-dlp обновлён до ${res.version}`);
    } catch (e) {
      setYtMsg((e as Error).message);
    } finally {
      setYtLoading(false);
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

  return (
    <div className="flex-1 overflow-y-auto p-6 bg-[#0D0F14]">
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
            onClick={() => onHealthRefresh(true)}
            className="px-3 py-1.5 rounded-xl bg-[#151821] border border-[#232838] text-xs text-slate-200 flex items-center gap-1.5"
          >
            <RefreshCw className="w-3.5 h-3.5" />
            Проверить систему
          </button>
        </div>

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
              <div key={s.label} className="rounded-xl border border-[#232838] bg-[#151821] p-3">
                <div className="text-[11px] text-slate-400">{s.label}</div>
                <div className={`text-xs font-semibold mt-0.5 ${s.ok ? "text-emerald-400" : "text-amber-400"}`}>
                  {s.val}
                </div>
              </div>
            ))}
          </div>
        )}

        {/* Hardware & Performance Mode */}
        <section className="rounded-xl border border-[#232838] bg-[#151821] p-4 space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-white flex items-center gap-2">
              <Cpu className="w-4 h-4 text-violet-400" />
              Производительность и железо
            </h2>
            {hw?.plan?.summary && (
              <span className="text-[11px] font-medium text-emerald-400">{hw.plan.summary}</span>
            )}
          </div>

          {hw && (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5 text-xs bg-[#0D0F14] border border-[#232838] rounded-xl p-3">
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
                    ? `${hw.gpu_name} (${hw.gpu_vram_free_gb.toFixed(1)}/${hw.gpu_vram_total_gb.toFixed(1)} ГБ VRAM)`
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
                      ? "bg-violet-600/20 border-violet-500 text-white"
                      : "bg-[#0D0F14] border-[#232838] text-slate-400 hover:text-slate-200"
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
                <span className="text-amber-400">{hw.plan.ram_warning}</span>
              )}
            </div>
          )}
        </section>

        {/* Qwen API */}
        <section className="rounded-xl border border-[#232838] bg-[#151821] p-4 space-y-3">
          <h2 className="text-sm font-semibold text-white">Qwen API (необязательно)</h2>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div>
              <label className="block text-[11px] text-slate-400 mb-1">
                DASHSCOPE_API_KEY {form.DASHSCOPE_API_KEY_SET && <span className="text-emerald-400">· задан</span>}
              </label>
              <input
                type="text"
                value={form.DASHSCOPE_API_KEY}
                onChange={(e) => updateField("DASHSCOPE_API_KEY", e.target.value)}
                placeholder="Вставьте новый ключ sk-…"
                className="w-full bg-[#0D0F14] border border-[#232838] rounded-lg px-3 py-2 text-xs text-slate-100"
              />
            </div>
            <div>
              <label className="block text-[11px] text-slate-400 mb-1">DASHSCOPE_BASE_URL</label>
              <input
                type="text"
                value={form.DASHSCOPE_BASE_URL}
                onChange={(e) => updateField("DASHSCOPE_BASE_URL", e.target.value)}
                placeholder="Пусто = автовыбор"
                className="w-full bg-[#0D0F14] border border-[#232838] rounded-lg px-3 py-2 text-xs text-slate-100"
              />
            </div>
            <div>
              <label className="block text-[11px] text-slate-400 mb-1">Модель текста</label>
              <select
                value={form.DASHSCOPE_MODEL}
                onChange={(e) => updateField("DASHSCOPE_MODEL", e.target.value)}
                className="w-full bg-[#0D0F14] border border-[#232838] rounded-lg px-3 py-2 text-xs text-slate-100"
              >
                {["qwen3.8-flash", "qwen3.7-plus", "qwen3.8-max", "qwen3.8-omni-flash"].map((m) => (
                  <option key={m} value={m}>{m}</option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-[11px] text-slate-400 mb-1">VL-модель (вебка)</label>
              <select
                value={form.DASHSCOPE_VL_MODEL}
                onChange={(e) => updateField("DASHSCOPE_VL_MODEL", e.target.value)}
                className="w-full bg-[#0D0F14] border border-[#232838] rounded-lg px-3 py-2 text-xs text-slate-100"
              >
                {["qwen3-vl-flash", "qwen3-vl-plus"].map((m) => (
                  <option key={m} value={m}>{m}</option>
                ))}
              </select>
            </div>
          </div>
        </section>

        {/* Instagram Reels / Zernio */}
        <section className="rounded-xl border border-[#232838] bg-[#151821] p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-white flex items-center gap-2">
              <Send className="w-4 h-4 text-fuchsia-400" />
              Автопостинг Instagram Reels (Zernio)
            </h2>
            <span
              className={`text-[11px] font-medium px-2 py-0.5 rounded-full border ${
                zernioAccounts.length > 0
                  ? "bg-emerald-500/15 border-emerald-500/40 text-emerald-300"
                  : health?.zernio_ok
                  ? "bg-emerald-500/15 border-emerald-500/40 text-emerald-300"
                  : "bg-amber-500/15 border-amber-500/40 text-amber-300"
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
                {form.ZERNIO_API_KEY_SET && <span className="text-emerald-400">· задан</span>}
              </label>
              <div className="flex gap-1.5">
                <input
                  type={showZernioKey ? "text" : "password"}
                  value={form.ZERNIO_API_KEY || ""}
                  onChange={(e) => updateField("ZERNIO_API_KEY", e.target.value)}
                  placeholder="Вставьте API-ключ Zernio (zk_…)"
                  className="flex-1 bg-[#0D0F14] border border-[#232838] rounded-lg px-3 py-2 text-xs text-slate-100 outline-none focus:border-fuchsia-500"
                />
                <button
                  type="button"
                  onClick={() => setShowZernioKey((v) => !v)}
                  className="px-2.5 rounded-lg bg-[#0D0F14] border border-[#232838] text-slate-400 hover:text-white"
                  title={showZernioKey ? "Скрыть ключ" : "Показать ключ"}
                >
                  {showZernioKey ? <EyeOff className="w-3.5 h-3.5" /> : <Eye className="w-3.5 h-3.5" />}
                </button>
              </div>
            </div>
            <button
              type="button"
              disabled={zernioBusy}
              onClick={handleCheckZernio}
              className="px-3.5 py-2 rounded-lg bg-fuchsia-600/20 hover:bg-fuchsia-600/35 border border-fuchsia-500/40 text-xs font-medium text-fuchsia-200 flex items-center justify-center gap-1.5 transition disabled:opacity-50"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${zernioBusy ? "animate-spin" : ""}`} />
              Проверить подключение
            </button>
          </div>

          {zernioStatusMsg && (
            <p
              className={`text-[11px] ${
                zernioAccounts.length > 0 ? "text-emerald-400" : "text-amber-300"
              }`}
            >
              {zernioStatusMsg}
            </p>
          )}

          <div className="rounded-lg bg-[#0D0F14] border border-[#232838] p-3 text-[11px] text-slate-400 space-y-1">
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
        <section className="rounded-xl border border-[#232838] bg-[#151821] p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2.5">
              <h2 className="text-sm font-semibold text-white">YouTube</h2>
              <span
                className={`text-[11px] font-medium px-2.5 py-0.5 rounded-full border ${
                  health?.youtube_auth_ok
                    ? "bg-emerald-500/15 border-emerald-500/40 text-emerald-300"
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
                try {
                  const res = await api.youtubeLogin();
                  await load();
                  await onHealthRefresh(false);
                  setYtMsg(`✅ Вход в YouTube выполнен (сохранено куки: ${res.cookies_count})`);
                } catch (e) {
                  setYtMsg((e as Error).message);
                } finally {
                  setYtAuthBusy(false);
                }
              }}
              className="px-4 py-2 rounded-xl bg-amber-500 hover:bg-amber-400 text-[#0D0F14] font-semibold text-xs flex items-center gap-2 transition disabled:opacity-50"
            >
              <KeyRound className="w-4 h-4" />
              {ytAuthBusy
                ? "Окно входа открыто…"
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
                  try {
                    await api.youtubeLogout();
                    await load();
                    await onHealthRefresh(false);
                    setYtMsg("Сессия YouTube очищена");
                  } catch (e) {
                    setYtMsg((e as Error).message);
                  } finally {
                    setYtAuthBusy(false);
                  }
                }}
                className="px-3 py-2 rounded-xl bg-[#0D0F14] hover:bg-[#1A1F2E] border border-[#232838] text-xs text-slate-300 flex items-center gap-1.5 transition"
              >
                <LogOut className="w-3.5 h-3.5" />
                Выйти
              </button>
            )}

            {ytMsg && <span className="text-xs text-slate-300">{ytMsg}</span>}
          </div>

          <p className="text-[11px] text-slate-400">
            Обычно YouTube скачивается автоматически. Если появилась проверка на бота — нажмите «Войти в YouTube» один раз.
          </p>

          <details className="rounded-xl bg-[#0D0F14] border border-[#232838] p-3">
            <summary className="cursor-pointer text-xs font-medium text-slate-300 flex items-center justify-between select-none">
              <span>Расширенные настройки (вручную)</span>
              <ChevronDown className="w-3.5 h-3.5 text-slate-500" />
            </summary>
            <div className="pt-3 space-y-3">
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                <div>
                  <label className="block text-[11px] text-slate-400 mb-1">Куки из браузера</label>
                  <select
                    value={form.YTDLP_COOKIES_BROWSER || ""}
                    onChange={(e) => updateField("YTDLP_COOKIES_BROWSER", e.target.value)}
                    className="w-full bg-[#151821] border border-[#232838] rounded-lg px-3 py-2 text-xs text-slate-100"
                  >
                    <option value="">Выкл</option>
                    <option value="firefox">firefox</option>
                    <option value="edge">edge</option>
                    <option value="chrome">chrome</option>
                    <option value="brave">brave</option>
                    <option value="opera">opera</option>
                  </select>
                </div>
                <div>
                  <label className="block text-[11px] text-slate-400 mb-1">Файл cookies.txt</label>
                  <div className="flex gap-1.5">
                    <input
                      type="text"
                      value={form.YTDLP_COOKIES_FILE}
                      onChange={(e) => updateField("YTDLP_COOKIES_FILE", e.target.value)}
                      placeholder="Путь к cookies.txt"
                      className="flex-1 bg-[#151821] border border-[#232838] rounded-lg px-3 py-2 text-xs text-slate-100"
                    />
                    <button
                      type="button"
                      onClick={async () => {
                        const p = await nativePickFile("Выберите cookies.txt");
                        if (p) updateField("YTDLP_COOKIES_FILE", p);
                      }}
                      className="px-2.5 rounded-lg bg-[#1C2130] border border-[#232838] text-xs text-slate-200"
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
                  className="px-3 py-1.5 rounded-xl bg-[#1C2130] hover:bg-violet-600/25 border border-[#232838] text-xs text-slate-200 disabled:opacity-50"
                >
                  {ytLoading ? "Обновление…" : "Обновить yt-dlp"}
                </button>
              </div>
            </div>
          </details>
        </section>

        {/* Telegram Bot */}
        <section className="rounded-xl border border-[#232838] bg-[#151821] p-4 space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-white">Telegram-бот (необязательно)</h2>
            <span className={`text-xs font-medium ${health?.bot_running ? "text-emerald-400" : "text-slate-400"}`}>
              {health?.bot_running ? "Работает" : "Остановлен"}
            </span>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div>
              <label className="block text-[11px] text-slate-400 mb-1">
                TG_BOT_TOKEN {form.TG_BOT_TOKEN_SET && <span className="text-emerald-400">· задан</span>}
              </label>
              <input
                type="text"
                value={form.TG_BOT_TOKEN}
                onChange={(e) => updateField("TG_BOT_TOKEN", e.target.value)}
                placeholder="Токен от @BotFather"
                className="w-full bg-[#0D0F14] border border-[#232838] rounded-lg px-3 py-2 text-xs text-slate-100"
              />
            </div>
            <div>
              <label className="block text-[11px] text-slate-400 mb-1">TG_ALLOWED_USER_IDS</label>
              <input
                type="text"
                value={form.TG_ALLOWED_USER_IDS}
                onChange={(e) => updateField("TG_ALLOWED_USER_IDS", e.target.value)}
                placeholder="user_id через запятую"
                className="w-full bg-[#0D0F14] border border-[#232838] rounded-lg px-3 py-2 text-xs text-slate-100"
              />
            </div>
          </div>
          <button
            type="button"
            disabled={botBusy}
            onClick={handleToggleBot}
            className={`px-3 py-1.5 rounded-xl text-xs font-medium text-white flex items-center gap-1.5 ${
              health?.bot_running ? "bg-red-700 hover:bg-red-600" : "bg-[#1C2130] hover:bg-violet-600 border border-[#232838]"
            }`}
          >
            {health?.bot_running ? <Square className="w-3.5 h-3.5" /> : <Play className="w-3.5 h-3.5" />}
            {health?.bot_running ? "Остановить бота" : "Запустить бота"}
          </button>
        </section>

        {/* Storage */}
        <section className="rounded-xl border border-[#232838] bg-[#151821] p-4 space-y-3">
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
                  className="flex-1 bg-[#0D0F14] border border-[#232838] rounded-lg px-3 py-2 text-xs text-slate-100"
                />
                <button
                  type="button"
                  onClick={async () => {
                    const p = await nativePickFolder();
                    if (p) updateField("STORAGE_ROOT", p);
                  }}
                  className="px-2.5 rounded-lg bg-[#1C2130] border border-[#232838] text-xs text-slate-200"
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
                className="w-full bg-[#0D0F14] border border-[#232838] rounded-lg px-3 py-2 text-xs text-slate-100"
              />
            </div>
          </div>
        </section>

        {errMsg && (
          <div className="text-xs text-red-400 bg-red-950/30 border border-red-900/40 rounded-xl p-3">
            {errMsg}
          </div>
        )}

        <div className="flex items-center gap-3 pb-6">
          <button
            type="button"
            disabled={saving}
            onClick={handleSave}
            className="px-5 py-2.5 rounded-xl bg-violet-600 hover:bg-violet-500 text-xs font-semibold text-white flex items-center gap-2 disabled:opacity-50"
          >
            <Save className="w-4 h-4" />
            {saving ? "Сохранение…" : "Сохранить настройки в .env"}
          </button>
          {savedMsg && (
            <span className="text-xs text-emerald-400 flex items-center gap-1">
              <CheckCircle2 className="w-4 h-4" />
              {savedMsg}
            </span>
          )}
        </div>
      </div>
    </div>
  );
};
