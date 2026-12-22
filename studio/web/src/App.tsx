import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, nativePickVideo } from "./api";
import { normalizeStudioConfig, retentionPatchFromPreset } from "./utils/configNorm";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { ClipPlayerModal } from "./components/ClipPlayerModal";
import { ClipsGrid } from "./components/ClipsGrid";
import { OnboardingModal } from "./components/OnboardingModal";
import { ProjectsView } from "./components/ProjectsView";
import { PublishModal } from "./components/PublishModal";
import { RepairModal } from "./components/RepairModal";
import { SendToBotModal } from "./components/SendToBotModal";
import { type NavTab, SidebarConfig } from "./components/SidebarConfig";
import { Drawer } from "./components/ui";
import { WebcamPickerModal } from "./components/WebcamPickerModal";
import { useUpdateStatus } from "./hooks/useUpdateStatus";
import { applyUiScale, isEditableTarget, loadUiScale, persistUiScale, stepUiScale } from "./utils/uiScale";
import { WysiwygPreview } from "./components/WysiwygPreview";
import type { AssetsInfo, AudioTrackInfo, BatchRerenderStatus, Clip, HealthInfo, MusicTrack, Preset, Project, QueuedJobSummary, RepairResult, StudioConfig } from "./types";

const ClipEditorModal = React.lazy(() => import("./components/ClipEditorModal").then(m => ({ default: m.ClipEditorModal })));
const SetupWizardModal = React.lazy(() => import("./components/SetupWizardModal").then(m => ({ default: m.SetupWizardModal })));
const BatchReelsModal = React.lazy(() => import("./components/BatchReelsModal").then(m => ({ default: m.BatchReelsModal })));
const StreamersView = React.lazy(() => import("./components/StreamersView").then(m => ({ default: m.StreamersView })));
const SettingsView = React.lazy(() => import("./components/SettingsView").then(m => ({ default: m.SettingsView })));
const HorizontalCutterView = React.lazy(() => import("./components/HorizontalCutterView"));
const DownloaderView = React.lazy(() => import("./components/DownloaderView").then(m => ({ default: m.DownloaderView })));
const loadingPanel = <div role="status" className="fixed inset-0 z-50 grid place-items-center bg-black/70 text-white">Загрузка…</div>;

const FALLBACK_CONFIG: StudioConfig = {
  source_mode: "video",
  mode: "local",
  search_engine: "smart",
  smart_fill_mode: "strict",
  clip_len: 45,
  timecodes: "00:01:10-00:01:55\n00:03:00-00:03:45",
  range_start: "",
  range_end: "",
  ai_count: 5,
  hybrid: true,
  crop_mode: "blur",
  cam_top: true,
  cam_pct: 35,
  webcam_region: [0.69, 0.66, 0.3, 0.33],
  webcam_locked: false,
  separator: false,
  sep_color: "white",
  retention_enabled: false,
  retention_preset: "",
  retention_video: "",
  retention_videos: [],
  retention_height_pct: 50,
  retention_random_start: false,
  randomize_style_per_clip: false,
  audio_stream_index: null,
  movie_autocrop: true,
  movie_split_mode: "parts",
  movie_part_len: 75,
  movie_start_min: 0,
  movie_start_part: 1,
  movie_part_badge: false,
  part_badge_enabled: false,
  part_badge_y: 140,
  part_badge_x_align: "center",
  part_badge_x: null,
  part_badge_prefix: "Часть",
  part_start_number: 1,
  sub_style: "Караоке",
  sub_model: "small",
  sub_lang: null,
  sub_font: "Montserrat ExtraBold",
  sub_size: 96,
  sub_accent: "Жёлтый",
  sub_color: "#FFFFFF",
  sub_accent_color: "",
  sub_outline_color: "#000000",
  sub_outline_enabled: true,
  sub_highlight_enabled: true,
  sub_caps: true,
  sub_margin_v: 400,
  ai_subs_mode: "Выкл",
  glossary: "",
  overlay_image_path: null,
  overlay_x: 0.5,
  overlay_y: 0.65,
  overlay_scale: 0.65,
  overlay_start: null,
  overlay_end: null,
  music_file: null,
  music_volume: 0.25,
  music_fade_out: true,
  banner_file: "",
  banner_mode: "loop",
  banner_y: 320,
  banner_scale: 60,
  banner_key_mode: "off",
  banner_duck: 0.2,
  hook_enabled: false,
  hook_text: "",
  hook_size: 64,
  hook_color: "#FFFFFF",
  hook_y: 220,
};

