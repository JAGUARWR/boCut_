import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  ChevronDown,
  ChevronUp,
  Clock,
  Download,
  FolderOpen,
  Image as ImageIcon,
  Link2,
  Loader2,
  Music,
  Search,
  Video,
  X,
} from "lucide-react";
import { api } from "../api";
import type { DownloaderProbeResult, DownloaderTask } from "../types";
import { AiDiagnosisCard } from "./AiDiagnosisCard";

const DEFAULT_QUALITIES = [
  { id: "max", label: "Максимальное" },
  { id: "2160p", label: "2160p (4K)" },
  { id: "1440p", label: "1440p (2K)" },
  { id: "1080p", label: "1080p" },
  { id: "720p", label: "720p" },
  { id: "480p", label: "480p" },
  { id: "360p", label: "360p" },
];

function mediaUrlError(raw: string): string {
  const clean = raw.trim();
  if (!clean) return "Вставьте ссылку на видео";
  if (clean.startsWith("-")) return "Введите корректную http(s) ссылку";
  let parsed: URL;
  try {
    parsed = new URL(clean);
  } catch {
    return "Ссылка должна начинаться с http:// или https://";
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    return "Ссылка должна начинаться с http:// или https://";
  }
  const host = parsed.hostname.toLowerCase().replace(/^(www|m|new)\./, "");
  if (host === "vk.com" || host === "vk.ru" || host === "vkvideo.ru") {
    let decodedPath = parsed.pathname || "";
    try { decodedPath = decodeURIComponent(decodedPath); } catch { /* keep raw */ }
    const looksLikeVk =
      /^\/(?:video|clip)-?\d+_\d+/i.test(decodedPath) ||
      /video_ext\.php/i.test(decodedPath) ||
      /(?:^|[?&])z=[^&]*(?:video|clip)-?\d+_\d+/i.test(parsed.search);
    if (!looksLikeVk) {
      return "Нужна ссылка на видео VK Video вида https://vk.com/video-123_456.";
    }
  }
  if (host === "kick.com") {
    const segments = parsed.pathname.split("/").filter(Boolean);
    const valid =
      segments.length === 1 ||
      (segments.length === 3 && segments[1].toLowerCase() === "clips") ||
      (segments.length === 3 &&
        segments[1].toLowerCase() === "videos" &&
        /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(segments[2]));
    if (!valid) {
      return "Нужна ссылка Kick на канал, клип /clips/<id> или запись /videos/<uuid>.";
    }
  }
  return "";
}

