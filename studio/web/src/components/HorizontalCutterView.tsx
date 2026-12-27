import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  ArrowDown, ArrowRight, ArrowUp, CheckCircle2, Clapperboard, Download, FileVideo,
  FolderOpen, HardDrive, Link2, Loader2, Maximize, Pause, Play, Plus, RefreshCw, RotateCcw, RotateCw,
  Scissors, Trash2, Upload, Volume2, VolumeX, X,
} from "lucide-react";
import { api, authHeaders, nativePickVideo, type CensorMode, type HorizontalCacheEntry, type HorizontalJob, type HorizontalSource, type HorizontalState } from "../api";
import type { BannerAsset } from "../types";
import { isEditableTarget } from "../utils/uiScale";
import "./HorizontalCutterView.css";

interface Cut {
  id: number;
  title: string;
  start: string;
  end: string;
}

const limit = 200;
const empty: HorizontalState = { source: null, job: null };
const message = (e: unknown) => e instanceof Error ? e.message : "Не удалось выполнить операцию.";
const working = (job: HorizontalJob | null) => job?.status === "running" || job?.status === "cancelling";

function time(seconds: number, precise = true) {
  const ms = Math.max(0, Math.round(seconds * 1000));
  const pad = (n: number) => String(Math.floor(n)).padStart(2, "0");
  const base = [pad(ms / 3600000), pad(ms / 60000 % 60), pad(ms / 1000 % 60)].join(":");
  return precise ? base + "." + String(ms % 1000).padStart(3, "0") : base;
}

function parseTime(value: string) {
  const parts = value.trim().replace(",", ".").split(":");
  if (parts.length > 3 || !/^\d+(?::\d{1,2}){0,2}(?:\.\d{1,3})?$/.test(parts.join(":"))) return NaN;
  if (parts.slice(1).some(n => Number(n) >= 60)) return NaN;
  const seconds = parts.reduce((total, n) => total * 60 + Number(n), 0);
  return Number.isSafeInteger(Math.round(seconds * 1000)) ? seconds : NaN;
}

function lengthText(seconds: number) {
  return seconds > 0 && seconds < 60 ? Number(seconds.toFixed(3)) + " с" : time(seconds, false);
}

function range(item: Pick<Cut, "start" | "end">, duration: number) {
  const start = parseTime(item.start);
  const end = parseTime(item.end);
  // A displayed last millisecond may be rounded up from ffprobe's microseconds.
  const final = end === Math.round(duration * 1000) / 1000 ? duration : end;
  return { start, end: final, valid: start >= 0 && start < final && final <= duration };
}

function BannerPreview({ file, mode, scale, position }: {
  file: string; mode: string; scale: string; position: string;
}) {
  const [url, setUrl] = useState("");
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    const params = new URLSearchParams({ bg_mode: mode, similarity: mode === "black" ? "0.12" : "0.2" });
    let objectUrl = "";
    setFailed(false);
    setUrl("");
    fetch(`/api/banners/${encodeURIComponent(file)}/preview?${params}`, {
      headers: authHeaders(), signal: controller.signal,
    }).then(response => {
      if (!response.ok) throw Error();
      return response.blob();
    }).then(blob => {
      if (controller.signal.aborted) return;
      objectUrl = URL.createObjectURL(blob);
      setUrl(objectUrl);
    }).catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [file, mode]);
  const ratio = Number(scale.replace(",", "."));
  return <div className="hc-preview" data-position={position}>
    {url && <img alt="" src={url} style={{width: 100 * Math.min(1, Math.max(0.1, ratio || 0.35)) + "%"}}/>}
    <span>{failed ? "Превью недоступно" : url ? "Положение баннера" : "Загрузка баннера…"}</span>
  </div>;
}