export default function App() {
  const [tab, setTab] = useState<NavTab>("studio");
  const [horizontalOpened, setHorizontalOpened] = useState(false);
  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [assets, setAssets] = useState<AssetsInfo | null>(null);
  const [presets, setPresets] = useState<Preset[]>([]);
  const [projects, setProjects] = useState<Project[]>([]);
  const [queuedJobs, setQueuedJobs] = useState<QueuedJobSummary[]>([]);

  const [source, setSource] = useState("");
  const [config, setConfig] = useState<StudioConfig>(FALLBACK_CONFIG);
  const [activeProject, setActiveProject] = useState<Project | null>(null);
  const [clips, setClips] = useState<Clip[]>([]);
  const [projectLogs, setProjectLogs] = useState<string[]>([]);
  const [selectedClipId, setSelectedClipId] = useState<string | null>(null);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);

  const [errorMsg, setErrorMsg] = useState("");
  const [webcamLoading, setWebcamLoading] = useState(false);
  const [webcamStatus, setWebcamStatus] = useState("");
  const [webcamFrameUrl, setWebcamFrameUrl] = useState<string | null>(null);
  const [webcamPickerOpen, setWebcamPickerOpen] = useState(false);
  const [publishTarget, setPublishTarget] = useState<Clip | null>(null);
  const [publishNotice, setPublishNotice] = useState("");
  const [batchOpen, setBatchOpen] = useState(false);
  const [sendToBotOpen, setSendToBotOpen] = useState(false);
  const [selectedBatchIds, setSelectedBatchIds] = useState<string[]>([]);
  const [editorClipId, setEditorClipId] = useState<string | null>(null);
  const [playerClipId, setPlayerClipId] = useState<string | null>(null);
  const [wizardOpen, setWizardOpen] = useState(false);
  const [wizardMode, setWizardMode] = useState<"create" | "rerender">("create");
  const [activePresetId, setActivePresetId] = useState<string>("");
  const [previewDrawerOpen, setPreviewDrawerOpen] = useState(false);
  const [testRendering, setTestRendering] = useState(false);
  const [testRenderError, setTestRenderError] = useState("");
  const [audioTracks, setAudioTracks] = useState<AudioTrackInfo[]>([]);
  const [audioTracksLoading, setAudioTracksLoading] = useState(false);
  const [batchRerender, setBatchRerender] = useState<BatchRerenderStatus | null>(null);
  const [sessionReady, setSessionReady] = useState(false);
  const updater = useUpdateStatus();
  const initialBootPickedRef = useRef(false);
  const projectRequestRef = useRef(0);
  const configDirtyRef = useRef(false);

  // Тихая фоновая проверка обновлений после запуска: ошибки сети не мешают UI.
  useEffect(() => {
    void updater.check();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Масштаб интерфейса: грузим с бэкенда и сохраняем туда же (Ctrl +/-/0).
  useEffect(() => {
    void loadUiScale();
    const onKeyDown = (event: KeyboardEvent) => {
      if (!(event.ctrlKey || event.metaKey) || event.altKey) return;
      if (isEditableTarget(event.target)) return;
      if (event.key === "+" || event.key === "=") {
        event.preventDefault();
        stepUiScale(1);
      } else if (event.key === "-" || event.key === "_") {
        event.preventDefault();
        stepUiScale(-1);
      } else if (event.key === "0") {
        event.preventDefault();
        const next = applyUiScale(1);
        persistUiScale(next);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const refreshHealth = useCallback(async (refreshHw = false): Promise<HealthInfo | null> => {
    try {
      const data = await api.health(refreshHw);
      setHealth(data);
      return data;
    } catch {
      /* ignore transient boot polling */
      return null;
    }
  }, []);

  const refreshProjects = async (): Promise<Project[]> => {
    try {
      const res = await api.listProjects();
      setProjects(res.projects);
      if (res.queued_jobs) setQueuedJobs(res.queued_jobs);
      return res.projects;
    } catch {
      /* ignore */
      return [];
    }
  };

  const applyProjectDetail = (
    detail: {
      project: Project;
      clips: Clip[];
      logs?: string[];
      batch_rerender?: BatchRerenderStatus | null;
      queued_jobs?: QueuedJobSummary[];
    },
    opts: { selectFirstReady?: boolean; preserveLists?: boolean } = {}
  ) => {
    setActiveProject(detail.project);
    setClips(detail.clips);
    if (!opts.preserveLists) setProjectLogs(detail.logs || []);
    setBatchRerender(detail.batch_rerender || null);
    if (detail.queued_jobs) setQueuedJobs(detail.queued_jobs);
    configDirtyRef.current = true;
    setConfig(normalizeStudioConfig({ ...FALLBACK_CONFIG, ...detail.project.config }));
    setSource(detail.project.source_url_or_path);
    setSelectedBatchIds([]);
    setPreviewUrl(null);
    setSelectedClipId(
      opts.selectFirstReady ? detail.clips.find((c) => c.status === "ready")?.id || null : null
    );
  };

  useEffect(() => {
    if (activeProject?.id) {
      try {
        localStorage.setItem("bocut_active_project_id", activeProject.id);
      } catch {
        /* ignore storage restrictions */
      }
    }
  }, [activeProject?.id]);

  useEffect(() => {
    let alive = true;
    api.initSession().finally(() => {
      if (!alive) return;
      setSessionReady(true);
      refreshHealth();
      refreshProjects().then(async (list) => {
        if (!alive || initialBootPickedRef.current || list.length === 0) return;
        initialBootPickedRef.current = true;
        const activeStatuses = new Set(["running", "downloading", "transcribing", "scoring", "rendering"]);
        const savedId = (() => {
          try {
            return localStorage.getItem("bocut_active_project_id") || "";
          } catch {
            return "";
          }
        })();
        const target =
          list.find((p) => activeStatuses.has(p.status)) ||
          list.find((p) => p.status === "queued") ||
          (savedId ? list.find((p) => p.id === savedId) : undefined);
        if (target) {
          try {
            const detail = await api.getProject(target.id);
            if (!alive) return;
            applyProjectDetail(detail);
          } catch {
            /* ignore */
          }
        }
      });
      api.assets().then((a) => {
        if (!alive) return;
        setAssets(a);
        setConfig((prev) => {
          if (configDirtyRef.current) return prev;
          return normalizeStudioConfig({ ...a.default_config });
        });
      }).catch(() => {});
      api.listPresets().then((r) => setPresets(r.presets)).catch(() => {});
    });
    return () => {
      alive = false;
    };
  }, []);

  // Polling каждые 1.2 с, пока проект или один из клипов в рендере (или есть очередь)
  const shouldPoll = useMemo(() => {
    if (queuedJobs.length > 0) return true;
    if (batchRerender && (batchRerender.status === "running" || batchRerender.status === "restoring")) return true;
    if (!activeProject) return false;
    if (["queued", "running", "downloading", "transcribing", "scoring", "rendering"].includes(activeProject.status)) return true;
    return clips.some((c) => c.status === "rendering" || c.status === "pending" || c.status === "queued");
  }, [activeProject, clips, queuedJobs.length, batchRerender]);

  useEffect(() => {
    const pid = activeProject?.id;
    if (!shouldPoll) return;
    let stale = false;
    let inFlight = false;
    const poll = async () => {
      if (document.hidden || inFlight) return;
      inFlight = true;
      try {
        if (pid) {
          const res = await api.getProject(pid);
          if (stale) return;
          setActiveProject(res.project);
          setClips(res.clips);
          if (res.logs) setProjectLogs(res.logs);
          setBatchRerender(res.batch_rerender || null);
          if (res.queued_jobs) setQueuedJobs(res.queued_jobs);
          if (res.project.config?.webcam_locked && res.project.config?.webcam_region) {
            setConfig((prev) =>
              prev.webcam_locked
                ? prev
                : {
                    ...prev,
                    webcam_region: res.project.config.webcam_region,
                    webcam_locked: true,
                  }
            );
          }
        } else {
          await refreshProjects();
        }
      } catch {
        /* ignore transient background polling error */
      } finally {
        inFlight = false;
      }
    };
    const timer = setInterval(poll, 1200);
    document.addEventListener("visibilitychange", poll);
    return () => {
      stale = true;
      clearInterval(timer);
      document.removeEventListener("visibilitychange", poll);
    };
  }, [shouldPoll, activeProject?.id]);

  const patchConfig = (patch: Partial<StudioConfig>) => {
    configDirtyRef.current = true;
    setPreviewUrl(null);
    setConfig((prev) => {
      const next = normalizeStudioConfig({ ...prev, ...patch });
      if (patch.source_mode === "movies") {
        if (next.crop_mode === "split") next.crop_mode = "blur";
        if (next.movie_autocrop === undefined) next.movie_autocrop = true;
      }
      return next;
    });
    if (patch.source_mode === "movies" && /^https?:\/\//i.test(source.trim())) {
      setSource("");
      setAudioTracks([]);
      setAudioTracksLoading(false);
    }
  };

  useEffect(() => {
    const trimmed = source.trim();
    const isLocalFile = Boolean(trimmed) && !/^https?:\/\//i.test(trimmed);
    if (!isLocalFile || config.source_mode !== "movies") {
      if (!isLocalFile) setAudioTracks([]);
      setAudioTracksLoading(false);
      return;
    }
    let cancelled = false;
    setAudioTracksLoading(true);
    api
      .probeAudioTracks(trimmed)
      .then((res) => {
        if (cancelled) return;
        setAudioTracks(res.tracks || []);
        setConfig((prev) => ({
          ...prev,
          audio_stream_index: prev.audio_stream_index ?? res.default_track ?? null,
        }));
      })
      .catch(() => {
        if (!cancelled) setAudioTracks([]);
      })
      .finally(() => {
        if (!cancelled) setAudioTracksLoading(false);
      });
    return () => {
      cancelled = true;
      setAudioTracksLoading(false);
    };
  }, [source, config.source_mode]);

  const handleUploadBanner = async (file: File): Promise<string | void> => {
    const res = await api.uploadBanner(file);
    setAssets((prev) => (prev ? { ...prev, banners: res.banners } : prev));
    if (res.uploaded?.name) return res.uploaded.name;
    return file.name;
  };

  const handleMusicUpdated = (items: MusicTrack[]) => {
    setAssets((prev) => (prev ? { ...prev, music: items } : prev));
  };

  const updateSource = (nextSource: string) => {
    setSource(nextSource);
    setWebcamFrameUrl(null);
    setWebcamStatus("");
    if (config.webcam_locked || config.audio_stream_index != null) {
      patchConfig({ webcam_locked: false, audio_stream_index: null });
    }
  };

  const handlePickFile = async () => {
    const chosen = await nativePickVideo();
    if (chosen) {
      updateSource(chosen);
      setErrorMsg("");
    }
  };

  const handleStartProjectWithConfig = async (cfgToUse: StudioConfig) => {
    setErrorMsg("");
    if (!source.trim()) {
      setErrorMsg("Укажите ссылку или выберите видеофайл.");
      return;
    }
    try {
      const res = await api.createProject(source.trim(), cfgToUse);
      setActiveProject(res.project);
      setClips(res.clips);
      if (res.queued_jobs) setQueuedJobs(res.queued_jobs);
      setProjectLogs([]);
      setSelectedClipId(null);
      setSelectedBatchIds([]);
      setPreviewUrl(null);
      refreshProjects();
    } catch (e) {
      setErrorMsg((e as Error).message);
      throw e;
    }
  };

  const handleStartProject = async () => {
    await handleStartProjectWithConfig(config).catch(() => {});
  };

  const handleOpenWizard = () => {
    if (!source.trim()) {
      setErrorMsg("Укажите ссылку или выберите видеофайл перед настройкой.");
      return;
    }
    setErrorMsg("");
    setWizardMode("create");
    setWizardOpen(true);
  };

  const handleOpenRerenderWizard = () => {
    if (!activeProject) return;
    setErrorMsg("");
    setWizardMode("rerender");
    setWizardOpen(true);
  };

  const handleQuickStartPreset = (preset: Preset) => {
    const merged = normalizeStudioConfig({
      ...FALLBACK_CONFIG,
      ...preset.config,
      ...retentionPatchFromPreset(preset.config),
      // Пресет без uniquify_mode не должен сбрасывать выбор пользователя
      // на экране запуска обратно в "off".
      uniquify_mode:
        preset.config.uniquify_mode ?? config.uniquify_mode ?? FALLBACK_CONFIG.uniquify_mode,
    });
    setActivePresetId(preset.id);
    setConfig(merged);
    if (!source.trim()) {
      setErrorMsg("Пресет применён. Вставьте ссылку или выберите файл для запуска.");
      return;
    }
    void handleStartProjectWithConfig(merged).catch(() => {});
  };

  const selectedClip = useMemo(
    () => clips.find((c) => c.id === selectedClipId) || null,
    [clips, selectedClipId]
  );

  const handleCancelProject = async () => {
    if (!activeProject) return;
    try {
      const res = await api.cancelProject(activeProject.id);
      setActiveProject(res.project);
      if (res.queued_jobs) setQueuedJobs(res.queued_jobs);
      refreshProjects();
    } catch (e) {
      setErrorMsg((e as Error).message);
    }
  };

  const handlePrioritizeProject = async (projectId: string, forceNow: boolean) => {
    setErrorMsg("");
    const requestId = ++projectRequestRef.current;
    try {
      const res = await api.prioritizeJob(projectId, forceNow);
      if (requestId !== projectRequestRef.current) return;
      if (res.queued_jobs) setQueuedJobs(res.queued_jobs);
      if (forceNow || activeProject?.id === projectId) {
        try {
          const detail = await api.getProject(projectId);
          if (requestId !== projectRequestRef.current) return;
          applyProjectDetail(detail);
        } catch {
          if (requestId !== projectRequestRef.current) return;
          setActiveProject(res.project);
          setSource(res.project.source_url_or_path);
          setConfig(normalizeStudioConfig({ ...FALLBACK_CONFIG, ...res.project.config }));
          setSelectedClipId(null);
          setSelectedBatchIds([]);
          setPreviewUrl(null);
        }
        setTab("studio");
      }
      await refreshProjects();
    } catch (e) {
      setErrorMsg((e as Error).message);
    }
  };

  const handleClearQueue = async () => {
    setErrorMsg("");
    try {
      const res = await api.clearQueue();
      setProjects(res.projects);
      setQueuedJobs(res.queued_jobs || []);
      if (activeProject && res.cleared_ids.includes(activeProject.id)) {
        const detail = await api.getProject(activeProject.id);
        setActiveProject(detail.project);
      }
    } catch (e) {
      setErrorMsg((e as Error).message);
    }
  };

  const handleCancelQueuedJob = async (projectId: string) => {
    setErrorMsg("");
    try {
      const res = await api.cancelProject(projectId);
      if (res.queued_jobs) setQueuedJobs(res.queued_jobs);
      if (activeProject?.id === projectId) {
        setActiveProject(res.project);
      }
      await refreshProjects();
    } catch (e) {
      setErrorMsg((e as Error).message);
    }
  };

  const handleResumeProject = async (projectId: string, restart = false) => {
    setErrorMsg("");
    const requestId = ++projectRequestRef.current;
    setSelectedClipId(null);
    setSelectedBatchIds([]);
    setPreviewUrl(null);
    try {
      const res = await api.resumeJob(projectId, restart);
      if (requestId !== projectRequestRef.current) return;
      setActiveProject(res.project);
      setSource(res.project.source_url_or_path);
      configDirtyRef.current = true;
      setConfig(normalizeStudioConfig({ ...FALLBACK_CONFIG, ...(res.project.config || {}) }));
      if (restart) {
        setClips([]);
        setProjectLogs([]);
        setBatchRerender(null);
      } else {
        try {
          const detail = await api.getProject(projectId);
          if (requestId !== projectRequestRef.current) return;
          applyProjectDetail(detail);
        } catch (e) {
          setErrorMsg(e instanceof Error ? e.message : String(e));
        }
      }
      setTab("studio");
      void refreshProjects();
    } catch (e) {
      setErrorMsg((e as Error).message);
    }
  };

  const handleRenameProject = async (projectId: string, title: string) => {
    try {
      const res = await api.renameProject(projectId, title);
      if (activeProject?.id === projectId) {
        setActiveProject(res.project);
      }
      setProjects((prev) => prev.map((p) => (p.id === projectId ? { ...p, ...res.project } : p)));
    } catch (e) {
      setErrorMsg((e as Error).message);
    }
  };

  const handleRerenderClip = async (clipId: string) => {
    try {
      const res = await api.rerenderClip(clipId, config);
      setClips((prev) => prev.map((c) => (c.id === clipId ? res.clip : c)));
      setPreviewUrl(null);
    } catch (e) {
      setErrorMsg((e as Error).message);
    }
  };

  const pickingProject = wizardOpen && wizardMode === "rerender";
  const effectiveWebcamSource = pickingProject
    ? activeProject?.source_url_or_path || ""
    : source.trim() || activeProject?.source_url_or_path || "";
  const webcamDraft = useRef<{
    region: StudioConfig["webcam_region"];
    apply: (region: StudioConfig["webcam_region"]) => void;
  } | null>(null);
  const effectiveProjectId =
    activeProject && activeProject.source_url_or_path === effectiveWebcamSource
      ? activeProject.id
      : undefined;

  const handleAutoWebcam = async () => {
    if (!effectiveWebcamSource) {
      setWebcamStatus("Сначала укажите видеофайл или ссылку.");
      return;
    }
    setWebcamLoading(true);
    setWebcamStatus("Ищу вебку (OpenCV)…");
    try {
      const res = await api.autoDetectWebcam(effectiveWebcamSource, undefined, effectiveProjectId);
      if (res.frame_url) {
        setWebcamFrameUrl(`${res.frame_url}?t=${Date.now()}`);
      }
      if (res.found && res.bbox) {
        patchConfig({ webcam_region: res.bbox, webcam_locked: true });
        const srcTxt = res.source === "local" ? "локально (OpenCV)" : "Qwen-VL";
        setWebcamStatus(`Найдено (${srcTxt}): ${res.bbox.map((v) => v.toFixed(2)).join(", ")}`);
      } else {
        setWebcamStatus("Вебка не найдена автоматически — укажите её мышью на кадре.");
        if (res.frame_url) {
          setWebcamPickerOpen(true);
        }
      }
    } catch (e) {
      setWebcamStatus((e as Error).message);
    } finally {
      setWebcamLoading(false);
    }
  };

  const handleOpenWebcamPicker = () => {
    if (!effectiveWebcamSource) {
      setWebcamStatus("Сначала укажите видеофайл или ссылку.");
      return;
    }
    setWebcamPickerOpen(true);
  };

  const handleTestRender = async () => {
    setTestRendering(true);
    setTestRenderError("");
    try {
      const res = await api.testRender({
        clip_id: selectedClip?.id || null,
        source: selectedClip ? null : source.trim() || null,
        config,
      });
      if (res.webcam_region) {
        patchConfig({ webcam_region: res.webcam_region, webcam_locked: true });
      }
      setPreviewUrl(`${res.preview_url}?t=${Date.now()}`);
    } catch (e) {
      setTestRenderError((e as Error).message);
    } finally {
      setTestRendering(false);
    }
  };

  const handlePublishClip = (clip: Clip) => {
    setPublishNotice("");
    setPublishTarget(clip);
  };

  const toggleBatchSelect = (clipId: string) => {
    setSelectedBatchIds((prev) =>
      prev.includes(clipId) ? prev.filter((id) => id !== clipId) : [...prev, clipId]
    );
  };

  const selectUnpublishedBatch = () => {
    const ids = clips
      .filter(
        (c) =>
          c.status === "ready" &&
          !(c.published || []).some(
            (r) => (r.platforms || []).includes("instagram") && !r.error
          )
      )
      .map((c) => c.id);
    setSelectedBatchIds(ids);
  };

  const batchClips = useMemo(() => {
    const ready = clips.filter((c) => c.status === "ready");
    if (selectedBatchIds.length === 0) return ready;
    const picked = new Set(selectedBatchIds);
    return ready.filter((c) => picked.has(c.id));
  }, [clips, selectedBatchIds]);

  const refreshActiveProject = async () => {
    if (!activeProject) return;
    try {
      const res = await api.getProject(activeProject.id);
      setActiveProject(res.project);
      setClips(res.clips);
      setBatchRerender(res.batch_rerender || null);
    } catch (e) {
      setErrorMsg(e instanceof Error ? e.message : String(e));
    }
  };

  const handleOpenProject = async (projectId: string) => {
    setErrorMsg("");
    setBatchRerender(null);
    setSelectedClipId(null);
    setSelectedBatchIds([]);
    setPreviewUrl(null);
    const requestId = ++projectRequestRef.current;
    try {
      const res = await api.getProject(projectId);
      if (requestId !== projectRequestRef.current) return;
      applyProjectDetail(res, { selectFirstReady: true });
      setTab("studio");
    } catch (e) {
      if (requestId === projectRequestRef.current) {
        setErrorMsg((e as Error).message);
      }
    }
  };

  const [deferSetup, setDeferSetup] = useState(false);
  const [repairModalOpen, setRepairModalOpen] = useState(false);
  const [repairBusy, setRepairBusy] = useState(false);
  const [repairResult, setRepairResult] = useState<RepairResult | null>(null);
  const [repairError, setRepairError] = useState("");

  const handleRunRepair = async () => {
    setRepairModalOpen(true);
    setRepairBusy(true);
    setRepairError("");
    setRepairResult(null);
    try {
      const res = await api.repairSystem();
      setRepairResult(res);
      await refreshHealth(true);
    } catch (e) {
      setRepairError(e instanceof Error ? e.message : String(e));
    } finally {
      setRepairBusy(false);
    }
  };

  if (!sessionReady) {
    return (
      <div className="h-full w-full flex items-center justify-center bg-[#09090B] text-[13px] text-[#A1A1AA]">
        Инициализация защищённой сессии boCut Studio…
      </div>
    );
  }

  return (
    <div className="h-full w-full overflow-hidden flex bg-[#09090B] text-[#F4F4F5]">
      <SidebarConfig
        tab={tab}
        onTabChange={(next) => {
          if (next === "horizontal") setHorizontalOpened(true);
          setTab(next);
        }}
        health={health}
        update={updater}
        config={config}
        assets={assets}
        onConfigPatch={patchConfig}
        onMusicUpdated={handleMusicUpdated}
      />

      {tab === "studio" && (
        <ClipsGrid
            source={source}
            onSourceChange={updateSource}
            onPickFile={handlePickFile}
            config={config}
            onConfigChange={patchConfig}
            project={activeProject}
            clips={clips}
            logs={projectLogs}
            selectedClipId={selectedClipId}
            onSelectClip={(c) => {
              setSelectedClipId(c.id);
              setPreviewUrl(null);
            }}
            onStartProject={handleStartProject}
            onCancelProject={handleCancelProject}
            onResumeProject={(restart) => {
              if (activeProject) void handleResumeProject(activeProject.id, restart);
            }}
            onPrioritizeProject={handlePrioritizeProject}
            onClearQueue={handleClearQueue}
            onCancelQueuedJob={handleCancelQueuedJob}
            queuedJobs={queuedJobs}
            onRenameProject={async (title) => {
              if (activeProject) await handleRenameProject(activeProject.id, title);
            }}
            onRerenderClip={handleRerenderClip}
            onCancelClipRerender={async (clipId) => {
              try {
                const res = await api.cancelClipRerender(clipId);
                setClips((prev) => prev.map((c) => (c.id === res.clip.id ? res.clip : c)));
              } catch (e) {
                setErrorMsg(e instanceof Error ? e.message : String(e));
              }
            }}
            onWatchClip={(c) => {
              setSelectedClipId(c.id);
              setPlayerClipId(c.id);
            }}
            onEditClip={(c) => {
              setSelectedClipId(c.id);
              setEditorClipId(c.id);
            }}
            onRevealClip={async (c) => {
              try {
                await api.revealClipFile(c.id);
              } catch (e) {
                const msg = e instanceof Error ? e.message : String(e);
                setErrorMsg(msg);
                window.alert(msg);
              }
            }}
            onOpenProjectFolder={async (projectId) => {
              try {
                await api.openProjectFolder(projectId);
              } catch (e) {
                const msg = e instanceof Error ? e.message : String(e);
                setErrorMsg(msg);
                window.alert(msg);
              }
            }}
            batchRerender={batchRerender}
            assets={assets}
            presets={presets}
            onApplyPreset={(p) =>
              setConfig(
                normalizeStudioConfig({
                  ...FALLBACK_CONFIG,
                  ...p.config,
                  ...retentionPatchFromPreset(p.config),
                  // Стандартный пресет без uniquify_mode не затирает выбор.
                  uniquify_mode:
                    p.config.uniquify_mode ?? config.uniquify_mode ?? FALLBACK_CONFIG.uniquify_mode,
                })
              )
            }
            onQuickStartPreset={handleQuickStartPreset}
            onOpenWizard={handleOpenWizard}
            onOpenRerenderWizard={handleOpenRerenderWizard}
            onOpenPreviewDrawer={() => setPreviewDrawerOpen(true)}
            onRepairClick={() => void handleRunRepair()}
            repairBusy={repairBusy}
            onBatchRerender={async (projectId, clipIds, overrides) => {
              setErrorMsg("");
              try {
                const res = await api.rerenderAllClips(projectId, clipIds, overrides);
                setBatchRerender(res.batch);
              } catch (e) {
                const msg = e instanceof Error ? e.message : String(e);
                setErrorMsg(msg);
                window.alert(msg);
              }
            }}
            onCancelBatchRerender={async (projectId) => {
              try {
                const res = await api.cancelRerenderAll(projectId);
                if (res.batch) setBatchRerender(res.batch);
              } catch (e) {
                setErrorMsg(e instanceof Error ? e.message : String(e));
              }
            }}
            onClipsRandomized={(updatedClips, batch) => {
              setClips((prev) => {
                const byId = new Map(updatedClips.map((c) => [c.id, c]));
                return prev.map((c) => byId.get(c.id) || c);
              });
              if (batch) setBatchRerender(batch);
            }}
            onPublishClip={handlePublishClip}
            selectedBatchIds={selectedBatchIds}
            onToggleBatchSelect={toggleBatchSelect}
            onSelectUnpublishedBatch={selectUnpublishedBatch}
            onClearBatchSelect={() => setSelectedBatchIds([])}
            onOpenBatchReels={() => {
              setPublishNotice("");
              setBatchOpen(true);
            }}
            onOpenSendToBot={() => {
              setPublishNotice("");
              setSendToBotOpen(true);
            }}
            zernioOk={Boolean(health?.zernio_ok)}
            audioTracks={audioTracks}
            audioTracksLoading={audioTracksLoading}
            errorMsg={errorMsg}
            onOpenSettings={() => setTab("settings")}
            aiEnabled={Boolean(health?.ai_enabled)}
          />
      )}

      {/* Preserve the VOD, playback position and edits while switching sections. */}
      {horizontalOpened && (
        <div hidden={tab !== "horizontal"} className="flex-1 min-w-0 h-full">
          <ErrorBoundary title="Ошибка нарезки 16:9" fullscreen={false}
            onReset={() => { setHorizontalOpened(false); setTab("studio"); }}>
            <React.Suspense fallback={loadingPanel}>
              <HorizontalCutterView active={tab === "horizontal"} />
            </React.Suspense>
          </ErrorBoundary>
        </div>
      )}

      {tab === "downloader" && (
        <React.Suspense fallback={loadingPanel}>
          <DownloaderView aiEnabled={Boolean(health?.ai_enabled)} />
        </React.Suspense>
      )}

      {tab === "projects" && (
        <ProjectsView
          projects={projects}
          onRefresh={refreshProjects}
          onOpenProject={handleOpenProject}
          onRenameProject={handleRenameProject}
          onResumeProject={(id) => handleResumeProject(id, false)}
          onPrioritizeProject={handlePrioritizeProject}
          onCancelProject={handleCancelQueuedJob}
          onDeleteProject={async (id) => {
            await api.deleteProject(id);
            if (activeProject?.id === id) {
              setActiveProject(null);
              setClips([]);
            }
            refreshProjects();
          }}
        />
      )}

      {tab === "streamers" && (
        <React.Suspense fallback={loadingPanel}>
          <StreamersView
            presets={presets}
            assets={assets}
            currentConfig={config}
            onProjectQueued={(proj) => {
              projectRequestRef.current += 1;
              void refreshProjects();
              setActiveProject(proj);
              setClips([]);
              setProjectLogs([]);
              setBatchRerender(null);
              setSelectedClipId(null);
              setSelectedBatchIds([]);
              setPreviewUrl(null);
              setSource(proj.source_url_or_path);
              configDirtyRef.current = true;
              setConfig(normalizeStudioConfig({ ...FALLBACK_CONFIG, ...(proj.config || {}) }));
              setTab("studio");
            }}
          />
        </React.Suspense>
      )}

      {tab === "settings" && (
        <React.Suspense fallback={loadingPanel}>
          <SettingsView health={health} onHealthRefresh={refreshHealth} update={updater} />
        </React.Suspense>
      )}

      <Drawer
        open={previewDrawerOpen}
        onClose={() => setPreviewDrawerOpen(false)}
        title="Макет и превью 9:16"
      >
        <WysiwygPreview
          config={config}
          onChange={patchConfig}
          selectedClip={selectedClip}
          previewUrl={previewUrl}
          assets={assets}
          onTestRender={handleTestRender}
          testRendering={testRendering}
          testRenderError={testRenderError}
        />
      </Drawer>

      <ErrorBoundary
        title="Ошибка окна настройки"
        onReset={() => setWizardOpen(false)}
        resetLabel="Закрыть окно"
      >
        {wizardOpen && (
          <React.Suspense fallback={loadingPanel}>
            <SetupWizardModal
              open={wizardOpen}
              mode={wizardMode}
              targetClipCount={selectedBatchIds.length > 0 ? selectedBatchIds.length : clips.length}
              source={wizardMode === "rerender" ? (activeProject?.title || source) : source}
              initialConfig={normalizeStudioConfig(
                wizardMode === "rerender" ? { ...FALLBACK_CONFIG, ...(activeProject?.config || config) } : config
              )}
              assets={assets}
              presets={presets}
              activePresetId={activePresetId}
              onSelectPresetId={setActivePresetId}
              onClose={() => setWizardOpen(false)}
              onOpenWebcamPicker={(region, apply) => {
                webcamDraft.current = { region, apply };
                handleOpenWebcamPicker();
              }}
              onUploadBanner={handleUploadBanner}
              onMusicUpdated={handleMusicUpdated}
              onSavePreset={async (name, cfgToSave) => {
                const res = await api.savePreset(name, cfgToSave);
                setPresets(res.presets);
                return res.preset;
              }}
              onLaunch={async (cfgToLaunch) => {
                const cleanCfg: StudioConfig =
                  cfgToLaunch.source_mode === "movies"
                    ? cfgToLaunch
                    : { ...cfgToLaunch, part_badge_enabled: false, movie_part_badge: false };
                setConfig(cleanCfg);
                if (wizardMode === "rerender" && activeProject) {
                  const res = await api.rerenderAllClips(
                    activeProject.id,
                    selectedBatchIds.length > 0 ? selectedBatchIds : null,
                    cleanCfg
                  );
                  setBatchRerender(res.batch);
                } else {
                  await handleStartProjectWithConfig(cleanCfg);
                }
                setWizardOpen(false);
              }}
            />
          </React.Suspense>
        )}
      </ErrorBoundary>

      <ClipPlayerModal
        clips={clips}
        clipId={playerClipId}
        onSelectClipId={setPlayerClipId}
        onClose={() => setPlayerClipId(null)}
        onEditClip={(c) => {
          setSelectedClipId(c.id);
          setEditorClipId(c.id);
        }}
        onRevealClip={async (c) => {
          try {
            await api.revealClipFile(c.id);
          } catch (e) {
            const msg = e instanceof Error ? e.message : String(e);
            setErrorMsg(msg);
          }
        }}
        onOpenSendToBot={(c) => {
          setSelectedBatchIds([c.id]);
          setSendToBotOpen(true);
        }}
      />

      <WebcamPickerModal
        open={webcamPickerOpen}
        source={effectiveWebcamSource}
        projectId={effectiveProjectId}
        initialRegion={webcamDraft.current?.region ?? config.webcam_region}
        initialFrameUrl={wizardOpen ? null : webcamFrameUrl}
        onClose={() => { webcamDraft.current = null; setWebcamPickerOpen(false); }}
        onApply={(region, frameUrl) => {
          if (webcamDraft.current) {
            webcamDraft.current.apply(region);
            webcamDraft.current = null;
            setWebcamPickerOpen(false);
            return;
          }
          patchConfig({ webcam_region: region, webcam_locked: true });
          if (frameUrl) setWebcamFrameUrl(frameUrl);
          setWebcamStatus(`Вебка выбрана вручную: ${region.map((v) => v.toFixed(2)).join(", ")}`);
          setWebcamPickerOpen(false);
        }}
      />

      <PublishModal
        clip={publishTarget}
        onClose={() => setPublishTarget(null)}
        onOpenSettings={() => setTab("settings")}
        onPublished={(updatedClip, summary) => {
          if (updatedClip) {
            setClips((prev) => prev.map((c) => (c.id === updatedClip.id ? updatedClip : c)));
          }
          setPublishNotice(summary);
          setPublishTarget(null);
        }}
      />

      {batchOpen && (
        <React.Suspense fallback={loadingPanel}>
          <BatchReelsModal
            open={batchOpen}
            clips={batchClips}
            onClose={() => setBatchOpen(false)}
            onOpenSettings={() => {
              setBatchOpen(false);
              setTab("settings");
            }}
            onUpdated={(summary) => {
              void refreshActiveProject();
              if (summary) setPublishNotice(summary);
            }}
          />
        </React.Suspense>
      )}

      <SendToBotModal
        open={sendToBotOpen}
        project={activeProject}
        clips={clips}
        initialSelectedIds={selectedBatchIds}
        onClose={() => setSendToBotOpen(false)}
        onOpenSettings={() => {
          setSendToBotOpen(false);
          setTab("settings");
        }}
        onCompleted={(summary) => {
          setPublishNotice(summary);
        }}
      />

      <ErrorBoundary
        title="Ошибка редактора клипа"
        onReset={() => setEditorClipId(null)}
        resetLabel="Закрыть редактор"
      >
        {editorClipId && (
          <React.Suspense fallback={loadingPanel}>
            <ClipEditorModal
              clipId={editorClipId}
              globalConfig={config}
              projectConfig={activeProject?.config}
              projectSourceMode={activeProject?.source_mode}
              projectSource={activeProject?.source_url_or_path}
              assets={assets}
              aiEnabled={Boolean(health?.ai_enabled)}
              onClose={() => setEditorClipId(null)}
              onSaved={(updatedClip, rerendering) => {
                setClips((prev) => prev.map((c) => (c.id === updatedClip.id ? updatedClip : c)));
                setSelectedClipId(updatedClip.id);
                if (rerendering) {
                  setPreviewUrl(null);
                }
              }}
              onApplyToAll={async (overrides) => {
                if (!activeProject) return;
                const res = await api.rerenderAllClips(activeProject.id, null, overrides);
                setBatchRerender(res.batch);
              }}
              onRetentionsUpdated={(items) =>
                setAssets((prev) => (prev ? { ...prev, retentions: items } : prev))
              }
              onMusicUpdated={handleMusicUpdated}
            />
          </React.Suspense>
        )}
      </ErrorBoundary>

      <RepairModal
        open={repairModalOpen}
        busy={repairBusy}
        result={repairResult}
        error={repairError}
        onRetry={() => void handleRunRepair()}
        onClose={() => setRepairModalOpen(false)}
      />

      <OnboardingModal
        open={Boolean(health?.needs_onboarding) && !deferSetup}
        onDefer={() => setDeferSetup(true)}
        health={health}
        onCompleted={async () => {
          await refreshHealth(false);
          api.assets().then((a) => setAssets(a)).catch(() => {});
        }}
      />

      {publishNotice && (
        <div className="fixed bottom-4 right-4 z-40 px-4 py-2.5 rounded-xl bg-[#18181B] border border-white/[0.12] text-[13px] text-[#D4D4D8] shadow-2xl flex items-center gap-3">
          <span>{publishNotice}</span>
          <button
            type="button"
            onClick={() => setPublishNotice("")}
            className="text-[#D4D4D8]/70 hover:text-white"
          >
            ✕
          </button>
        </div>
      )}
    </div>
  );
}
