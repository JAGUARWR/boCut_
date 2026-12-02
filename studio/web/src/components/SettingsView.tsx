import React, { useEffect, useState } from "react";
import { CheckCircle2, Cpu, FolderUp, Play, RefreshCw, Save, Square } from "lucide-react";
import { api, nativePickFile, nativePickFolder } from "../api";
import type { HealthInfo, StudioSettings } from "../types";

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
  const [ytMsg, setYtMsg] = useState("");
  const [botBusy, setBotBusy] = useState(false);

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
              { label: "Zernio CLI", val: health.zernio_ok ? "Готов" : "Не найден", ok: health.zernio_ok },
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

        {/* YouTube / yt-dlp */}
        <section className="rounded-xl border border-[#232838] bg-[#151821] p-4 space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-white">YouTube / yt-dlp</h2>
            {health?.ytdlp_version && (
              <span className="text-[11px] text-slate-400">версия: {health.ytdlp_version}</span>
            )}
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div>
              <label className="block text-[11px] text-slate-400 mb-1">Куки из браузера</label>
              <select
                value={form.YTDLP_COOKIES_BROWSER || ""}
                onChange={(e) => updateField("YTDLP_COOKIES_BROWSER", e.target.value)}
                className="w-full bg-[#0D0F14] border border-[#232838] rounded-lg px-3 py-2 text-xs text-slate-100"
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
                  className="flex-1 bg-[#0D0F14] border border-[#232838] rounded-lg px-3 py-2 text-xs text-slate-100"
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
            {ytMsg && <span className="text-xs text-slate-300">{ytMsg}</span>}
          </div>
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