function Player({ active, source, video, bounds, rows, mark, onError, children }: {
  rows: ReturnType<typeof range>[];
  children?: React.ReactNode;
  active: boolean;
  source: HorizontalSource | null;
  video: React.RefObject<HTMLVideoElement>;
  bounds: ReturnType<typeof range>;
  mark: (side: "start" | "end") => void;
  onError: (text: string) => void;
}) {
  const [position, setPosition] = useState(0);
  const [zoomStart, setZoomStart] = useState<number | null>(null);
  const [speed, setSpeed] = useState(1);
  const [playing, setPlaying] = useState(false);
  const [muted, setMuted] = useState(false);
  const duration = source?.duration ?? 0;
  const start = zoomStart ?? 0;
  const end = zoomStart === null ? duration : Math.min(start + 60, duration);
  const centerOn = (t: number) => Math.max(0, Math.min(t - 30, duration - 60));
  useEffect(() => {
    if (zoomStart !== null && (position < start || position > end)) setZoomStart(centerOn(position));
  }, [position, start, end, zoomStart, duration]);

  const toggle = useCallback(() => {
    const v = video.current;
    if (!v) return;
    if (v.paused) void v.play().catch(e => {
      if (e.name !== "AbortError") onError("Не удалось начать воспроизведение. Откройте видео заново.");
    });
    else v.pause();
  }, [video, onError]);

  const seek = useCallback((value: number) => {
    const v = video.current;
    if (!v) return;
    v.currentTime = Math.max(0, Math.min(value, duration));
    setPosition(v.currentTime);
  }, [video, duration]);

  useEffect(() => {
    if (!active) video.current?.pause();
    if (!active || !source) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey || event.isComposing ||
          document.querySelector('[role="dialog"]') || isEditableTarget(event.target)) return;
      if (event.code === "Space") {
        if (!event.repeat) toggle();
      } else if (event.code === "KeyI") mark("start");
      else if (event.code === "KeyO") mark("end");
      else if (event.code === "ArrowLeft" || event.code === "ArrowRight") {
        const step = event.shiftKey ? 1 : 5;
        seek((video.current?.currentTime ?? 0) + (event.code === "ArrowLeft" ? -step : step));
      } else return;
      event.preventDefault();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [active, source, mark, seek, toggle, video]);

  const percent = (seconds: number) => (end > start ? seconds * 100 / (end - start) : 0) + "%";
  const region = (r: ReturnType<typeof range>, key: number) =>
    r.valid && r.end > start && r.start < end && <div key={key}
      className={key < 0 ? "hc-region" : "hc-mark"} style={{
        left: percent(Math.max(0, r.start - start)),
        width: percent(Math.min(end, r.end) - Math.max(start, r.start)),
      }} />;
  return (
    <>
      <div className="hc-stage">
        <div className="hc-frame">
          {source ? (
            <video
              ref={video} src={source.url} preload="metadata" playsInline muted={muted}
              aria-label="Исходное видео" onClick={toggle}
              onTimeUpdate={e => setPosition(e.currentTarget.currentTime)}
              onSeeked={e => setPosition(e.currentTarget.currentTime)}
              onPlay={() => setPlaying(true)} onPause={() => setPlaying(false)}
              onError={() => onError("Плеер не смог открыть запись. Проверьте файл и его доступность.")}
            />
          ) : (
            <div className="hc-placeholder">
              <Clapperboard size={36} strokeWidth={1.4} />
              <strong>Видео для нарезки</strong>
              <span>Откройте файл или загрузите запись по ссылке</span>
            </div>
          )}
          {source && children}
        </div>
      </div>
      <div className="hc-toolbar">
        <button disabled={!source} onClick={() => seek((video.current?.currentTime ?? position) - 5)} title="Назад на 5 секунд (←)" aria-label="Назад на 5 секунд">
          <RotateCcw size={16} /> 5
        </button>
        <button className="hc-play" disabled={!source} onClick={toggle} title="Воспроизведение или пауза (Пробел)"
          aria-label={playing ? "Пауза" : "Воспроизвести"}>
          {playing ? <Pause size={16} fill="currentColor" /> : <Play size={16} fill="currentColor" />}
        </button>
        <button disabled={!source} onClick={() => seek((video.current?.currentTime ?? position) + 5)} title="Вперёд на 5 секунд (→)" aria-label="Вперёд на 5 секунд">
          5 <RotateCw size={16} />
        </button>
        <div className="hc-clock"><b>{time(position)}</b> / {time(duration, false)}</div>
        <select className="hc-speed" disabled={!source} aria-label="Скорость просмотра" value={speed}
          onChange={e => {
            const next = Number(e.target.value);
            if (video.current) video.current.playbackRate = next;
            setSpeed(next);
          }}>
          {[0.5, 0.75, 1, 1.25, 1.5, 1.75, 2].map(n => <option value={n} key={n}>{n}×</option>)}
        </select>
        <button disabled={!source} onClick={() => setMuted(!muted)} aria-label={muted ? "Включить звук" : "Выключить звук"}>
          {muted ? <VolumeX size={17} /> : <Volume2 size={17} />}
        </button>
        <button disabled={!source} title="На весь экран" aria-label="На весь экран"
          onClick={() => void video.current?.requestFullscreen().catch(() => onError("Полноэкранный режим недоступен."))}>
          <Maximize size={16} />
        </button>
      </div>
      <div className="hc-track">
        <div className="hc-rail">
          {rows.map(region)}
          {region(bounds, -1)}
          <div className="hc-cursor" style={{ left: percent(Math.min(end, Math.max(start, position)) - start) }} />
        </div>
        <input aria-label="Время воспроизведения" aria-valuetext={time(position)} type="range"
          min={start} max={end || 1} step={0.001} value={position} disabled={!source}
          onChange={e => seek(Number(e.target.value))} onPointerUp={e => e.currentTarget.blur()} />
      </div>
      {duration > 60 && <div className="hc-scale">
        <button aria-pressed={zoomStart !== null} title="Увеличить минуту вокруг курсора"
          onClick={() => setZoomStart(zoomStart === null ? centerOn(position) : null)}>
          {zoomStart === null ? "Приблизить · 60 с" : "Вся запись"}
        </button>
        <span>{time(start, false)} – {time(end, false)}</span>
        <span>Shift + ← / → · 1 с</span>
      </div>}
    </>
  );
}

