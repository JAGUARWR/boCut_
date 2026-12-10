import { useEffect, useMemo, useRef, useState, type FormEvent, type MouseEvent as ReactMouseEvent } from "react";
import { convertFileSrc, invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { open } from "@tauri-apps/plugin-dialog";
import { getCurrentWindow } from "@tauri-apps/api/window";
import {
  ArrowDownToLine,
  ArrowLeft,
  ArrowRight,
  Check,
  Clapperboard,
  Film,
  FolderOpen,
  Gauge,
  Grid2X2,
  HardDrive,
  Headphones,
  Maximize2,
  Minus,
  Moon,
  Pause,
  Palette,
  Play,
  Plus,
  Scissors,
  Search,
  Settings2,
  Sun,
  Trash2,
  X,
} from "lucide-react";

type Clip = {
  id: string;
  path: string;
  start: number;
  end: number;
  createdAt: string;
};

type AudioTrack = {
  audioIndex: number;
  streamIndex: number;
  language: string;
  title: string;
  codec: string;
  channels: number;
  isRussian: boolean;
  label: string;
};

type Project = {
  id: string;
  title: string;
  source: string;
  duration: number;
  audioTracks: AudioTrack[];
  defaultAudioTrack: number | null;
  createdAt: string;
  clips: Clip[];
};

type Segment = {
  start: number;
  end: number;
};

type MediaToolState = {
  available: boolean;
  ffmpegPath: string | null;
  ffprobePath: string | null;
};

type MediaToolProgress = {
  downloaded: number;
  total: number;
};

type CropMode = "center" | "blur" | "fit";

type NavPage = "Обзор" | "Проекты" | "Клипы" | "Настройки";

const windowApi = getCurrentWindow();
const formatTime = (seconds: number) => {
  const safe = Math.max(0, Math.floor(seconds));
  const hours = Math.floor(safe / 3600);
  const mins = Math.floor((safe % 3600) / 60);
  const secs = safe % 60;
  if (hours > 0) {
    return `${String(hours).padStart(2, "0")}:${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
};
const parseTime = (value: string) => {
  const trimmed = value.trim();
  if (!trimmed) return Number.NaN;
  const rawParts = trimmed.split(":");
  if (rawParts.some((part) => part.trim() === "")) return Number.NaN;
  const parts = rawParts.map(Number);
  if (parts.some((num) => !Number.isFinite(num) || num < 0)) return Number.NaN;
  if (parts.length === 1) return parts[0];
  if (parts.length === 2) return parts[1] < 60 ? parts[0] * 60 + parts[1] : Number.NaN;
  if (parts.length === 3) {
    return parts[1] < 60 && parts[2] < 60 ? parts[0] * 3600 + parts[1] * 60 + parts[2] : Number.NaN;
  }
  return Number.NaN;
};
const formatDate = (value: string) => new Intl.DateTimeFormat("ru-RU", { day: "numeric", month: "short" }).format(new Date(value));
const formatMebibytes = (value: number) => `${(value / 1048576).toFixed(1)} МиБ`;
const artClasses = ["art-sage", "art-amber", "art-blue", "art-plum"];
const getInitialScale = () => {
  const saved = Number(localStorage.getItem("kadr-ui-scale"));
  return Number.isFinite(saved) && saved >= 80 && saved <= 120 ? Math.round(saved / 5) * 5 : 100;
};

export default function App() {
  const [projects, setProjects] = useState<Project[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [page, setPage] = useState<NavPage>("Обзор");
  const [query, setQuery] = useState("");
  const [theme, setTheme] = useState(localStorage.getItem("kadr-theme") ?? "light");
  const [uiScale, setUiScale] = useState(getInitialScale);
  const [cropMode, setCropMode] = useState<CropMode>(() => {
    const saved = localStorage.getItem("kadr-crop-mode");
    return saved === "blur" || saved === "fit" ? saved : "center";
  });
  const [loading, setLoading] = useState(true);
  const [dataPath, setDataPath] = useState("");
  const [mediaTools, setMediaTools] = useState<MediaToolState>({ available: false, ffmpegPath: null, ffprobePath: null });
  const [installingMedia, setInstallingMedia] = useState(false);
  const [mediaDownload, setMediaDownload] = useState<MediaToolProgress | null>(null);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const [startTime, setStartTime] = useState("00:00");
  const [endTime, setEndTime] = useState("");
  const [clipReady, setClipReady] = useState<Clip | null>(null);
  const [selectedAudioTrack, setSelectedAudioTrack] = useState<number | null>(null);
  const [cutMode, setCutMode] = useState("pauses");
  const [targetLength, setTargetLength] = useState("45");
  const [manualTimecodes, setManualTimecodes] = useState("");
  const [plannedSegments, setPlannedSegments] = useState<Segment[]>([]);
  const [batchProgress, setBatchProgress] = useState("");
  const [isPlaying, setIsPlaying] = useState(false);
  const [currentTime, setCurrentTime] = useState(0);
  const videoRef = useRef<HTMLVideoElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);

  const activeProject = projects.find((project) => project.id === activeId) ?? null;
  const allClips = useMemo(() => projects.flatMap((project) => project.clips.map((clip) => ({ ...clip, projectId: project.id, projectTitle: project.title }))), [projects]);
  const filteredProjects = projects.filter((project) => project.title.toLowerCase().includes(query.toLowerCase()));
  const filteredClips = allClips.filter((clip) => clip.projectTitle.toLowerCase().includes(query.toLowerCase()));
  const duration = activeProject?.duration ?? 0;
  const clipStart = parseTime(startTime);
  const clipEnd = parseTime(endTime);
  const clipStartPosition = Number.isFinite(clipStart) && duration > 0 ? Math.max(0, Math.min(100, clipStart / duration * 100)) : 0;
  const clipEndPosition = Number.isFinite(clipEnd) && duration > 0 ? Math.max(clipStartPosition, Math.min(100, clipEnd / duration * 100)) : 0;

  const refreshProjects = async () => {
    setLoading(true);
    try {
      setProjects(await invoke<Project[]>("list_projects"));
      setError("");
    } catch (reason) {
      setError(String(reason));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void refreshProjects();
    void invoke<string>("get_data_directory").then(setDataPath).catch((reason) => setError(String(reason)));
    void invoke<MediaToolState>("get_media_tool_state").then(setMediaTools).catch((reason) => setError(String(reason)));
  }, []);

  useEffect(() => {
    localStorage.setItem("kadr-theme", theme);
  }, [theme]);

  useEffect(() => {
    const root = document.documentElement;
    const scale = uiScale / 100;
    root.style.setProperty("--app-scale", String(scale));
    root.style.setProperty("--app-scale-width", `${10000 / uiScale}vw`);
    root.style.setProperty("--app-scale-height", `${10000 / uiScale}vh`);
    root.style.setProperty("--app-scale-min-height", `${68000 / uiScale}px`);
    localStorage.setItem("kadr-ui-scale", String(uiScale));
  }, [uiScale]);

  useEffect(() => {
    const handleShortcut = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        searchRef.current?.focus();
      }
      if (event.key === "Escape" && document.activeElement === searchRef.current) {
        setQuery("");
        searchRef.current?.blur();
      }
    };
    window.addEventListener("keydown", handleShortcut);
    return () => window.removeEventListener("keydown", handleShortcut);
  }, []);

  useEffect(() => {
    localStorage.setItem("kadr-crop-mode", cropMode);
  }, [cropMode]);

  useEffect(() => {
    if (activeProject) {
      setEndTime(formatTime(activeProject.duration));
      setStartTime("00:00");
      setClipReady(null);
      setSelectedAudioTrack(activeProject.defaultAudioTrack ?? activeProject.audioTracks[0]?.audioIndex ?? null);
      setPlannedSegments([]);
      setBatchProgress("");
      setIsPlaying(false);
      setCurrentTime(0);
    }
  }, [activeId]);

  const togglePlayback = async () => {
    const video = videoRef.current;
    if (!video) return;
    if (video.paused) {
      try {
        await video.play();
      } catch (reason) {
        setError(`Не удалось воспроизвести видео: ${String(reason)}`);
      }
    } else {
      video.pause();
    }
  };

  const seekVideo = (event: ReactMouseEvent<HTMLDivElement>) => {
    if (!activeProject || !videoRef.current) return;
    const bounds = event.currentTarget.getBoundingClientRect();
    const fraction = Math.max(0, Math.min(1, (event.clientX - bounds.left) / bounds.width));
    const nextTime = fraction * activeProject.duration;
    videoRef.current.currentTime = nextTime;
    setCurrentTime(nextTime);
  };

  const chooseVideo = async () => {
    setWorking(true);
    setError("");
    try {
      const selected = await open({ multiple: false, filters: [{ name: "Видеофайлы", extensions: ["mp4", "mov", "mkv", "webm", "avi", "m4v"] }] });
      if (typeof selected !== "string") return;
      const created = await invoke<Project>("create_project", { title: "", source: selected });
      setProjects((current) => [created, ...current]);
      setActiveId(created.id);
      setPage("Проекты");
    } catch (reason) {
      setError(String(reason));
    } finally {
      setWorking(false);
    }
  };

  const installMediaTools = async () => {
    setInstallingMedia(true);
    setMediaDownload(null);
    setError("");
    let unlisten: (() => void) | undefined;
    try {
      unlisten = await listen<MediaToolProgress>("ffmpeg-download-progress", ({ payload }) => setMediaDownload(payload));
      setMediaTools(await invoke<MediaToolState>("install_ffmpeg"));
    } catch (reason) {
      setError(String(reason));
    } finally {
      unlisten?.();
      setInstallingMedia(false);
      setMediaDownload(null);
    }
  };

  const chooseMediaDirectory = async () => {
    setError("");
    try {
      const selected = await open({ directory: true, multiple: false });
      if (typeof selected !== "string") return;
      setMediaTools(await invoke<MediaToolState>("set_media_tools_directory", { directory: selected }));
    } catch (reason) {
      setError(String(reason));
    }
  };

  const deleteProject = async (project: Project) => {
    if (!window.confirm(`Удалить проект «${project.title}» из библиотеки?`)) return;
    try {
      await invoke("delete_project", { projectId: project.id });
      setProjects((current) => current.filter((item) => item.id !== project.id));
      if (activeId === project.id) setActiveId(null);
      setError("");
    } catch (reason) {
      setError(String(reason));
    }
  };

  const deleteClip = async (projectId: string, clip: Clip) => {
    if (!window.confirm("Удалить клип и его MP4-файл с диска?")) return;
    try {
      await invoke("delete_clip", { projectId, clipId: clip.id });
      if (clipReady?.id === clip.id) setClipReady(null);
      await refreshProjects();
      setError("");
    } catch (reason) {
      setError(String(reason));
    }
  };

  const renderClip = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!activeProject) return;
    setWorking(true);
    setError("");
    setClipReady(null);
    try {
      const clip = await invoke<Clip>("render_clip", { projectId: activeProject.id, start: parseTime(startTime), end: parseTime(endTime), audioIndex: selectedAudioTrack, cropMode });
      setClipReady(clip);
      await refreshProjects();
    } catch (reason) {
      setError(String(reason));
    } finally {
      setWorking(false);
    }
  };

  const createSegmentPlan = async () => {
    if (!activeProject) return;
    setWorking(true);
    setError("");
    setPlannedSegments([]);
    try {
      const result = await invoke<Segment[]>("plan_segments", {
        projectId: activeProject.id,
        mode: cutMode,
        targetLen: Number(targetLength),
        timecodes: cutMode === "timecodes" ? manualTimecodes : null,
      });
      setPlannedSegments(result);
      setBatchProgress("");
      if (result.length) {
        setStartTime(formatTime(result[0].start));
        setEndTime(formatTime(result[0].end));
      }
    } catch (reason) {
      setError(String(reason));
    } finally {
      setWorking(false);
    }
  };

  const exportSegmentPlan = async () => {
    if (!activeProject || !plannedSegments.length) return;
    const plan = [...plannedSegments];
    setWorking(true);
    setError("");
    setClipReady(null);
    try {
      for (let index = 0; index < plan.length; index += 1) {
        const segment = plan[index];
        setBatchProgress(`Экспорт клипа ${index + 1} из ${plan.length}…`);
        const clip = await invoke<Clip>("render_clip", { projectId: activeProject.id, start: segment.start, end: segment.end, audioIndex: selectedAudioTrack, cropMode });
        setClipReady(clip);
      }
      setBatchProgress(`Готово: ${plan.length} клипов`);
      await refreshProjects();
    } catch (reason) {
      const message = String(reason);
      await refreshProjects();
      setError(message);
    } finally {
      setWorking(false);
    }
  };

  const showClip = async (path: string) => {
    try {
      await invoke("reveal_clip", { path });
    } catch (reason) {
      setError(String(reason));
    }
  };

  const navigate = (nextPage: NavPage) => {
    setPage(nextPage);
    setActiveId(null);
    setError("");
  };

  return (
    <div className={`app-shell ${theme === "dark" ? "theme-dark" : ""}`}>
      <header className="titlebar" data-tauri-drag-region>
        <div className="titlebar-brand" data-tauri-drag-region><span className="brand-mark"><Clapperboard size={14} /></span><span>KADR <em>STUDIO</em></span></div>
        <div className="titlebar-center" data-tauri-drag-region><span className="titlebar-dot" />{activeProject ? "Проект открыт" : "Локальная библиотека"}</div>
        <div className="window-controls">
          <button aria-label="Свернуть" onClick={() => void windowApi.minimize()}><Minus size={13} /></button>
          <button aria-label="Развернуть" onClick={() => void windowApi.toggleMaximize()}><Maximize2 size={12} /></button>
          <button aria-label="Закрыть" className="close-control" onClick={() => void windowApi.close()}><X size={14} /></button>
        </div>
      </header>

      <aside className="sidebar">
        <div className="sidebar-top">
          <div className="section-label">РАБОЧЕЕ ПРОСТРАНСТВО</div>
          <div className="workspace-select"><div className="workspace-icon"><Film size={16} /></div><div><strong>Моя студия</strong><small>Локально на этом ПК</small></div></div>
          <div className="section-label menu-label">МОНТАЖ</div>
          <nav className="main-nav">
            <button className={page === "Обзор" && !activeProject ? "active" : ""} onClick={() => navigate("Обзор")}><Grid2X2 size={17} />Обзор</button>
            <button className={page === "Проекты" || activeProject ? "active" : ""} onClick={() => navigate("Проекты")}><FolderOpen size={17} />Проекты<span className="nav-count">{projects.length}</span></button>
            <button className={page === "Клипы" ? "active" : ""} onClick={() => navigate("Клипы")}><Scissors size={17} />Клипы<span className="nav-count">{allClips.length}</span></button>
          </nav>
          <div className="sidebar-divider" />
          <div className="section-label">БИБЛИОТЕКА</div>
          <button className="library-link" onClick={() => void chooseVideo()}><Plus size={16} />Добавить видео</button>
          <div className="sidebar-projects">
            {projects.slice(0, 5).map((project, index) => <button key={project.id} className={`mini-project ${activeId === project.id ? "chosen" : ""}`} onClick={() => setActiveId(project.id)}><span className={`mini-art ${artClasses[index % artClasses.length]}`}><Film size={13} /></span><span className="truncate">{project.title}</span><span className="mini-project-count">{project.clips.length}</span></button>)}
          </div>
        </div>
        <div className="sidebar-bottom">
          <button className={`side-foot ${page === "Настройки" ? "active" : ""}`} onClick={() => navigate("Настройки")}><Settings2 size={16} />Настройки</button>
        </div>
      </aside>

      <main className="main-area">
        <div className="topbar">
          <div className="breadcrumbs"><span>Моя студия</span><span className="crumb-slash">/</span><strong>{activeProject?.title ?? page}</strong></div>
          <div className="topbar-actions"><label className="search-box"><Search size={15} /><input ref={searchRef} value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Поиск проектов" aria-label="Поиск проектов" /><kbd>Ctrl K</kbd></label><button className="icon-button theme-toggle" onClick={() => setTheme(theme === "light" ? "dark" : "light")} aria-label="Переключить тему">{theme === "light" ? <Moon size={16} /> : <Sun size={16} />}</button></div>
        </div>

        <div className="page-scroll">
          {activeProject ? (
            <section className="project-workspace">
              <button className="back-link" onClick={() => setActiveId(null)}><ArrowLeft size={15} />Все проекты</button>
              <div className="project-heading"><div><div className="eyebrow"><span className="live-dot" />ПРОЕКТ</div><h1>{activeProject.title}</h1><p>{activeProject.source}</p></div><button className="button-secondary" onClick={() => void showClip(activeProject.source)}><FolderOpen size={16} />Открыть файл</button></div>
              <div className="editor-layout">
                <section className="preview-panel">
                  <div className="panel-topline"><span>ПРЕДПРОСМОТР</span></div>
                  <div className="video-stage"><video ref={videoRef} className="video-source" src={convertFileSrc(activeProject.source)} preload="metadata" playsInline onPlay={() => setIsPlaying(true)} onPause={() => setIsPlaying(false)} onTimeUpdate={(event) => setCurrentTime(event.currentTarget.currentTime)} onError={() => setError("Не удалось открыть источник. Проверьте, что видеофайл доступен и поддерживается WebView2.")} /><button className="play-button" onClick={() => void togglePlayback()} aria-label={isPlaying ? "Приостановить" : "Воспроизвести"}>{isPlaying ? <Pause size={17} fill="currentColor" /> : <Play size={18} fill="currentColor" />}</button><div className="stage-meta"><span>ПРЕДПРОСМОТР 9:16</span><b>{formatTime(currentTime)} / {formatTime(activeProject.duration)}</b></div></div>
                  <div className="timeline-strip"><div className="timeline-ruler"><span>00:00</span><span>{formatTime(activeProject.duration / 2)}</span><span>{formatTime(activeProject.duration)}</span></div><div className="timeline-track" onClick={seekVideo}><div className="timeline-range" style={{ left: `${clipStartPosition}%`, width: `${clipEndPosition - clipStartPosition}%` }} /><div className="timeline-playhead" style={{ left: `${Math.min(100, activeProject.duration ? currentTime / activeProject.duration * 100 : 0)}%` }} /></div></div>
                </section>
                <aside className="inspector-panel">
                  <div className="panel-topline"><span>БЫСТРЫЙ МОНТАЖ</span><Settings2 size={16} /></div>
                  <div className="inspector-intro"><span className="inspector-icon"><Scissors size={17} /></span><div><strong>Новый клип</strong><small>Вертикальный формат · 9:16</small></div></div>
                  <form onSubmit={renderClip} className="clip-form">
                    <label>НАЧАЛО ОТРЕЗКА<input value={startTime} onChange={(event) => setStartTime(event.target.value)} inputMode="numeric" placeholder="00:00" pattern="([0-9]+(\.[0-9]+)?|[0-9]{1,5}:[0-5][0-9](\.[0-9]+)?|[0-9]{1,3}:[0-5][0-9]:[0-5][0-9](\.[0-9]+)?)" required /></label>
                    <label>КОНЕЦ ОТРЕЗКА<input value={endTime} onChange={(event) => setEndTime(event.target.value)} inputMode="numeric" placeholder={formatTime(activeProject.duration)} pattern="([0-9]+(\.[0-9]+)?|[0-9]{1,5}:[0-5][0-9](\.[0-9]+)?|[0-9]{1,3}:[0-5][0-9]:[0-5][0-9](\.[0-9]+)?)" required /></label>
                    {activeProject.audioTracks.length > 1 ? <label className="audio-track-select auto-cut-label">АУДИОДОРОЖКА<select value={selectedAudioTrack ?? ""} onChange={(event) => setSelectedAudioTrack(event.target.value === "" ? null : Number(event.target.value))}>{activeProject.audioTracks.map((track) => <option key={track.audioIndex} value={track.audioIndex}>{track.label}{track.isRussian ? " · Русская" : ""}</option>)}</select></label> : <div className="audio-track-note"><Headphones size={13} /><span>{activeProject.audioTracks.length ? `Аудио: ${activeProject.audioTracks[0].label}` : "В источнике нет аудиодорожки"}</span></div>}
                    <div className="output-format"><span>ФОРМАТ ВЫВОДА</span><div><span className="format-icon">9:16</span><strong>Вертикальное видео</strong><small>1080 × 1920 · MP4</small></div></div>
                    <label className="auto-cut-label crop-mode-select">КАДРИРОВАНИЕ<select value={cropMode} onChange={(event) => setCropMode(event.target.value as CropMode)}><option value="center">Заполнить кадр с обрезкой</option><option value="blur">Размытый фон</option><option value="fit">Вписать целиком</option></select></label>
                    <div className="render-note"><Scissors size={14} /><span>{cropMode === "center" ? "Центральная обрезка с сохранением пропорций" : cropMode === "blur" ? "Исходник целиком на мягком размытом фоне" : "Исходник целиком на тёмном фоне"}</span></div>
                    <button className="button-primary render-button" disabled={working}><Scissors size={16} />{working ? "Рендерим клип…" : "Создать клип"}<ArrowRight size={15} /></button>
                  </form>
                  <section className="auto-cut-panel">
                    <div className="auto-cut-heading"><span className="auto-cut-icon"><Scissors size={14} /></span><div><strong>Нарезка по правилам</strong><small>Разделить исходник на клипы</small></div></div>
                    <label className="auto-cut-label">СПОСОБ РАЗМЕТКИ<select value={cutMode} onChange={(event) => { setCutMode(event.target.value); setPlannedSegments([]); }}><option value="pauses">По паузам в речи</option><option value="equal">Равными интервалами</option><option value="timecodes">Свои таймкоды</option></select></label>
                    {cutMode === "timecodes" ? <label className="auto-cut-label">ТАЙМКОДЫ<textarea value={manualTimecodes} onChange={(event) => setManualTimecodes(event.target.value)} placeholder={"00:01-00:32\n00:48-01:20"} rows={3} /></label> : <label className="auto-cut-label">ЦЕЛЕВАЯ ДЛИНА, СЕКУНД<input type="number" min="5" max="3600" step="1" value={targetLength} onChange={(event) => setTargetLength(event.target.value)} /></label>}
                    <button className="button-secondary auto-cut-button" onClick={() => void createSegmentPlan()} disabled={working}><Scissors size={14} />{working ? batchProgress || "Анализируем…" : "Разметить отрезки"}</button>
                    {plannedSegments.length > 0 && <div className="segment-plan"><div className="segment-plan-title"><span>НАЙДЕНО ОТРЕЗКОВ</span><strong>{plannedSegments.length}</strong></div><div className="segment-plan-list">{plannedSegments.slice(0, 5).map((segment, index) => <button key={`${segment.start}-${index}`} onClick={() => { setStartTime(formatTime(segment.start)); setEndTime(formatTime(segment.end)); if (videoRef.current) videoRef.current.currentTime = segment.start; }}><span>{String(index + 1).padStart(2, "0")}</span><strong>{formatTime(segment.start)} — {formatTime(segment.end)}</strong><small>{formatTime(segment.end - segment.start)}</small></button>)}{plannedSegments.length > 5 && <div className="segment-more">Ещё {plannedSegments.length - 5} отрезков</div>}</div><button className="button-primary export-plan-button" onClick={() => void exportSegmentPlan()} disabled={working}><ArrowDownToLine size={14} />{batchProgress || `Экспортировать ${plannedSegments.length} клипов`}</button></div>}
                  </section>
                  {clipReady && <div className="clip-success"><span><Check size={15} /></span><div><strong>Клип готов</strong><small>{clipReady.path.split(/[\\/]/).pop()}</small></div><button onClick={() => void showClip(clipReady.path)} aria-label="Показать клип"><FolderOpen size={15} /></button></div>}
                  <div className="inspector-footer"><Gauge size={14} /><span>Рендер выполняется на вашем ПК</span></div>
                </aside>
              </div>
              <div className="clips-section"><div className="section-heading"><div><div className="eyebrow">РЕЗУЛЬТАТЫ</div><h2>Клипы проекта <span>{activeProject.clips.length}</span></h2></div><button className="button-text" onClick={() => void showClip(activeProject.clips[0]?.path ?? activeProject.source)}><FolderOpen size={15} />Папка проекта</button></div>
                {activeProject.clips.length ? <div className="clip-list">{activeProject.clips.map((clip, index) => <article className="clip-row" key={clip.id}><div className={`clip-thumb ${artClasses[index % artClasses.length]}`}><video src={convertFileSrc(clip.path)} muted playsInline preload="metadata" onLoadedMetadata={(event) => { const video = event.currentTarget; video.currentTime = Math.min(1, video.duration * 0.1); }} onError={(event) => { event.currentTarget.style.display = "none"; }} /><Play size={14} fill="currentColor" /></div><div className="clip-info"><strong>Клип {String(activeProject.clips.length - index).padStart(2, "0")}</strong><small>{formatTime(clip.start)} — {formatTime(clip.end)} · {formatTime(clip.end - clip.start)}</small></div><div className="clip-created">{formatDate(clip.createdAt)}</div><button className="button-secondary compact" onClick={() => void showClip(clip.path)}><ArrowDownToLine size={14} />Показать файл</button><button className="subtle-icon" aria-label="Удалить клип" onClick={() => void deleteClip(activeProject.id, clip)}><Trash2 size={15} /></button></article>)}</div> : <div className="empty-clips"><Scissors size={18} /><span>Готовые клипы появятся здесь</span></div>}
              </div>
            </section>
          ) : page === "Настройки" ? (
            <section className="settings-page">
              <div className="eyebrow">РАБОЧЕЕ ПРОСТРАНСТВО</div>
              <h1>Настройки</h1>
              <p className="page-lead">Настройте рабочее пространство под себя.</p>
              <div className="settings-card">
                <div className="settings-symbol"><Palette size={19} /></div>
                <div className="settings-content">
                  <strong>Оформление</strong>
                  <p>Выберите тему для рабочей среды.</p>
                  <div className="theme-choices">
                    <button className={theme === "light" ? "selected" : ""} onClick={() => setTheme("light")}><Sun size={15} />Светлая</button>
                    <button className={theme === "dark" ? "selected" : ""} onClick={() => setTheme("dark")}><Moon size={15} />Тёмная</button>
                  </div>
                </div>
              </div>
              <div className="settings-card scale-card">
                <div className="settings-symbol"><Maximize2 size={19} /></div>
                <div className="settings-content">
                  <strong>Масштаб интерфейса</strong>
                  <p>Измените размер панелей и текста. Настройка сохраняется на этом устройстве.</p>
                  <div className="scale-control">
                    <div className="scale-value-row"><span>Размер элементов</span><output htmlFor="ui-scale">{uiScale}%</output></div>
                    <input id="ui-scale" className="scale-slider" type="range" min="80" max="120" step="5" value={uiScale} onChange={(event) => setUiScale(Number(event.target.value))} aria-label="Масштаб интерфейса" />
                    <div className="scale-marks" aria-hidden="true"><span>80%</span><span>90%</span><span>100%</span><span>110%</span><span>120%</span></div>
                  </div>
                  <button className="button-secondary scale-reset" onClick={() => setUiScale(100)} disabled={uiScale === 100}>Сбросить масштаб</button>
                </div>
              </div>
              <div className="settings-card">
                <div className="settings-symbol"><HardDrive size={19} /></div>
                <div className="settings-content">
                  <strong>Хранилище проектов</strong>
                  <p>Метаданные проектов и созданные клипы хранятся на этом устройстве.</p>
                  <code>{dataPath || "Загружаем путь хранилища…"}</code>
                </div>
              </div>
              <div className="settings-card">
                <div className="settings-symbol"><Headphones size={19} /></div>
                <div className="settings-content">
                  <strong>Инструменты рендера</strong>
                  <p>Импорт, анализ и экспорт используют ffprobe и ffmpeg.</p>
                  <div className="media-tool-status">
                    <span className={mediaTools.available ? "tool-ready" : "tool-missing"} />
                    <span>ffmpeg: {mediaTools.ffmpegPath ?? "не найден"}</span>
                    <span>ffprobe: {mediaTools.ffprobePath ?? "не найден"}</span>
                  </div>
                  <button className="button-secondary install-tools-button" onClick={() => void chooseMediaDirectory()}><FolderOpen size={14} />Выбрать папку с FFmpeg</button>
                  {!mediaTools.available && <>
                    <p className="media-tool-download-note">Загрузка GPL-сборки из FFmpeg-Builds с проверкой SHA-256, около 197 МБ.</p>
                    <button className="button-secondary install-tools-button" onClick={() => void installMediaTools()} disabled={installingMedia}><ArrowDownToLine size={14} />{installingMedia ? "Загружаем FFmpeg…" : "Установить FFmpeg и ffprobe"}</button>
                    {installingMedia && <div className="media-download-progress">
                      <div className="media-download-progress-label"><span>{mediaDownload ? `${formatMebibytes(mediaDownload.downloaded)} из ${formatMebibytes(mediaDownload.total)}` : "Подключаемся к источнику…"}</span><strong>{mediaDownload && mediaDownload.total > 0 ? Math.floor(mediaDownload.downloaded / mediaDownload.total * 100) : 0}%</strong></div>
                      <div className="media-download-track" role="progressbar" aria-label="Загрузка FFmpeg" aria-valuemin={0} aria-valuemax={100} aria-valuenow={mediaDownload && mediaDownload.total > 0 ? Math.floor(mediaDownload.downloaded / mediaDownload.total * 100) : 0}><span style={{ width: `${mediaDownload && mediaDownload.total > 0 ? mediaDownload.downloaded / mediaDownload.total * 100 : 0}%` }} /></div>
                    </div>}
                  </>}
                </div>
                <span className={`settings-badge ${mediaTools.available ? "available-badge" : ""}`}>{mediaTools.available ? "Готово" : "Нужно установить"}</span>
              </div>
            </section>
          ) : page === "Клипы" ? (
            <section className="library-page"><div className="page-heading"><div><div className="eyebrow">МЕДИАТЕКА</div><h1>Клипы</h1><p>Экспортированные вертикальные фрагменты из ваших проектов.</p></div></div>{filteredClips.length ? <div className="clip-list library-list">{filteredClips.map((clip, index) => <article className="clip-row" key={clip.id}><div className={`clip-thumb ${artClasses[index % artClasses.length]}`}><video src={convertFileSrc(clip.path)} muted playsInline preload="metadata" onLoadedMetadata={(event) => { const video = event.currentTarget; video.currentTime = Math.min(1, video.duration * 0.1); }} onError={(event) => { event.currentTarget.style.display = "none"; }} /><Play size={14} fill="currentColor" /></div><div className="clip-info"><strong>{clip.projectTitle}</strong><small>{formatTime(clip.start)} — {formatTime(clip.end)} · {formatTime(clip.end - clip.start)}</small></div><div className="clip-created">{formatDate(clip.createdAt)}</div><button className="button-secondary compact" onClick={() => void showClip(clip.path)}><ArrowDownToLine size={14} />Показать файл</button><button className="subtle-icon" aria-label="Удалить клип" onClick={() => void deleteClip(clip.projectId, clip)}><Trash2 size={15} /></button></article>)}</div> : <div className="empty-state compact-empty"><div className="empty-illustration"><Scissors size={22} /></div><h3>{query ? "Ничего не найдено" : "Пока нет клипов"}</h3><p>{query ? "Измените запрос или выберите другой проект." : "Откройте проект и отметьте отрезок для экспорта."}</p><button className="button-primary" onClick={() => navigate("Проекты")}>Открыть проекты<ArrowRight size={15} /></button></div>}</section>
          ) : (
            <section className="dashboard-page">
              <div className="welcome-row"><div><div className="eyebrow"><span className="eyebrow-line" />KADR STUDIO</div><h1>{page === "Проекты" ? "Проекты" : "Видео и клипы"}</h1><p>{page === "Проекты" ? "Исходники и готовые клипы." : "Добавьте видео, выберите фрагмент и экспортируйте клип."}</p></div><button className="button-primary" onClick={() => void chooseVideo()} disabled={working}><Plus size={16} />{working ? "Добавляем…" : "Новый проект"}</button></div>
              <div className="stats-grid"><div className="stat-card"><div className="stat-top"><span>ПРОЕКТЫ</span><span className="stat-icon sage"><Film size={15} /></span></div><strong>{projects.length}</strong><small>исходных видео</small></div><div className="stat-card"><div className="stat-top"><span>ГОТОВЫЕ КЛИПЫ</span><span className="stat-icon amber"><Scissors size={15} /></span></div><strong>{allClips.length}</strong><small>экспортированных файлов</small></div></div>
              <div className="section-heading project-section-heading"><div><div className="eyebrow">ВАША БИБЛИОТЕКА</div><h2>Недавние проекты <span>{projects.length}</span></h2></div><button className="button-text" onClick={() => navigate("Проекты")}>Все проекты<ArrowRight size={14} /></button></div>
              {loading ? <div className="loading-state"><span className="spinner" />Загружаем проекты…</div> : filteredProjects.length ? <div className="project-grid">{filteredProjects.slice(0, 6).map((project, index) => <article className="project-card" key={project.id}><button className={`project-art ${artClasses[index % artClasses.length]}`} onClick={() => setActiveId(project.id)}><Film className="project-art-fallback" size={28} /><video className="project-thumbnail" src={convertFileSrc(project.source)} muted playsInline preload="metadata" onLoadedMetadata={(event) => { const video = event.currentTarget; video.currentTime = Math.min(1, video.duration * 0.1); }} onError={(event) => { event.currentTarget.style.display = "none"; }} /><span className="art-duration">{formatTime(project.duration)}</span><span className="card-play"><Play size={16} fill="currentColor" /></span></button><div className="project-card-info"><button className="project-title" onClick={() => setActiveId(project.id)}>{project.title}</button><button className="card-menu" aria-label={`Удалить ${project.title}`} onClick={() => void deleteProject(project)}><Trash2 size={15} /></button><div className="project-card-meta"><span>{formatDate(project.createdAt)}</span><span className="meta-divider" /><span>{project.clips.length} клипов</span></div><div className="project-card-footer"><span className="source-status">{project.source.split(/[\\/]/).pop()}</span><button onClick={() => setActiveId(project.id)}>Открыть<ArrowRight size={13} /></button></div></div></article>)}</div> : <div className="empty-state"><div className="empty-illustration"><Film size={25} /></div><h3>{query ? "Ничего не найдено" : "Проектов пока нет"}</h3><p>{query ? "Попробуйте изменить поисковый запрос." : "Добавьте видео, чтобы создать первый проект."}</p>{!query && <button className="button-primary" onClick={() => void chooseVideo()}><Plus size={16} />Добавить видео</button>}</div>}
            </section>
          )}
        </div>
        {error && <div className="error-toast" role="alert"><span>{error}</span><button aria-label="Закрыть сообщение" onClick={() => setError("")}><X size={15} /></button></div>}
        <footer className="statusbar"><span><span className={`status-dot ${mediaTools.available ? "" : "tool-missing"}`} />{mediaTools.available ? "FFMPEG ПОДКЛЮЧЁН" : "FFMPEG НЕ ВЫБРАН"}</span><span className="statusbar-right"><span>v0.1.0</span><span className="status-separator" /><kbd>Ctrl K</kbd></span></footer>
      </main>
    </div>
  );
}