function fmtDuration(sec: number): string {
  const s = Math.max(0, Math.round(sec || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
  return `${m}:${String(r).padStart(2, "0")}`;
}

export const DownloaderView: React.FC<{ aiEnabled?: boolean }> = ({ aiEnabled = false }) => {
  const [url, setUrl] = useState("");
  const [probing, setProbing] = useState(false);
  const [probeError, setProbeError] = useState("");
  const [probeData, setProbeData] = useState<DownloaderProbeResult | null>(null);

  const [quality, setQuality] = useState("max");
  const [filename, setFilename] = useState("");
  const [trimOpen, setTrimOpen] = useState(false);
  const [startTime, setStartTime] = useState("");
  const [endTime, setEndTime] = useState("");

  const [startingMode, setStartingMode] = useState<"video" | "audio" | "thumbnail" | null>(null);
  const [actionError, setActionError] = useState("");
  const [tasks, setTasks] = useState<DownloaderTask[]>([]);
  const [downloadsDir, setDownloadsDir] = useState("");
  const timerRef = useRef<number | null>(null);
  const probeRequestRef = useRef(0);

  const loadTasks = useCallback(async () => {
    try {
      const res = await api.downloaderTasks();
      setTasks(res.tasks || []);
      if (res.downloads_dir) setDownloadsDir(res.downloads_dir);
      return res.tasks || [];
    } catch {
      return [];
    }
  }, []);

  useEffect(() => {
    void loadTasks();
    return () => {
      if (timerRef.current !== null) {
        window.clearInterval(timerRef.current);
        timerRef.current = null;
      }
    };
  }, [loadTasks]);

  const hasActiveTasks = tasks.some((t) => t.status === "queued" || t.status === "running");

  useEffect(() => {
    if (!hasActiveTasks) {
      if (timerRef.current !== null) {
        window.clearInterval(timerRef.current);
        timerRef.current = null;
      }
      return;
    }
    if (timerRef.current !== null) return;
    timerRef.current = window.setInterval(() => {
      if (document.hidden) return;
      void loadTasks();
    }, 750);
    return () => {
      if (timerRef.current !== null) {
        window.clearInterval(timerRef.current);
        timerRef.current = null;
      }
    };
  }, [hasActiveTasks, loadTasks]);

  const handleProbe = async () => {
    const clean = url.trim();
    if (!clean) {
      setProbeError("Вставьте ссылку на видео");
      return;
    }
    const linkError = mediaUrlError(clean);
    if (linkError) {
      setProbeError(linkError);
      return;
    }
    const requestId = ++probeRequestRef.current;
    setProbing(true);
    setProbeError("");
    setActionError("");
    try {
      const res = await api.downloaderProbe(clean);
      if (requestId !== probeRequestRef.current) return;
      setProbeData(res);
      setQuality("max");
    } catch (e) {
      if (requestId !== probeRequestRef.current) return;
      setProbeError(e instanceof Error ? e.message : "Не удалось проверить ссылку");
    } finally {
      if (requestId === probeRequestRef.current) setProbing(false);
    }
  };

  const handleStart = async (mode: "video" | "audio" | "thumbnail") => {
    const cleanUrl = url.trim();
    const probeMatches =
      Boolean(probeData?.url) && (probeData?.url || "").trim() === cleanUrl;
    const targetUrl = (probeMatches ? probeData?.url : cleanUrl) || "";
    if (!targetUrl) {
      setActionError("Сначала вставьте ссылку");
      return;
    }
    const linkError = mediaUrlError(targetUrl);
    if (linkError) {
      setActionError(linkError);
      return;
    }
    setStartingMode(mode);
    setActionError("");
    try {
      const res = await api.downloaderStart({
        url: targetUrl,
        mode,
        quality: mode === "video" ? (probeMatches ? quality : "max") : "max",
        start_time: trimOpen && startTime.trim() ? startTime.trim() : undefined,
        end_time: trimOpen && endTime.trim() ? endTime.trim() : undefined,
        filename: filename.trim() || undefined,
        title: probeMatches ? probeData?.title || undefined : undefined,
        thumbnail: probeMatches ? probeData?.thumbnail || undefined : undefined,
      });
      if (res.downloads_dir) setDownloadsDir(res.downloads_dir);
      await loadTasks();
    } catch (e) {
      setActionError(e instanceof Error ? e.message : "Не удалось запустить скачивание");
    } finally {
      setStartingMode(null);
    }
  };

  const qualities = probeData?.qualities?.length ? probeData.qualities : DEFAULT_QUALITIES;

  return (
    <div className="flex-1 h-full overflow-y-auto bg-[#09090B] text-[#F4F4F5] p-6">
      <div className="max-w-4xl mx-auto space-y-5">
        {/* Header */}
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-lg font-semibold text-white tracking-tight">Загрузчик медиа</h1>
            <p className="text-[13px] text-[#A1A1AA] mt-0.5">
              Быстрое скачивание видео, музыки (MP3 с обложкой) и превью по ссылке без нарезки.
            </p>
          </div>
          <button
            type="button"
            onClick={() => {
              void api.downloaderOpenFolder().catch((e) => {
                setActionError(e instanceof Error ? e.message : "Не удалось открыть папку загрузок");
              });
            }}
            className="px-3 py-2 rounded-xl bg-[#18181B] hover:bg-[#222228] border border-white/[0.1] text-[13px] font-medium text-[#E4E4E7] inline-flex items-center gap-1.5 transition"
            title={downloadsDir || "Открыть папку загрузок"}
          >
            <FolderOpen className="w-3.5 h-3.5" />
            Открыть папку загрузок
          </button>
        </div>

        {/* URL Input Card */}
        <section className="bg-[#111113] border border-white/[0.07] rounded-2xl p-4 space-y-4">
          <div className="flex flex-col sm:flex-row gap-2">
            <div className="relative flex-1">
              <Link2 className="w-4 h-4 text-[#A1A1AA] absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
              <input
                type="url"
                value={url}
                onChange={(e) => {
                  setUrl(e.target.value);
                  probeRequestRef.current += 1;
                  setProbing(false);
                  setProbeData(null);
                  setProbeError("");
                }}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    void handleProbe();
                  }
                }}
                placeholder="Вставьте ссылку YouTube, Twitch, VK Video, Kick, TikTok и др.…"
                className="w-full bg-[#09090B] border border-white/[0.08] focus:border-white/[0.2] rounded-xl pl-9 pr-3 py-2.5 text-[13px] text-[#F4F4F5] placeholder:text-[#9CA3AF] outline-none transition"
              />
            </div>
            <button
              type="button"
              disabled={probing || !url.trim()}
              onClick={() => void handleProbe()}
              className="px-4 py-2.5 rounded-xl bg-[#18181B] hover:bg-[#222228] border border-white/[0.12] text-[13px] font-medium text-[#F4F4F5] inline-flex items-center justify-center gap-1.5 disabled:opacity-45 transition shrink-0"
            >
              {probing ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Search className="w-3.5 h-3.5" />}
              {probing ? "Проверка…" : "Проверить"}
            </button>
          </div>

          {probeError && (
            <div className="text-[13px] text-[#E8A0A0] bg-[#18181B] border border-white/[0.07] rounded-xl px-3 py-2">
              {probeError}
            </div>
          )}

          {/* Probed Media Preview */}
          {probeData && (
            <div className="flex flex-col sm:flex-row gap-3.5 p-3 rounded-xl bg-[#09090B] border border-white/[0.07]">
              {probeData.thumbnail ? (
                <div className="w-full sm:w-44 aspect-video rounded-lg overflow-hidden bg-[#18181B] shrink-0">
                  <img
                    src={probeData.thumbnail}
                    alt={probeData.title}
                    className="w-full h-full object-cover"
                  />
                </div>
              ) : (
                <div className="w-full sm:w-44 aspect-video rounded-lg bg-[#18181B] flex items-center justify-center text-[#A1A1AA] shrink-0">
                  <Video className="w-6 h-6" />
                </div>
              )}
              <div className="min-w-0 flex-1 flex flex-col justify-between gap-2">
                <div>
                  <div className="text-sm font-medium text-white line-clamp-2">{probeData.title}</div>
                  {probeData.uploader && (
                    <div className="text-[13px] text-[#A1A1AA] mt-1 truncate">{probeData.uploader}</div>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-2 text-[13px] text-[#9CA3AF]">
                  {probeData.duration > 0 && (
                    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-[#18181B] border border-white/[0.07] tabular-nums">
                      <Clock className="w-3 h-3" />
                      {fmtDuration(probeData.duration)}
                    </span>
                  )}
                  <span className="px-2 py-0.5 rounded bg-[#18181B] border border-white/[0.07]">
                    Доступно качеств: {Math.max(1, qualities.length - 1)}
                  </span>
                </div>
              </div>
            </div>
          )}

          {/* Options Row: Quality + Optional Filename */}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div>
              <label className="block text-[13px] text-[#A1A1AA] mb-1">Качество видео</label>
              <select
                value={quality}
                onChange={(e) => setQuality(e.target.value)}
                className="w-full bg-[#09090B] border border-white/[0.08] rounded-xl px-3 py-2 text-[13px] text-[#F4F4F5] outline-none"
              >
                {qualities.map((q) => (
                  <option key={q.id} value={q.id}>
                    {q.label}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-[13px] text-[#A1A1AA] mb-1">Имя файла (опционально)</label>
              <input
                type="text"
                value={filename}
                onChange={(e) => setFilename(e.target.value)}
                placeholder="Оставьте пустым для названия из ролика"
                className="w-full bg-[#09090B] border border-white/[0.08] rounded-xl px-3 py-2 text-[13px] text-[#F4F4F5] placeholder:text-[#9CA3AF] outline-none"
              />
            </div>
          </div>

          {/* Collapsible Time Range */}
          <div className="rounded-xl bg-[#09090B] border border-white/[0.07] overflow-hidden">
            <button
              type="button"
              onClick={() => setTrimOpen((v) => !v)}
              className="w-full px-3 py-2 flex items-center justify-between text-[13px] text-[#D4D4D8] hover:bg-white/[0.03] transition"
            >
              <span className="inline-flex items-center gap-1.5">
                <Clock className="w-3.5 h-3.5 text-[#9CA3AF]" />
                Обрезка по времени (опционально)
              </span>
              {trimOpen ? <ChevronUp className="w-3.5 h-3.5 text-[#9CA3AF]" /> : <ChevronDown className="w-3.5 h-3.5 text-[#9CA3AF]" />}
            </button>
            {trimOpen && (
              <div className="px-3 pb-3 pt-1 grid grid-cols-2 gap-3 border-t border-white/[0.06]">
                <div>
                  <label className="block text-[12.5px] text-[#9CA3AF] mb-1">От (например 00:30 или 1:05:00)</label>
                  <input
                    type="text"
                    value={startTime}
                    onChange={(e) => setStartTime(e.target.value)}
                    placeholder="00:00"
                    className="w-full bg-[#111113] border border-white/[0.08] rounded-lg px-2.5 py-1.5 text-[13px] font-mono text-[#F4F4F5] placeholder:text-[#9CA3AF] outline-none"
                  />
                </div>
                <div>
                  <label className="block text-[12.5px] text-[#9CA3AF] mb-1">До (например 01:45)</label>
                  <input
                    type="text"
                    value={endTime}
                    onChange={(e) => setEndTime(e.target.value)}
                    placeholder="Конец"
                    className="w-full bg-[#111113] border border-white/[0.08] rounded-lg px-2.5 py-1.5 text-[13px] font-mono text-[#F4F4F5] placeholder:text-[#9CA3AF] outline-none"
                  />
                </div>
              </div>
            )}
          </div>

          {/* Action Buttons */}
          <div className="flex flex-wrap items-center gap-2.5 pt-1">
            <button
              type="button"
              disabled={startingMode !== null || !url.trim()}
              onClick={() => void handleStart("video")}
              className="px-4 py-2.5 rounded-xl bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-[13px] font-semibold inline-flex items-center gap-1.5 disabled:opacity-45 transition"
            >
              {startingMode === "video" ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <Download className="w-3.5 h-3.5" />
              )}
              Скачать видео
            </button>
            <button
              type="button"
              disabled={startingMode !== null || !url.trim()}
              onClick={() => void handleStart("audio")}
              className="px-4 py-2.5 rounded-xl bg-[#18181B] hover:bg-[#222228] border border-white/[0.12] text-[#F4F4F5] text-[13px] font-medium inline-flex items-center gap-1.5 disabled:opacity-45 transition"
            >
              {startingMode === "audio" ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <Music className="w-3.5 h-3.5" />
              )}
              Скачать музыку (MP3)
            </button>
            <button
              type="button"
              disabled={startingMode !== null || !url.trim()}
              onClick={() => void handleStart("thumbnail")}
              className="px-4 py-2.5 rounded-xl bg-[#18181B] hover:bg-[#222228] border border-white/[0.1] text-[#D4D4D8] text-[13px] font-medium inline-flex items-center gap-1.5 disabled:opacity-45 transition"
            >
              {startingMode === "thumbnail" ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <ImageIcon className="w-3.5 h-3.5" />
              )}
              Скачать превью
            </button>
          </div>

          {actionError && (
            <div className="text-[13px] text-[#E8A0A0] bg-[#18181B] border border-white/[0.07] rounded-xl px-3 py-2">
              {actionError}
            </div>
          )}
        </section>

        {/* Downloads Queue / History */}
        <section className="bg-[#111113] border border-white/[0.07] rounded-2xl p-4 space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-white">Загрузки ({tasks.length})</h2>
            {downloadsDir && (
              <span className="text-[13px] text-[#A1A1AA] truncate max-w-md" title={downloadsDir}>
                {downloadsDir}
              </span>
            )}
          </div>

          {tasks.length === 0 ? (
            <div className="py-8 text-center text-[13px] text-[#A1A1AA]">
              Здесь появятся активные и завершённые скачивания.
            </div>
          ) : (
            <div className="space-y-2.5">
              {tasks.map((t) => {
                const active = t.status === "queued" || t.status === "running";
                const pct = Math.max(0, Math.min(100, Math.round(t.progress_pct || 0)));
                const modeLabel = t.mode === "audio" ? "MP3" : t.mode === "thumbnail" ? "Превью" : "MP4";
                return (
                  <div
                    key={t.id}
                    className="rounded-xl bg-[#09090B] border border-white/[0.07] p-3 space-y-2"
                  >
                    <div className="flex items-start justify-between gap-3">
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-2">
                          <span className="px-1.5 py-0.5 rounded bg-[#18181B] border border-white/[0.08] text-[12.5px] font-medium text-[#E4E4E7] shrink-0">
                            {modeLabel} · {t.quality}
                          </span>
                          <span className="text-[13px] font-medium text-[#F4F4F5] truncate" title={t.title}>
                            {t.title}
                          </span>
                        </div>
                        <div className="text-[13px] text-[#A1A1AA] mt-1 flex flex-wrap items-center gap-2 tabular-nums">
                          <span>{t.stage}</span>
                          {active && pct > 0 && <span>· {pct}%</span>}
                          {t.speed && <span>· {t.speed}</span>}
                          {t.eta && <span>· ETA {t.eta}</span>}
                        </div>
                        {t.error && (
                          <div className="text-[13px] text-[#E8A0A0] mt-1 break-words">{t.error}</div>
                        )}
                        {t.error && (
                          <AiDiagnosisCard
                            aiEnabled={aiEnabled}
                            error={t.error}
                            compact
                          />
                        )}
                      </div>

                      <div className="flex items-center gap-1.5 shrink-0">
                        {active && (
                          <button
                            type="button"
                            onClick={() => {
                              void api
                                .downloaderCancel(t.id)
                                .then(() => loadTasks())
                                .catch((e) => {
                                  setActionError(e instanceof Error ? e.message : "Не удалось отменить загрузку");
                                });
                            }}
                            className="px-2.5 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#27272A] border border-white/[0.1] text-[13px] text-[#E4E4E7] inline-flex items-center gap-1 transition"
                          >
                            <X className="w-3 h-3" />
                            Отмена
                          </button>
                        )}
                        {t.status === "done" && (
                          <button
                            type="button"
                            onClick={() => {
                              void api.downloaderOpenFolder(t.output_path).catch((e) => {
                                setActionError(e instanceof Error ? e.message : "Не удалось открыть папку");
                              });
                            }}
                            className="px-2.5 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#27272A] border border-white/[0.1] text-[13px] text-[#E4E4E7] inline-flex items-center gap-1 transition"
                          >
                            <FolderOpen className="w-3 h-3" />
                            Открыть папку
                          </button>
                        )}
                      </div>
                    </div>

                    {active && (
                      <div className="h-[3px] w-full rounded-full bg-[#27272A] overflow-hidden">
                        <div
                          className="h-full bg-[#FAFAFA] transition-[width] duration-300"
                          style={{ width: `${pct}%` }}
                        />
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </section>
      </div>
    </div>
  );
};