function SegmentRow({ item, index, count, duration, selected, locked, edit, jump, move, remove }: {
  item: Cut; index: number; count: number; duration: number; selected: boolean; locked: boolean;
  edit: (patch: Partial<Cut>) => void;
  jump: () => void; move: (offset: number) => void; remove: () => void;
}) {
  const bounds = range(item, duration);
  const num = String(index + 1).padStart(2, "0");
  const field = (side: "start" | "end") => (
    <input className="hc-time" disabled={locked} aria-invalid={!bounds.valid}
      aria-label={(side === "start" ? "Начало " : "Конец ") + num}
      title="ЧЧ:ММ:СС.мс, ММ:СС или секунды" value={item[side]}
      onChange={e => edit({ [side]: e.target.value })}
      onBlur={() => {
        const value = parseTime(item[side]);
        if (Number.isFinite(value)) edit({ [side]: time(value) });
      }}
      onKeyDown={e => { if (e.key === "Enter") e.currentTarget.blur(); }} />
  );
  return (
    <li className={selected ? "hc-cut hc-selected" : "hc-cut"} onClick={e => {
      if (!(e.target as HTMLElement).closest("button,input")) jump();
    }}>
      <div className="hc-row">
        <button className="hc-jump" onClick={jump} aria-label={"Перейти к отрезку " + num} title="Перейти к началу">
          <Play size={11} fill="currentColor" /> {num}
        </button>
        <input className="hc-title" disabled={locked} aria-label={"Название " + num} maxLength={160}
          placeholder={"Отрезок " + num} value={item.title} onChange={e => edit({title: e.target.value})} />
        <button disabled={locked || !index} onClick={() => move(-1)} aria-label="Выше" title="Выше"><ArrowUp size={15}/></button>
        <button disabled={locked || index === count - 1} onClick={() => move(1)} aria-label="Ниже" title="Ниже"><ArrowDown size={15}/></button>
        <button disabled={locked} onClick={remove} aria-label={"Удалить отрезок " + num} title="Удалить"><Trash2 size={14}/></button>
      </div>
      <div className="hc-row">
        {field("start")} <ArrowRight size={13} /> {field("end")}
        <span className="hc-length">{bounds.valid ? lengthText(bounds.end - bounds.start) : "Проверьте"}</span>
      </div>
    </li>
  );
}

