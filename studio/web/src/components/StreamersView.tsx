import React, { useEffect, useState } from "react";
import {
  Loader2,
  Play,
  Plus,
  Radio,
  RefreshCw,
  Trash2,
} from "lucide-react";
import { api } from "../api";
import { isRetentionMode } from "../utils/configNorm";
import type { AssetsInfo, Preset, Project, Streamer, StudioConfig } from "../types";

interface Props {
  presets: Preset[];
  assets: AssetsInfo | null;
  currentConfig: StudioConfig;
  onProjectQueued: (project: Project) => void;
}

export const StreamersView: React.FC<Props> = ({
  presets,
  assets,
  currentConfig,
  onProjectQueued,
}) => {
  const [streamers, setStreamers] = useState<Streamer[]>([]);
  const [loading, setLoading] = useState(true);
  const [checkingAll, setCheckingAll] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  // Add streamer form
  const [url, setUrl] = useState("");
  const [name, setName] = useState("");
  const [intervalMin, setIntervalMin] = useState(30);
  const [autoStart, setAutoStart] = useState(true);
  const [selectedPresetId, setSelectedPresetId] = useState("__current__");
  const [clipCount, setClipCount] = useState<number>(currentConfig.ai_count || 5);
  const [cropMode, setCropMode] = useState<StudioConfig["crop_mode"]>(currentConfig.crop_mode || "split");
  const [bannerFile, setBannerFile] = useState<string>(currentConfig.banner_file || "");
  const [retentionPreset, setRetentionPreset] = useState<string>(currentConfig.retention_preset || "");
  const [adding, setAdding] = useState(false);

  const load = async () => {
    setLoading(true);
    try {
      const res = await api.streamers();
      setStreamers(res.streamers || []);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const handleSelectPreset = (id: string) => {
    setSelectedPresetId(id);
    const src =
      id === "__current__"
        ? currentConfig
        : presets.find((p) => p.id === id)?.config || currentConfig;
    setClipCount(src.ai_count || 5);
    setCropMode(src.crop_mode || "split");
    setBannerFile(src.banner_file || "");
    setRetentionPreset(src.retention_preset || "");
  };

  const handleAdd = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!url.trim()) return;
    setAdding(true);
    setError("");
    setNotice("");
    try {
      const baseCfg =
        selectedPresetId === "__current__"
          ? { ...currentConfig }
          : { ...(presets.find((p) => p.id === selectedPresetId)?.config || currentConfig) };
      const finalPreset: Partial<StudioConfig> = {
        ...baseCfg,
        source_mode: url.toLowerCase().includes("twitch.tv") ? "stream_vod" : baseCfg.source_mode || "video",
        ai_count: Number(clipCount) || 5,
        crop_mode: cropMode,
        banner_file: bannerFile,
        retention_preset: isRetentionMode(cropMode) ? retentionPreset : "",
        retention_videos: [],
        retention_video: "",
        retention_enabled: isRetentionMode(cropMode) && Boolean(retentionPreset),
      };
      const res = await api.createStreamer({
        url: url.trim(),
        name: name.trim(),
        auto_start: autoStart,
        check_interval_min: intervalMin,
        preset: finalPreset,
      });
      setStreamers(res.streamers || []);
      setUrl("");
      setName("");
      setNotice(`Канал добавлен: ${res.streamer.name}`);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setAdding(false);
    }
  };

  const handleCheckAll = async () => {
    setCheckingAll(true);
    setError("");
    setNotice("");
    try {
      const res = await api.checkStreamers();
      setStreamers(res.streamers || []);
      setNotice("Проверка всех каналов завершена.");
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setCheckingAll(false);
    }
  };

  const handleCheckOne = async (sid: string) => {
    setBusyId(sid);
    setError("");
    try {
      const res = await api.checkStreamers(sid);
      setStreamers(res.streamers || []);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyId(null);
    }
  };

  const handleToggleAutoStart = async (st: Streamer) => {
    setBusyId(st.id);
    try {
      const res = await api.patchStreamer(st.id, { auto_start: !st.auto_start });
      setStreamers(res.streamers || []);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyId(null);
    }
  };

  const handleCutLatest = async (sid: string) => {
    setBusyId(sid);
    setError("");
    try {
      const res = await api.cutLatestStreamerVod(sid);
      setStreamers((prev) => prev.map((x) => (x.id === sid ? res.streamer : x)));
      setNotice(`Проект «${res.project.title}» поставлен в очередь на нарезку.`);
      onProjectQueued(res.project);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyId(null);
    }
  };

  const handleDelete = async (sid: string) => {
    setBusyId(sid);
    try {
      const res = await api.deleteStreamer(sid);
      setStreamers(res.streamers || []);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyId(null);
    }
  };

  const banners = assets?.banners || [];
  const retentions = assets?.retention_presets || [];

  return (
    <div className="flex-1 overflow-y-auto p-6 space-y-6 bg-[#09090B]">
      <div className="max-w-5xl mx-auto space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-lg font-bold text-white flex items-center gap-2">
              <Radio className="w-5 h-5 text-[#F4F4F5]" />
              📡 Отслеживание стримеров
            </h1>
            <p className="text-[13px] text-slate-400 mt-0.5">
              Автоматическая проверка новых VOD на YouTube и Twitch с постановкой в единую очередь нарезки
            </p>
          </div>
          <button
            type="button"
            disabled={checkingAll || streamers.length === 0}
            onClick={handleCheckAll}
            className="px-3.5 py-2 rounded-xl bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] disabled:opacity-45 text-[13px] font-semibold inline-flex items-center gap-1.5 transition"
          >
            {checkingAll ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
            ) : (
              <RefreshCw className="w-3.5 h-3.5" />
            )}
            🔄 Проверить сейчас
          </button>
        </div>

        {error && (
          <div className="rounded-xl bg-[#18181B] border border-[#E57373]/30 px-4 py-2.5 text-[13px] text-[#E57373]">
            {error}
          </div>
        )}
        {notice && (
          <div className="rounded-xl bg-[#18181B] border border-white/[0.12] px-4 py-2.5 text-[13px] text-[#D4D4D8]">
            {notice}
          </div>
        )}

        {/* Add streamer form */}
        <form
          onSubmit={handleAdd}
          className="rounded-2xl bg-[#111113] border border-white/[0.07] p-4 space-y-3.5"
        >
          <div className="text-[13px] font-semibold text-slate-200 flex items-center gap-1.5">
            <Plus className="w-3.5 h-3.5 text-[#F4F4F5]" />
            Добавить стримера
          </div>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            <div className="md:col-span-2">
              <label className="block text-[13px] text-slate-400 mb-1">
                Ссылка на канал (YouTube @handle/channel или Twitch)
              </label>
              <input
                type="text"
                required
                value={url}
                onChange={(e) => setUrl(e.target.value)}
                placeholder="https://www.twitch.tv/streamer или https://www.youtube.com/@channel"
                className="w-full px-3 py-2 rounded-xl bg-[#09090B] border border-white/[0.07] text-[13px] text-white focus:outline-none focus:border-white/[0.16]"
              />
            </div>
            <div>
              <label className="block text-[13px] text-slate-400 mb-1">
                Имя (необязательно)
              </label>
              <input
                type="text"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="Автоопределение"
                className="w-full px-3 py-2 rounded-xl bg-[#09090B] border border-white/[0.07] text-[13px] text-white focus:outline-none focus:border-white/[0.16]"
              />
            </div>
          </div>

          <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
            <div>
              <label className="block text-[13px] text-slate-400 mb-1">Базовый пресет</label>
              <select
                value={selectedPresetId}
                onChange={(e) => handleSelectPreset(e.target.value)}
                className="w-full px-2.5 py-2 rounded-xl bg-[#09090B] border border-white/[0.07] text-[13px] text-white"
              >
                <option value="__current__">Текущие из Студии</option>
                {presets.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-[13px] text-slate-400 mb-1">Компоновка 9:16</label>
              <select
                value={cropMode}
                onChange={(e) => {
                  const mode = e.target.value as StudioConfig["crop_mode"];
                  setCropMode(mode);
                  if (!isRetentionMode(mode)) setRetentionPreset("");
                }}
                className="w-full px-2.5 py-2 rounded-xl bg-[#09090B] border border-white/[0.07] text-[13px] text-white"
              >
                <option value="split">Сплит + Вебка</option>
                <option value="webcam_retention">Вебка + залипалка</option>
                <option value="webcam_blur">Вебка по центру + блюр</option>
                <option value="auto">Умный кроп</option>
                <option value="blur">Размытый фон</option>
                <option value="center">Центр-кроп</option>
                <option value="full_retention">Фулл + Залипалка</option>
              </select>
            </div>
            <div>
              <label className="block text-[13px] text-slate-400 mb-1">Баннер</label>
              <select
                value={bannerFile}
                onChange={(e) => setBannerFile(e.target.value)}
                className="w-full px-2.5 py-2 rounded-xl bg-[#09090B] border border-white/[0.07] text-[13px] text-white"
              >
                <option value="">Без баннера</option>
                {banners.map((b) => (
                  <option key={b.name} value={b.name}>
                    {b.name}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-[13px] text-slate-400 mb-1">Залипалка низ</label>
              <select
                value={isRetentionMode(cropMode) ? retentionPreset : ""}
                disabled={!isRetentionMode(cropMode)}
                onChange={(e) => setRetentionPreset(e.target.value)}
                className="w-full px-2.5 py-2 rounded-xl bg-[#09090B] border border-white/[0.07] text-[13px] text-white disabled:opacity-40"
              >
                <option value="">Без залипалки</option>
                {retentions.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.name}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-[13px] text-slate-400 mb-1">Клипов / Интервал</label>
              <div className="flex gap-1.5">
                <input
                  type="number"
                  min={1}
                  max={200}
                  value={clipCount}
                  onChange={(e) => setClipCount(Number(e.target.value) || 5)}
                  title="Количество клипов"
                  className="w-1/2 px-2 py-2 rounded-xl bg-[#09090B] border border-white/[0.07] text-[13px] text-white"
                />
                <select
                  value={intervalMin}
                  onChange={(e) => setIntervalMin(Number(e.target.value))}
                  title="Интервал проверки (мин)"
                  className="w-1/2 px-2 py-2 rounded-xl bg-[#09090B] border border-white/[0.07] text-[13px] text-white"
                >
                  <option value={15}>15м</option>
                  <option value={30}>30м</option>
                  <option value={60}>1ч</option>
                  <option value={120}>2ч</option>
                </select>
              </div>
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
            <label className="inline-flex items-center gap-2 text-[13px] text-slate-300 cursor-pointer">
              <input
                type="checkbox"
                checked={autoStart}
                onChange={(e) => setAutoStart(e.target.checked)}
                className="accent-[#E4E4E7] rounded"
              />
              Автоматически запускать нарезку при появлении нового VOD (строго по 1 проекту в очереди)
            </label>
            <button
              type="submit"
              disabled={adding || !url.trim()}
              className="px-4 py-2 rounded-xl bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] disabled:opacity-45 text-[13px] font-semibold inline-flex items-center gap-1.5 transition"
            >
              {adding ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Plus className="w-3.5 h-3.5" />}
              Добавить стримера
            </button>
          </div>
        </form>

        {/* Streamers cards */}
        {loading ? (
          <div className="py-12 text-center text-[13px] text-slate-500">Загрузка списка стримеров…</div>
        ) : streamers.length === 0 ? (
          <div className="rounded-2xl bg-[#111113] border border-white/[0.07] p-10 text-center text-[13px] text-slate-500">
            Пока нет отслеживаемых каналов. Добавьте ссылку на YouTube- или Twitch-стримера выше.
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3.5">
            {streamers.map((st) => {
              const busy = busyId === st.id;
              return (
                <div
                  key={st.id}
                  className={`rounded-2xl bg-[#111113] border p-4 space-y-3 ${
                    st.new_vod_found ? "border-white/[0.12]" : "border-white/[0.07]"
                  }`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2 flex-wrap">
                        <span
                          className={`text-[12.5px] px-2 py-0.5 rounded-full font-semibold uppercase ${
                            st.platform === "twitch"
                              ? "bg-white/[0.06] text-[#9CA3AF] border border-white/[0.12]"
                              : "bg-red-500/15 text-[#E57373] border border-white/[0.07]"
                          }`}
                        >
                          {st.platform}
                        </span>
                        <h3 className="text-sm font-semibold text-white truncate">{st.name}</h3>
                        {st.new_vod_found && (
                          <span className="text-[12.5px] px-2 py-0.5 rounded-full bg-[#18181B] text-[#D4D4D8] border border-white/[0.12] font-semibold">
                            🆕 Найден новый стрим
                          </span>
                        )}
                      </div>
                      <div className="text-[13px] text-slate-500 truncate mt-0.5">{st.url}</div>
                    </div>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => handleDelete(st.id)}
                      className="p-1.5 rounded-lg text-slate-500 hover:text-[#E57373] hover:bg-[#18181B]"
                      title="Удалить стримера"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </div>

                  <div className="rounded-xl bg-[#09090B] border border-white/[0.07] px-3 py-2 text-[13px] space-y-1">
                    <div className="text-slate-300 truncate">
                      Последний VOD:{" "}
                      <span className="text-slate-200 font-medium">
                        {st.last_vod_title || "ещё не проверялся"}
                      </span>
                    </div>
                    <div className="flex items-center justify-between text-slate-500">
                      <span>
                        Проверен:{" "}
                        {st.last_checked_at
                          ? new Date(st.last_checked_at).toLocaleString("ru-RU")
                          : "—"}
                      </span>
                      <span>Каждые {st.check_interval_min} мин</span>
                    </div>
                    {st.last_error && (
                      <div className="text-[#E57373] truncate" title={st.last_error}>
                        Ошибка: {st.last_error}
                      </div>
                    )}
                  </div>

                  <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5">
                    <label className="inline-flex items-center gap-1.5 text-[13px] text-slate-300 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={st.auto_start}
                        disabled={busy}
                        onChange={() => handleToggleAutoStart(st)}
                        className="accent-[#E4E4E7] rounded"
                      />
                      Автозапуск
                    </label>
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => handleCheckOne(st.id)}
                        className="px-2.5 py-1.5 rounded-lg bg-[#1A1E2B] hover:bg-[#23283A] border border-[#2B3248] text-[13px] text-slate-200 inline-flex items-center gap-1"
                      >
                        {busy ? (
                          <Loader2 className="w-3 h-3 animate-spin" />
                        ) : (
                          <RefreshCw className="w-3 h-3" />
                        )}
                        Проверить
                      </button>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => handleCutLatest(st.id)}
                        className="px-3 py-1.5 rounded-lg bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-[13px] font-semibold inline-flex items-center gap-1"
                      >
                        <Play className="w-3 h-3 fill-current" />
                        ▶ Нарезать новый
                      </button>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
};
