import React, { useEffect, useMemo, useState } from "react";
import { api, nativePickVideo, nativeRevealFile } from "./api";
import { BatchReelsModal } from "./components/BatchReelsModal";
import { ClipEditorModal } from "./components/ClipEditorModal";
import { ClipsGrid } from "./components/ClipsGrid";
import { OnboardingModal } from "./components/OnboardingModal";
import { ProjectsView } from "./components/ProjectsView";
import { PublishModal } from "./components/PublishModal";
import { SettingsView } from "./components/SettingsView";
import { type NavTab, SidebarConfig } from "./components/SidebarConfig";
import { WebcamPickerModal } from "./components/WebcamPickerModal";
import { WysiwygPreview } from "./components/WysiwygPreview";
import type { AssetsInfo, Clip, HealthInfo, Preset, Project, StudioConfig } from "./types";

const FALLBACK_CONFIG: StudioConfig = {
  source_mode: "video",
  mode: "local",
  clip_len: 45,
  timecodes: "00:01:10-00:01:55\n00:03:00-00:03:45",
  ai_count: 5,
  hybrid: true,
  crop_mode: "blur",
  cam_top: true,
  cam_pct: 35,
  webcam_region: [0.69, 0.66, 0.3, 0.33],
  webcam_locked: false,
  separator: false,
  sep_color: "white",
  sub_style: "Караоке",
  sub_model: "small",
  sub_lang: null,
  sub_font: "Montserrat ExtraBold",
  sub_size: 96,
  sub_accent: "Жёлтый",
  sub_caps: true,
  sub_margin_v: 400,
  ai_subs_mode: "Выкл",
  glossary: "",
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
  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [assets, setAssets] = useState<AssetsInfo | null>(null);
  const [presets, setPresets] = useState<Preset[]>([]);
  const [projects, setProjects] = useState<Project[]>([]);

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
  const [selectedBatchIds, setSelectedBatchIds] = useState<string[]>([]);
  const [editorClipId, setEditorClipId] = useState<string | null>(null);
  const [testRendering, setTestRendering] = useState(false);
  const [testRenderError, setTestRenderError] = useState("");

  const refreshHealth = async (refreshHw = false) => {
    try {
      setHealth(await api.health(refreshHw));
    } catch {
      /* ignore transient boot polling */
    }
  };

  const refreshProjects = async () => {
    try {
      const res = await api.listProjects();
      setProjects(res.projects);
    } catch {
      /* ignore */
    }
  };

  useEffect(() => {
    refreshHealth();
    refreshProjects();
    api.assets().then((a) => {
      setAssets(a);
      setConfig((prev) => ({ ...a.default_config, ...prev }));
    }).catch(() => {});
    api.listPresets().then((r) => setPresets(r.presets)).catch(() => {});
  }, []);

  // Polling каждые 1.2 с, пока проект или один из клипов в рендере
  const shouldPoll = useMemo(() => {
    if (!activeProject) return false;
    if (activeProject.status === "queued" || activeProject.status === "running") return true;
    return clips.some((c) => c.status === "rendering" || c.status === "pending");
  }, [activeProject, clips]);

  useEffect(() => {
    if (!shouldPoll || !activeProject) return;
    const timer = setInterval(async () => {
      try {
        const res = await api.getProject(activeProject.id);
        setActiveProject(res.project);
        setClips(res.clips);
        if (res.logs) setProjectLogs(res.logs);
        if (res.project.config?.webcam_locked && !config.webcam_locked && res.project.config?.webcam_region) {
          patchConfig({
            webcam_region: res.project.config.webcam_region,
            webcam_locked: true,
          });
        }
      } catch {
        /* ignore */
      }
    }, 1200);
    return () => clearInterval(timer);
  }, [shouldPoll, activeProject]);

  const patchConfig = (patch: Partial<StudioConfig>) => {
    setConfig((prev) => ({ ...prev, ...patch }));
  };

  const selectedClip = useMemo(
    () => clips.find((c) => c.id === selectedClipId) || null,
    [clips, selectedClipId]
  );

  const updateSource = (nextSource: string) => {
    setSource(nextSource);
    setWebcamFrameUrl(null);
    setWebcamStatus("");
    if (config.webcam_locked) {
      patchConfig({ webcam_locked: false });
    }
  };

  const handlePickFile = async () => {
    const chosen = await nativePickVideo();
    if (chosen) {
      updateSource(chosen);
      setErrorMsg("");
    }
  };

  const handleStartProject = async () => {
    setErrorMsg("");
    if (!source.trim()) {
      setErrorMsg("Укажите ссылку или выберите видеофайл.");
      return;
    }
    try {
      const res = await api.createProject(source.trim(), config);
      setActiveProject(res.project);
      setClips(res.clips);
      setProjectLogs([]);
      setSelectedClipId(null);
      setSelectedBatchIds([]);
      setPreviewUrl(null);
      refreshProjects();
    } catch (e) {
      setErrorMsg((e as Error).message);
    }
  };

  const handleCancelProject = async () => {
    if (!activeProject) return;
    try {
      const res = await api.cancelProject(activeProject.id);
      setActiveProject(res.project);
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

  const effectiveWebcamSource = source.trim() || activeProject?.source_url_or_path || "";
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
    } catch {
      /* ignore */
    }
  };

  const handleOpenProject = async (projectId: string) => {
    try {
      const res = await api.getProject(projectId);
      setActiveProject(res.project);
      setClips(res.clips);
      setProjectLogs(res.logs || []);
      setConfig({ ...FALLBACK_CONFIG, ...res.project.config });
      setSource(res.project.source_url_or_path);
      setSelectedClipId(res.clips.find((c) => c.status === "ready")?.id || null);
      setSelectedBatchIds([]);
      setPreviewUrl(null);
      setTab("studio");
    } catch (e) {
      setErrorMsg((e as Error).message);
    }
  };

  return (
    <div className="h-screen w-screen overflow-hidden flex bg-[#0D0F14] text-slate-100">
      <SidebarConfig
        tab={tab}
        onTabChange={setTab}
        config={config}
        onChange={patchConfig}
        assets={assets}
        presets={presets}
        onSavePreset={async (name) => {
          const res = await api.savePreset(name, config);
          setPresets(res.presets);
        }}
        onApplyPreset={(p) => setConfig({ ...FALLBACK_CONFIG, ...p.config })}
        onDeletePreset={async (id) => {
          await api.deletePreset(id);
          setPresets((prev) => prev.filter((p) => p.id !== id));
        }}
        onAutoWebcam={handleAutoWebcam}
        onOpenWebcamPicker={handleOpenWebcamPicker}
        webcamFrameUrl={webcamFrameUrl}
        webcamLoading={webcamLoading}
        webcamStatus={webcamStatus}
        health={health}
      />

      {tab === "studio" && (
        <>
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
            onRerenderClip={handleRerenderClip}
            onEditClip={(c) => {
              setSelectedClipId(c.id);
              setEditorClipId(c.id);
            }}
            onRevealClip={nativeRevealFile}
            onPublishClip={handlePublishClip}
            selectedBatchIds={selectedBatchIds}
            onToggleBatchSelect={toggleBatchSelect}
            onSelectUnpublishedBatch={selectUnpublishedBatch}
            onClearBatchSelect={() => setSelectedBatchIds([])}
            onOpenBatchReels={() => {
              setPublishNotice("");
              setBatchOpen(true);
            }}
            zernioOk={Boolean(health?.zernio_ok)}
            onYoutubeLoggedIn={() => {
              void refreshHealth(false);
            }}
            errorMsg={errorMsg}
          />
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
        </>
      )}

      {tab === "projects" && (
        <ProjectsView
          projects={projects}
          onRefresh={refreshProjects}
          onOpenProject={handleOpenProject}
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

      {tab === "settings" && (
        <SettingsView health={health} onHealthRefresh={refreshHealth} />
      )}

      <WebcamPickerModal
        open={webcamPickerOpen}
        source={effectiveWebcamSource}
        projectId={effectiveProjectId}
        initialRegion={config.webcam_region}
        initialFrameUrl={webcamFrameUrl}
        onClose={() => setWebcamPickerOpen(false)}
        onYoutubeLoggedIn={() => {
          void refreshHealth(false);
        }}
        onApply={(region, frameUrl) => {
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

      <ClipEditorModal
        clipId={editorClipId}
        globalConfig={config}
        onClose={() => setEditorClipId(null)}
        onSaved={(updatedClip, rerendering) => {
          setClips((prev) => prev.map((c) => (c.id === updatedClip.id ? updatedClip : c)));
          setSelectedClipId(updatedClip.id);
          if (rerendering) {
            setPreviewUrl(null);
          }
        }}
      />

      <OnboardingModal
        open={Boolean(health?.needs_onboarding)}
        health={health}
        onCompleted={async () => {
          await refreshHealth(false);
          api.assets().then((a) => setAssets(a)).catch(() => {});
        }}
      />

      {publishNotice && (
        <div className="fixed bottom-4 right-4 z-40 px-4 py-2.5 rounded-xl bg-emerald-950/90 border border-emerald-500/50 text-xs text-emerald-200 shadow-2xl flex items-center gap-3">
          <span>{publishNotice}</span>
          <button
            type="button"
            onClick={() => setPublishNotice("")}
            className="text-emerald-300/70 hover:text-white"
          >
            ✕
          </button>
        </div>
      )}
    </div>
  );
}