export default function HorizontalCutterView({ active }: { active: boolean }) {
  const video = useRef<HTMLVideoElement>(null);
  const nextId = useRef(1);
  const list = useRef<HTMLOListElement>(null);
  const added = useRef(false);
  const [state, setState] = useState<HorizontalState>(empty);
  const [result, setResult] = useState<HorizontalJob | null>(null);
  const [showFiles, setShowFiles] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [pollError, setPollError] = useState("");
  const [input, setInput] = useState("");
  const [cuts, setCuts] = useState<Cut[]>([]);
  const [selected, setSelected] = useState<number | null>(null);
  const [draft, setDraft] = useState({start: time(0), end: time(0)});
  const [merge, setMerge] = useState(false);
  const [copy, setCopy] = useState(false);
  const [censor, setCensor] = useState(false);
  const [censorMode, setCensorMode] = useState<CensorMode>("beep");
  const restoredCuts = useRef<Cut[]>([]);
  const pendingDraft = useRef<(() => Promise<void>) | null>(null);
  const saves = useRef(Promise.resolve());
  const [draftStatus, setDraftStatus] = useState("");
  const [cacheItems, setCacheItems] = useState<HorizontalCacheEntry[]>([]);
  const [cacheOpen, setCacheOpen] = useState(false);
  const [cacheBusy, setCacheBusy] = useState("");
  const [cacheMsg, setCacheMsg] = useState("");
  const [banners, setBanners] = useState<BannerAsset[]>([]);
  const [bannerOpen, setBannerOpen] = useState(false);
  const [bannerFile, setBannerFile] = useState("");
  const [bannerMode, setBannerMode] = useState<"overlay" | "midroll_pause">("overlay");
  const [bannerTiming, setBannerTiming] = useState<"middle" | "start" | "end" | "custom">("middle");
  const [bannerAt, setBannerAt] = useState("0");
  const [bannerDur, setBannerDur] = useState("5");
  const [bannerScale, setBannerScale] = useState("0.35");
  const [bannerPos, setBannerPos] = useState<"bottom" | "top" | "center" | "bottom_right" | "bottom_left">("bottom");
  const [bannerBg, setBannerBg] = useState<"none" | "green" | "black" | "black_screen">("none");
  const [previewBanner, setPreviewBanner] = useState(true);
  const [bannerAudio, setBannerAudio] = useState(false);
  const [bannerBusy, setBannerBusy] = useState(false);
  const [bannerMsg, setBannerMsg] = useState("");
  const { source, job } = state;
  const duration = source?.duration ?? 0;
  const busy = working(job);
  const canCopy = source?.copy_ok || (censor && source?.video_copy_ok);
  const analyzing = busy && job?.kind === "export";
  const locked = loading || busy;
  const current = cuts.find(c => c.id === selected);
  const bounds = range(current || draft, duration);
  const rows = cuts.map(c => ({...range(c, duration), title: c.title}));
  const invalid = rows.findIndex(r => !r.valid);
  const total = rows.reduce((v, r) => v + (r.valid ? r.end - r.start : 0), 0);

  const refreshCache = useCallback(async () => {
    try {
      const res = await api.horizontalCache();
      setCacheItems(res.cache || res.items || []);
      setCacheMsg("");
    } catch (e) {
      setCacheMsg("Кэш недоступен. " + message(e));
    }
  }, []);

  const refreshBanners = useCallback(async () => {
    try {
      const res = await api.listBanners();
      setBanners(res.banners || []);
    } catch (e) {
      setBannerMsg(message(e));
    }
  }, []);

  const uploadBannerFile = async (file: File) => {
    setBannerBusy(true);
    setBannerMsg("");
    try {
      const res = await api.uploadBanner(file);
      setBanners(res.banners || []);
      setBannerFile(res.uploaded.name);
      setBannerMsg("Баннер загружен и выбран.");
    } catch (e) {
      setError(message(e));
    } finally {
      setBannerBusy(false);
    }
  };

  useEffect(() => {
    if (bannerFile) setCopy(false);
  }, [bannerFile]);

  const accept = useCallback((next: HorizontalState) => {
    setState(next);
    setPollError("");
    if (next.job?.status === "error") setError(next.job.error);
    if (next.job?.kind === "export" && next.job.status === "done") {
      setResult(next.job);
      setShowFiles(true);
    }
  }, []);

  useEffect(() => {
    if (!active) return;
    let stale = false;
    api.horizontalState().then(s => { if (!stale) accept(s); })
      .catch(e => { if (!stale) setError(message(e)); })
      .finally(() => { if (!stale) setLoading(false); });
    return () => { stale = true; };
  }, [active, accept]);

  useEffect(() => {
    if (active) void refreshCache();
  }, [active, source?.id, refreshCache]);

  useEffect(() => {
    setDraftStatus("");
    if (!source) {
      setCuts([]);
      setSelected(null);
      setShowFiles(false);
      return;
    }
    const restored = (state.segments || []).map((segment, index) => ({
      id: index + 1,
      title: segment.title || `Отрезок ${index + 1}`,
      start: time(segment.start),
      end: time(segment.end),
    }));
    restoredCuts.current = restored;
    setCuts(restored);
    setSelected(null);
    setDraft({start: time(0), end: time(source.duration)});
    nextId.current = restored.length + 1;
    setCopy(false);
    setCensor(false);
    if (job?.kind !== "export" || job.status !== "done") {
      setShowFiles(false);
      setResult(null);
    }
    setInput("");
  }, [source?.id]);

  useEffect(() => {
    const cacheId = source?.cache_id;
    if (!cacheId || duration <= 0 || cuts === restoredCuts.current) {
      setDraftStatus("");
      return;
    }
    const segments = cuts.map(c => ({ ...range(c, duration), title: c.title }));
    if (segments.some(s => !s.valid)) {
      setDraftStatus("Исправьте границы для сохранения");
      return;
    }
    let timer: number;
    const save = () => {
      window.clearTimeout(timer);
      pendingDraft.current = null;
      saves.current = saves.current.then(async () => {
        await api.horizontalSaveDraft(cacheId, segments.map(({start, end, title}) => ({start, end, title})));
        setCacheItems(items => items.map(item => item.cache_id === cacheId
          ? {...item, segments_count: segments.length} : item));
        setDraftStatus("Отрезки сохранены");
      }).catch(() => setDraftStatus("Не удалось сохранить отрезки"));
      return saves.current;
    };
    setDraftStatus("Сохранение…");
    pendingDraft.current = save;
    timer = window.setTimeout(save, 450);
    return () => {
      window.clearTimeout(timer);
      pendingDraft.current = null;
    };
  }, [cuts, duration, source?.cache_id]);

  const flushDraft = () => pendingDraft.current?.() ?? saves.current;

  useEffect(() => {
    if (!active) void flushDraft();
  }, [active]);

  useEffect(() => {
    if (added.current && list.current) list.current.scrollTop = list.current.scrollHeight;
    added.current = false;
  }, [cuts.length]);

  useEffect(() => {
    if (!active || !job || !busy || loading) return;
    let stale = false;
    let pending = false;
    const poll = async () => {
      if (pending || document.hidden) return;
      pending = true;
      try {
        const next = await api.horizontalStatus(job.job_id);
        if (!stale) accept(next);
      } catch (e) {
        if (!stale) setPollError("Не удалось обновить состояние. " + message(e));
      } finally { pending = false; }
    };
    const timer = window.setInterval(poll, 650);
    void poll();
    return () => { stale = true; window.clearInterval(timer); };
  }, [job?.job_id, active, busy, loading, accept]);

  const run = async (action: () => Promise<HorizontalState>) => {
    setLoading(true);
    setError("");
    setPollError("");
    try { accept(await action()); }
    catch (e) { setError(message(e)); }
    finally { setLoading(false); }
  };

  const open = (value: string) => {
    if (!value.trim() || locked) return;
    if (cuts.length && !window.confirm("Открыть другое видео? Текущий список отрезков будет очищен. Готовые файлы сохранятся.")) return;
    video.current?.pause();
    void run(async () => {
      await flushDraft();
      return api.horizontalSource(value.trim());
    });
  };

  const selectCached = async (entry: HorizontalCacheEntry) => {
    if (locked) return;
    if (cuts.length && !window.confirm("Открыть видео из кэша? Текущий список отрезков будет заменён сохранённым.")) return;
    video.current?.pause();
    setLoading(true);
    setError("");
    setCacheBusy(entry.cache_id);
    try {
      await flushDraft();
      const next = await api.horizontalSelectCache(entry.cache_id);
      accept(next);
      setCacheOpen(false);
      setCacheMsg("");
    } catch (e) {
      setError(message(e));
    } finally {
      setCacheBusy("");
      setLoading(false);
    }
  };

  const deleteCached = async (entry: HorizontalCacheEntry) => {
    if (!window.confirm(`Удалить «${entry.title}» из кэша? Файл будет удалён с диска.`)) return;
    setCacheBusy(entry.cache_id);
    try {
      await api.horizontalDeleteCache(entry.cache_id);
      if (source?.cache_id === entry.cache_id) accept(await api.horizontalState());
      void refreshCache();
    } catch (e) {
      setError(message(e));
    } finally {
      setCacheBusy("");
    }
  };

  const pick = async () => {
    try {
      if (!window.pywebview?.api?.pick_video) {
        setError("Вставьте полный путь к видео в поле ссылки и нажмите «Загрузить».");
        return;
      }
      const path = await nativePickVideo();
      if (path) open(path);
    } catch (e) { setError(message(e)); }
  };

  const mark = useCallback((side: "start" | "end") => {
    if (locked || !video.current) return;
    const value = time(video.current.currentTime);
    setSelected(null);
    setDraft(prev => ({ ...prev, [side]: value }));
    setError("");
  }, [locked]);

  const addCut = () => {
    const r = range(draft, duration);
    if (!r.valid || cuts.length >= limit || locked) return;
    const id = nextId.current++;
    added.current = true;
    setCuts(prev => [...prev, { ...draft, id, title: "Отрезок " + id }]);
    setDraft({ start: draft.end, end: time(duration) });
    setShowFiles(false);
    setSelected(id);
    setError("");
  };

  const exportCuts = () => {
    if (!source || !rows.length || invalid !== -1 || locked) return;
    let bannerAtSec: number | undefined;
    let bannerDurationSec: number | undefined;
    let bannerScaleValue: number | undefined;
    if (bannerFile) {
      bannerDurationSec = Number(bannerDur.replace(",", "."));
      bannerScaleValue = Number(bannerScale.replace(",", "."));
      if (!Number.isFinite(bannerDurationSec) || bannerDurationSec <= 0) {
        setError("Длительность баннера должна быть больше нуля.");
        return;
      }
      if (!Number.isFinite(bannerScaleValue) || bannerScaleValue < 0.1 || bannerScaleValue > 1) {
        setError("Масштаб баннера должен быть от 0.1 до 1.");
        return;
      }
      if (bannerTiming === "custom") {
        bannerAtSec = parseTime(bannerAt);
        if (!Number.isFinite(bannerAtSec) || bannerAtSec < 0) {
          setError("Укажите секунду показа баннера, например 12 или 00:12.");
          return;
        }
      }
    }
    setShowFiles(false);
    void run(async () => {
      await flushDraft();
      return api.horizontalExport({
        source_id: source.id,
        segments: rows.map(({ start, end, title }) => ({ start, end, title })),
        merge, stream_copy: bannerFile ? false : copy,
        censor_profanity: censor, censor_mode: censorMode,
        ...(bannerFile ? {
          banner_file: bannerFile,
          banner_mode: bannerMode,
          banner_timing: bannerTiming,
          banner_at_sec: bannerAtSec,
          banner_duration_sec: bannerDurationSec,
          banner_scale: bannerScaleValue,
          banner_position: bannerPos,
          banner_bg_mode: bannerBg,
          banner_audio: bannerAudio,
        } : {}),
      });
    });
  };

  const draftRange = range(draft, duration);
  const problem = error || pollError;
  return (
    <main className="hc">
      <header className="hc-head">
        <h1>Горизонтальная нарезка <span>16:9</span></h1>
        {source && <div className="hc-source" title={source.name}>
          <FileVideo size={15}/><span>{source.name}</span>{source.width}×{source.height}
          {source.cache_id && <span className="hc-cache-badge" role="status">
            {draftStatus || (source.cached ? "Загружено из кэша" : "Сохранено в кэше")}
          </span>}
        </div>}
      </header>

      <form className="hc-sourcebar" onSubmit={e => { e.preventDefault(); open(input); }}>
        <label><Link2 size={16} />
          <input disabled={locked} placeholder="Ссылка YouTube, Twitch, VK Video или Kick" aria-label="Ссылка или путь к видео"
            value={input} onChange={e => setInput(e.target.value)} />
        </label>
        <button className="hc-secondary" disabled={locked || !input.trim()}>
          <Download size={15}/> Загрузить
        </button>
        <span>или</span>
        <button type="button" className="hc-secondary" disabled={locked} onClick={pick}>
          <FolderOpen size={16}/> Выбрать локальный файл
        </button>
      </form>

      {problem && <div role="alert" className="hc-error">
        <span>{problem}</span>
        <button aria-label="Скрыть ошибку" onClick={() => { setError(""); setPollError(""); }}><X size={15}/></button>
      </div>}

      <div className="hc-cache">
        <div className="hc-cache-head">
          <button type="button" className="hc-cache-toggle" onClick={() => setCacheOpen(v => !v)} aria-expanded={cacheOpen}>
            <HardDrive size={15}/> Сохранённые видео (кэш) <span>{cacheItems.length}</span>
          </button>
          <button type="button" aria-label="Обновить кэш" disabled={Boolean(cacheBusy)} onClick={() => void refreshCache()}>
            <RefreshCw size={13} className={cacheBusy ? "animate-spin" : ""}/>
          </button>
        </div>
        {cacheOpen && (
          <div className="hc-cache-list">
            {!cacheItems.length ? (
              <span className="hc-cache-empty">Скачанные по ссылке видео сохранятся здесь для мгновенного открытия.</span>
            ) : cacheItems.map(entry => (
              <div key={entry.cache_id} className="hc-cache-item">
                <button type="button" className="hc-cache-pick" disabled={locked || Boolean(cacheBusy) || entry.video_exists === false}
                  onClick={() => void selectCached(entry)} title={entry.cache_key}>
                  <strong>{entry.video_exists === false ? "Файл недоступен" :
                    entry.title && entry.title !== "video" ? entry.title : entry.cache_key}</strong>
                  <small>
                    {lengthText(entry.duration)} · {(Math.max(0, entry.size_bytes) / 1048576).toFixed(1)} МБ
                    {entry.segments_count ? ` · отрезков: ${entry.segments_count}` : ""}
                  </small>
                </button>
                <button type="button" className="hc-cache-delete" disabled={locked || Boolean(cacheBusy)}
                  onClick={() => void deleteCached(entry)} aria-label={`Удалить ${entry.title} из кэша`} title="Удалить из кэша">
                  {cacheBusy === entry.cache_id ? <Loader2 size={14} className="animate-spin"/> : <Trash2 size={14}/>}
                </button>
              </div>
            ))}
            {cacheMsg && <span className="hc-cache-msg">{cacheMsg}</span>}
          </div>
        )}
      </div>

      <div className="hc-workspace">
        <section className="hc-left" aria-label="Плеер и разметка">
          <Player key={source?.id || "empty"} {...{active, source, video, bounds, rows, mark}} onError={setError}>
            {active && bannerOpen && bannerFile && previewBanner &&
              <BannerPreview file={bannerFile} mode={bannerBg} scale={bannerScale} position={bannerPos}/>}
          </Player>
          <div className="hc-draft">
            {(["start", "end"] as const).map(side => (
              <div key={side} className="hc-field">
                <button disabled={!source || locked} onClick={() => mark(side)}>
                  {side === "start" ? "Начало" : "Конец"} <kbd>{side === "start" ? "I" : "O"}</kbd>
                </button>
                <input className="hc-time" value={draft[side]} disabled={!source || locked}
                  aria-label={side === "start" ? "Начало нового отрезка" : "Конец нового отрезка"}
                  title="ЧЧ:ММ:СС.мс, ММ:СС или секунды"
                  onFocus={() => setSelected(null)}
                  onChange={e => setDraft({ ...draft, [side]: e.target.value })}
                  onBlur={() => {
                    const value = parseTime(draft[side]);
                    if (Number.isFinite(value)) setDraft(prev => ({ ...prev, [side]: time(value) }));
                  }} />
              </div>
            ))}
            <button className="hc-add" disabled={locked || !draftRange.valid || cuts.length >= limit} onClick={addCut}>
              <Plus size={16}/> Добавить отрезок
            </button>
          </div>
          <div className="hc-hint">
            {cuts.length >= limit ? "В одном экспорте до 200 отрезков." :
             source && !draftRange.valid && !current ? "Укажите начало и конец в пределах записи. Конец должен быть позже начала." :
             current ? "На шкале — отрезок " + (cuts.indexOf(current) + 1) + ". Нажмите I для нового начала." :
             "Пробел — пауза · ← / → — 5 с · I и O — границы отрезка"}
          </div>
        </section>

        <section className="hc-right" aria-label="Отрезки и экспорт">
          <div className="hc-list-head">
            <button className={!showFiles ? "is-current" : ""} onClick={() => setShowFiles(false)}>
              Отрезки <span>{cuts.length}</span>
            </button>
            {result && <button className={showFiles ? "is-current" : ""} onClick={() => setShowFiles(true)}>
              Готовые <span>{result.files.length}</span>
            </button>}
            <span className="hc-total" title="Общая длительность">{lengthText(total)}</span>
          </div>
          {showFiles && result ? (
            <div className="hc-list">
              <div className="hc-success"><CheckCircle2 size={17}/> Экспорт завершён</div>
              {result.censor_profanity && <div className="hc-count">
                {!source?.has_audio ? "Нет аудио, обработка речи пропущена" :
                  (result.censor_mode === "mute" ? "Заглушено фрагментов" : "Запикано фрагментов") +
                  " · " + result.censored_count}
              </div>}
              {result.files.map(name => <div key={name} className="hc-file"><FileVideo size={15}/>{name}</div>)}
              <button className="hc-secondary" title={result.folder ?? ""} onClick={() =>
                void api.horizontalFolder(result.job_id).catch(e => setError(message(e)))}>
                <FolderOpen size={16}/> Открыть папку
              </button>
              <p className="hc-path">{result.folder}</p>
            </div>
          ) : cuts.length ? (
            <ol ref={list} className="hc-list">
              {cuts.map((item, index) => (
                <SegmentRow key={item.id} {...{ item, index, duration, locked }} count={cuts.length}
                  selected={selected === item.id}
                  edit={patch => {
                    setCuts(prev => prev.map(c => c.id === item.id ? {...c, ...patch} : c));
                    setSelected(item.id);
                  }}
                  jump={() => {
                    setSelected(item.id);
                    const start = parseTime(item.start);
                    if (video.current && start >= 0 && start <= duration) video.current.currentTime = start;
                  }}
                  move={offset => setCuts(prev => {
                    const reordered = [...prev];
                    reordered.splice(index, 1);
                    reordered.splice(index + offset, 0, item);
                    return reordered;
                  })}
                  remove={() => {
                    setCuts(prev => prev.filter(c => c.id !== item.id));
                    if (current === item) setSelected(null);
                  }} />
              ))}
            </ol>
          ) : (
            <div className="hc-list hc-empty">
              <Scissors size={23} strokeWidth={1.5} />
              <strong>Отрезков пока нет</strong>
              <span>Отметьте начало и конец в плеере, затем добавьте отрезок в список.</span>
            </div>
          )}

          <footer className="hc-export">
            <label>Экспорт
              <select aria-label="Формат экспорта" value={merge ? "merge" : "split"} onChange={e => setMerge(e.target.value === "merge")} disabled={locked}>
                <option value="split">Отдельными клипами</option>
                <option value="merge">Склеить в 1 видео для YouTube</option>
              </select>
            </label>
            <label>Режим
              <select aria-label="Режим кодирования" value={copy && canCopy && !bannerFile ? "copy" : "exact"} onChange={e => setCopy(e.target.value === "copy")} disabled={locked}>
                <option value="exact">Точно по кадрам (16:9)</option>
                <option value="copy" disabled={!canCopy || Boolean(bannerFile)}>{censor ? "Быстро · копировать видео" : "Быстро без перекодирования"}</option>
              </select>
            </label>
            <div className="hc-censor">
              <label>
                <input type="checkbox" checked={analyzing ? job.censor_profanity : censor}
                  disabled={locked || !source?.has_audio} onChange={e => {
                    setCensor(e.target.checked);
                    if (!e.target.checked && !source?.copy_ok) setCopy(false);
                  }} />
                Запикивать мат (для YouTube)
              </label>
              {(analyzing ? job.censor_profanity : censor) && <select aria-label="Звук цензуры"
                value={analyzing ? job.censor_mode : censorMode} disabled={locked}
                onChange={e => setCensorMode(e.target.value as CensorMode)}>
                <option value="beep">Сигнал</option>
                <option value="mute">Тишина</option>
              </select>}
              <small>{source && !source.has_audio ? "В записи нет аудиодорожки." :
                "Распознаём речь только в выбранных отрезках."}</small>
            </div>
            <details className="hc-banner" open={bannerOpen} onToggle={e => {
              const isOpen = e.currentTarget.open;
              setBannerOpen(isOpen);
              if (isOpen && !banners.length) void refreshBanners();
            }}>
              <summary>Баннер / реклама {bannerFile && <span>выбран</span>}</summary>
              <div className="hc-banner-body">
                <label>Файл
                  <select aria-label="Файл баннера" value={bannerFile} disabled={locked || bannerBusy}
                    onChange={e => { setBannerFile(e.target.value); setBannerMsg(""); }}>
                    <option value="">Без баннера</option>
                    {banners.map(b => (
                      <option key={b.name} value={b.name}>
                        {b.name}{b.is_video && b.duration ? ` · ${Number(b.duration.toFixed(1))} с` : ""}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="hc-banner-upload" title="Загрузить изображение или видео баннера в папку баннеров">
                  {bannerBusy ? <Loader2 size={14} className="animate-spin"/> : <Upload size={14}/>}
                  Загрузить
                  <input type="file" aria-label="Загрузить файл баннера" accept="image/*,video/*" disabled={locked || bannerBusy}
                    onChange={e => {
                      const file = e.target.files?.[0];
                      e.target.value = "";
                      if (file) void uploadBannerFile(file);
                    }} />
                </label>
                <label>Режим
                  <select aria-label="Режим баннера" value={bannerMode} disabled={locked || !bannerFile}
                    onChange={e => setBannerMode(e.target.value as "overlay" | "midroll_pause")}>
                    <option value="overlay">Поверх видео</option>
                    <option value="midroll_pause">Пауза и вставка</option>
                  </select>
                </label>
                <label>Когда
                  <select aria-label="Когда показывать баннер" value={bannerTiming} disabled={locked || !bannerFile}
                    onChange={e => setBannerTiming(e.target.value as "middle" | "start" | "end" | "custom")}>
                    <option value="middle">В середине</option>
                    <option value="start">В начале</option>
                    <option value="end">В конце</option>
                    <option value="custom">На секунде</option>
                  </select>
                </label>
                <label>Секунда
                  <input className="hc-banner-num" value={bannerAt} disabled={locked || !bannerFile || bannerTiming !== "custom"}
                    aria-label="Секунда показа баннера" placeholder="12"
                    onChange={e => setBannerAt(e.target.value)} />
                </label>
                <label>Показ, с
                  <input className="hc-banner-num" value={bannerDur} disabled={locked || !bannerFile}
                    aria-label="Длительность показа баннера в секундах" inputMode="decimal"
                    onChange={e => setBannerDur(e.target.value)} />
                </label>
                <label>Масштаб
                  <input className="hc-banner-num" value={bannerScale} disabled={locked || !bannerFile}
                    aria-label="Масштаб баннера от 0.1 до 1" inputMode="decimal"
                    onChange={e => setBannerScale(e.target.value)} />
                </label>
                <label>Место
                  <select aria-label="Место баннера" value={bannerPos} disabled={locked || !bannerFile}
                    onChange={e => setBannerPos(e.target.value as "bottom" | "top" | "center" | "bottom_right" | "bottom_left")}>
                    <option value="bottom">Снизу</option>
                    <option value="top">Сверху</option>
                    <option value="center">По центру</option>
                    <option value="bottom_right">Снизу справа</option>
                    <option value="bottom_left">Снизу слева</option>
                  </select>
                </label>
              </div>
              <div className="hc-banner-checks">
                <label>
                  <input type="checkbox" checked={previewBanner} disabled={!bannerFile}
                    onChange={e => setPreviewBanner(e.target.checked)} />
                  Показать на кадре
                </label>
                <label>Фон
                  <select aria-label="Фон баннера" value={bannerBg} disabled={locked || !bannerFile}
                    onChange={e => setBannerBg(e.target.value as typeof bannerBg)}>
                    <option value="none">Сохранить</option>
                    <option value="green">Зелёный / салатовый</option>
                    <option value="black">Чёрный</option>
                    <option value="black_screen">Чёрный (свечение)</option>
                  </select>
                </label>
                <label>
                  <input type="checkbox" checked={bannerAudio} disabled={locked || !bannerFile}
                    onChange={e => setBannerAudio(e.target.checked)} />
                  Звук баннера
                </label>
              </div>
              <small>
                {bannerFile
                  ? "При склейке баннер появится один раз, при нарезке — в каждом клипе. На паузе под баннером останется стоп-кадр."
                  : "Баннер можно наложить поверх видео или вставить паузой в середине, начале, конце или на заданной секунде."}
              </small>
              {bannerMsg && <span className="hc-banner-msg">{bannerMsg}</span>}
            </details>
            <p className={invalid >= 0 ? "hc-warning" : ""}>
              {invalid >= 0 ? "Проверьте время в отрезке " + (invalid + 1) + "." :
                bannerFile ? "Точный рендер 1920×1080 с баннером · копирование потока отключено." :
                copy ? (censor ? "Видео без перекодирования, звук AAC." : "Исходное качество.") +
                  " Границы зависят от ключевых кадров." :
                source && !canCopy ? "1920×1080 с полями. Для копирования нужен H.264 16:9" +
                  (censor ? "." : " со звуком AAC или без звука.") :
                "Перекодирование в MP4 · 1920×1080 · H.264 / AAC"}
            </p>
            {busy && job ? (
              <div className="hc-progress" role="status">
                <div>
                  <span>{job.stage} · {Math.floor(job.progress)}%</span>
                  <progress max={100} value={job.progress} aria-label="Прогресс" />
                </div>
                <button disabled={loading || job.status === "cancelling"}
                  onClick={() => void run(() => api.horizontalCancel(job.job_id))}>Отменить</button>
              </div>
            ) : (
              <button className="hc-primary" disabled={locked || bannerBusy || !source || invalid !== -1 || cuts.length === 0}
                onClick={exportCuts}>
                {loading ? <Loader2 className="animate-spin" size={16}/> : <Scissors size={16}/>}
                Нарезать 16:9
              </button>
            )}
            {job?.status === "cancelled" && <span role="status">Операция отменена</span>}
          </footer>
        </section>
      </div>
    </main>
  );
}
