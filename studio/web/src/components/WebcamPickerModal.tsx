import React, { useEffect, useRef, useState } from "react";
import { Check, ClipboardPaste, Crosshair, ImageUp, KeyRound, Link2, Loader2, SkipForward, Wand2, X } from "lucide-react";
import { api, isYoutubeAuthError } from "../api";

interface Props {
  open: boolean;
  source: string;
  projectId?: string;
  initialRegion: [number, number, number, number];
  initialFrameUrl: string | null;
  onClose: () => void;
  onApply: (region: [number, number, number, number], frameUrl: string | null) => void;
  onYoutubeLoggedIn?: () => void;
}

const CORNER_PRESETS: Array<{ label: string; region: [number, number, number, number] }> = [
  { label: "↖ Лево верх", region: [0.01, 0.01, 0.30, 0.33] },
  { label: "↗ Право верх", region: [0.69, 0.01, 0.30, 0.33] },
  { label: "↙ Лево низ", region: [0.01, 0.66, 0.30, 0.33] },
  { label: "↘ Право низ", region: [0.69, 0.66, 0.30, 0.33] },
];

type DragMode =
  | { kind: "draw"; ox: number; oy: number }
  | { kind: "move"; sx: number; sy: number; orig: [number, number, number, number] }
  | { kind: "resize"; ox: number; oy: number };

export const WebcamPickerModal: React.FC<Props> = ({
  open,
  source,
  projectId,
  initialRegion,
  initialFrameUrl,
  onClose,
  onApply,
  onYoutubeLoggedIn,
}) => {
  const [frameUrl, setFrameUrl] = useState<string | null>(initialFrameUrl);
  const [region, setRegion] = useState<[number, number, number, number]>(initialRegion);
  const [baseTime, setBaseTime] = useState<number | null>(null);
  const [loading, setLoading] = useState(false);
  const [ytAuthLoading, setYtAuthLoading] = useState(false);
  const [ytNeedAuth, setYtNeedAuth] = useState(false);
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const [aspectWarning, setAspectWarning] = useState("");
  const [dropActive, setDropActive] = useState(false);

  const boxRef = useRef<HTMLDivElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const objectUrlRef = useRef<string | null>(null);
  const dragModeRef = useRef<DragMode | null>(null);

  const revokeObjectUrl = () => {
    if (objectUrlRef.current) {
      URL.revokeObjectURL(objectUrlRef.current);
      objectUrlRef.current = null;
    }
  };

  const loadImageFile = (file: File, via: string) => {
    if (!file.type.startsWith("image/")) {
      setError("Выберите изображение (PNG, JPG или WebP).");
      return;
    }
    revokeObjectUrl();
    const url = URL.createObjectURL(file);
    objectUrlRef.current = url;
    setFrameUrl(url);
    setError("");
    setYtNeedAuth(false);
    setAspectWarning("");
    setStatus(`Скриншот загружен (${via}). Выделите вебку мышью или потяните рамку.`);
  };

  useEffect(() => {
    if (!open) {
      revokeObjectUrl();
      return;
    }
    setRegion(initialRegion);
    setFrameUrl(initialFrameUrl);
    setBaseTime(null);
    setError("");
    setAspectWarning("");
    setYtNeedAuth(false);

    if (initialFrameUrl) {
      setStatus("Выделите вебку мышью, вставьте скриншот (Ctrl+V) или выберите угол.");
      return;
    }
    const clean = source.trim();
    if (!clean) {
      setStatus("Сделайте скриншот всего кадра 16:9 (Win+Shift+S) и нажмите Ctrl+V, либо выберите файл.");
      return;
    }
    // Никогда не запускаем авто-скачивание / ffprobe при открытии модалки — кадр берётся только по явному клику
    if (/^https?:\/\//i.test(clean)) {
      setStatus("Вставьте скриншот кадра (Ctrl+V), выберите файл или нажмите «Взять кадр по ссылке».");
    } else {
      setStatus("Вставьте скриншот кадра (Ctrl+V), выберите файл или нажмите «Взять кадр из видео».");
    }
  }, [open, source, projectId, initialFrameUrl, initialRegion]);

  useEffect(() => {
    if (!open) return;
    const onPaste = (e: ClipboardEvent) => {
      const files = e.clipboardData?.files;
      if (files && files.length > 0) {
        for (let i = 0; i < files.length; i += 1) {
          const f = files[i];
          if (f && f.type.startsWith("image/")) {
            e.preventDefault();
            loadImageFile(f, "Ctrl+V");
            return;
          }
        }
      }
      const items = e.clipboardData?.items;
      if (!items) return;
      for (let i = 0; i < items.length; i += 1) {
        const it = items[i];
        if (it.type.startsWith("image/")) {
          const f = it.getAsFile();
          if (f) {
            e.preventDefault();
            loadImageFile(f, "Ctrl+V");
            return;
          }
        }
      }
    };
    window.addEventListener("paste", onPaste, { capture: true });
    return () => window.removeEventListener("paste", onPaste, { capture: true });
  }, [open]);

  const handlePasteFromClipboard = async () => {
    setError("");
    if (!navigator.clipboard || typeof navigator.clipboard.read !== "function") {
      setError("Нажмите Ctrl+V на клавиатуре или выберите файл скриншота вручную.");
      return;
    }
    try {
      const items = await navigator.clipboard.read();
      for (const item of items) {
        const imgType = item.types.find((t) => t.startsWith("image/"));
        if (imgType) {
          const blob = await item.getType(imgType);
          const ext = imgType.split("/")[1] || "png";
          const file = new File([blob], `clipboard.${ext}`, { type: imgType });
          loadImageFile(file, "буфер обмена");
          return;
        }
      }
      setError("В буфере обмена нет изображения. Сделайте скриншот (Win+Shift+S) и попробуйте снова.");
    } catch {
      setError("Не удалось прочитать буфер кнопкой — нажмите Ctrl+V на клавиатуре или выберите файл.");
    }
  };

  if (!open) return null;

  const isUrlSource = /^https?:\/\//i.test(source.trim());

  const relPoint = (clientX: number, clientY: number) => {
    const el = boxRef.current;
    if (!el) return { x: 0, y: 0 };
    const r = el.getBoundingClientRect();
    const x = Math.max(0, Math.min(1, (clientX - r.left) / Math.max(1, r.width)));
    const y = Math.max(0, Math.min(1, (clientY - r.top) / Math.max(1, r.height)));
    return { x, y };
  };

  const handlePointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!frameUrl || loading) return;
    e.preventDefault();
    e.currentTarget.setPointerCapture(e.pointerId);
    const pt = relPoint(e.clientX, e.clientY);
    dragModeRef.current = { kind: "draw", ox: pt.x, oy: pt.y };
    setRegion([pt.x, pt.y, 0.02, 0.02]);
  };

  const handleBoxPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!frameUrl || loading) return;
    e.stopPropagation();
    e.preventDefault();
    boxRef.current?.setPointerCapture(e.pointerId);
    const pt = relPoint(e.clientX, e.clientY);
    dragModeRef.current = { kind: "move", sx: pt.x, sy: pt.y, orig: [...region] as [number, number, number, number] };
  };

  const handleResizePointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!frameUrl || loading) return;
    e.stopPropagation();
    e.preventDefault();
    boxRef.current?.setPointerCapture(e.pointerId);
    dragModeRef.current = { kind: "resize", ox: region[0], oy: region[1] };
  };

  const handlePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const mode = dragModeRef.current;
    if (!mode) return;
    const pt = relPoint(e.clientX, e.clientY);
    if (mode.kind === "draw") {
      const x0 = Math.min(mode.ox, pt.x);
      const y0 = Math.min(mode.oy, pt.y);
      const x1 = Math.max(mode.ox, pt.x);
      const y1 = Math.max(mode.oy, pt.y);
      setRegion([
        Number(x0.toFixed(4)),
        Number(y0.toFixed(4)),
        Number(Math.max(0.02, x1 - x0).toFixed(4)),
        Number(Math.max(0.02, y1 - y0).toFixed(4)),
      ]);
    } else if (mode.kind === "move") {
      const dx = pt.x - mode.sx;
      const dy = pt.y - mode.sy;
      const [ox, oy, ow, oh] = mode.orig;
      const nx = Math.max(0, Math.min(1 - ow, ox + dx));
      const ny = Math.max(0, Math.min(1 - oh, oy + dy));
      setRegion([Number(nx.toFixed(4)), Number(ny.toFixed(4)), ow, oh]);
    } else if (mode.kind === "resize") {
      const nw = Math.max(0.05, Math.min(1 - mode.ox, pt.x - mode.ox));
      const nh = Math.max(0.05, Math.min(1 - mode.oy, pt.y - mode.oy));
      setRegion([mode.ox, mode.oy, Number(nw.toFixed(4)), Number(nh.toFixed(4))]);
    }
  };

  const handlePointerUp = () => {
    const mode = dragModeRef.current;
    if (!mode) return;
    dragModeRef.current = null;
    if (mode.kind === "draw") {
      setRegion(([cx, cy, cw, ch]) => {
        if (cw < 0.04 || ch < 0.04) {
          const w = 0.28;
          const h = 0.32;
          const nx = Math.max(0, Math.min(1 - w, cx - w / 2));
          const ny = Math.max(0, Math.min(1 - h, cy - h / 2));
          return [Number(nx.toFixed(4)), Number(ny.toFixed(4)), w, h];
        }
        return [cx, cy, cw, ch];
      });
    }
    setStatus("Область вебки выделена. Нажмите «Применить вебку».");
  };

  const handleFetchFromSource = async (timeSec?: number) => {
    if (!source.trim()) return;
    setLoading(true);
    setError("");
    setYtNeedAuth(false);
    setAspectWarning("");
    setStatus(timeSec != null ? `Получаю кадр на ${Math.round(timeSec / 60)}-й мин…` : "Получаю стоп-кадр по ссылке…");
    try {
      const res = await api.grabWebcamFrame(source.trim(), timeSec, projectId);
      revokeObjectUrl();
      setFrameUrl(`${res.frame_url}?t=${Date.now()}`);
      setStatus("Кадр готов. Обведите вебку мышью или нажмите «Авто-вебка».");
    } catch (e) {
      setYtNeedAuth(isYoutubeAuthError(e));
      setError((e as Error).message);
      setStatus("");
    } finally {
      setLoading(false);
    }
  };

  const handleNextFrame = async () => {
    if (!source.trim()) return;
    const nextT = baseTime == null ? 300 : baseTime + 300;
    setBaseTime(nextT);
    await handleFetchFromSource(nextT);
  };

  const handleYoutubeLoginAndRetry = async () => {
    setYtAuthLoading(true);
    setError("");
    setStatus("Открываем окно входа в YouTube…");
    try {
      const loginRes = await api.youtubeLogin();
      if (!loginRes.logged_in) {
        setYtNeedAuth(true);
        setError(loginRes.error || "Вход в YouTube не завершён — авторизуйтесь в открытом окне перед закрытием.");
        setStatus("");
        return;
      }
      onYoutubeLoggedIn?.();
      setYtNeedAuth(false);
      await handleFetchFromSource(baseTime ?? undefined);
    } catch (e) {
      setYtNeedAuth(isYoutubeAuthError(e));
      setError((e as Error).message);
      setStatus("");
    } finally {
      setYtAuthLoading(false);
    }
  };

  const handleAutoDetect = async () => {
    if (!source.trim()) return;
    setLoading(true);
    setError("");
    setYtNeedAuth(false);
    setStatus("Ищу вебку на кадрах (OpenCV)…");
    try {
      const res = await api.autoDetectWebcam(source.trim(), baseTime ?? undefined, projectId);
      if (res.frame_url) {
        revokeObjectUrl();
        setFrameUrl(`${res.frame_url}?t=${Date.now()}`);
      }
      if (res.found && res.bbox) {
        setRegion(res.bbox);
        setStatus(`Вебка найдена (OpenCV): ${res.bbox.map((v) => v.toFixed(2)).join(", ")}`);
      } else {
        setStatus("Не найдена автоматически — загрузите скриншот (Ctrl+V) или обведите мышью.");
      }
    } catch (e) {
      setYtNeedAuth(isYoutubeAuthError(e));
      setError((e as Error).message);
      setStatus("");
    } finally {
      setLoading(false);
    }
  };

  const handleApplyClick = () => {
    const persistedUrl = frameUrl && frameUrl.startsWith("blob:") ? null : frameUrl;
    onApply(region, persistedUrl);
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4">
      <div className="w-full max-w-4xl rounded-2xl border border-[#2A3045] bg-[#111113] shadow-2xl flex flex-col overflow-hidden">
        {/* Header */}
        <div className="px-4 py-3 border-b border-white/[0.07] flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Crosshair className="w-4 h-4 text-[#F4F4F5]" />
            <span className="text-sm font-semibold text-white">Выделить вебку на кадре</span>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="p-1 rounded-lg text-slate-400 hover:text-white hover:bg-[#1E2333] transition"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Toolbar */}
        <div className="px-4 py-2.5 border-b border-white/[0.07] bg-[#10131C] flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <input
              ref={fileInputRef}
              type="file"
              accept="image/png,image/jpeg,image/webp"
              className="hidden"
              onChange={(e) => {
                const f = e.target.files?.[0];
                if (f) loadImageFile(f, "файл");
                e.target.value = "";
              }}
            />
            <button
              type="button"
              disabled={loading}
              onClick={() => fileInputRef.current?.click()}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] disabled:opacity-50 transition"
            >
              <ImageUp className="w-3.5 h-3.5" />
              Загрузить скриншот
            </button>
            <button
              type="button"
              disabled={loading}
              onClick={() => void handlePasteFromClipboard()}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-[#1B1F2E] hover:bg-[#242A3E] border border-[#2B3248] disabled:opacity-50 text-slate-200 transition"
            >
              <ClipboardPaste className="w-3.5 h-3.5" />
              Вставить из буфера (Ctrl+V)
            </button>
            {source.trim() && (
              <>
                <button
                  type="button"
                  disabled={loading}
                  onClick={() => void handleFetchFromSource(baseTime ?? undefined)}
                  className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-[#1B1F2E] hover:bg-[#242A3E] border border-[#2B3248] disabled:opacity-50 text-slate-200 transition"
                >
                  {loading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Link2 className="w-3.5 h-3.5" />}
                  {isUrlSource ? "Взять кадр по ссылке" : "Взять кадр из видео"}
                </button>
                <button
                  type="button"
                  disabled={loading}
                  onClick={handleAutoDetect}
                  className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-[#1B1F2E] hover:bg-[#242A3E] border border-[#2B3248] disabled:opacity-50 text-slate-200 transition"
                >
                  <Wand2 className="w-3.5 h-3.5" />
                  Авто-вебка
                </button>
                {frameUrl && !frameUrl.startsWith("blob:") && (
                  <button
                    type="button"
                    disabled={loading}
                    onClick={handleNextFrame}
                    className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-[#1B1F2E] hover:bg-[#242A3E] border border-[#2B3248] disabled:opacity-50 text-slate-200 transition"
                  >
                    <SkipForward className="w-3.5 h-3.5" />
                    Другой кадр (+5 мин)
                  </button>
                )}
              </>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-1">
            {CORNER_PRESETS.map((p) => (
              <button
                key={p.label}
                type="button"
                onClick={() => {
                  setError("");
                  setYtNeedAuth(false);
                  setRegion(p.region);
                  setStatus(`Выбран угол: ${p.label}`);
                }}
                className="px-2 py-1 rounded-md text-[11px] bg-[#161A26] hover:bg-[#212638] border border-[#262C40] text-slate-300 transition"
              >
                {p.label}
              </button>
            ))}
          </div>
        </div>

        {/* Interactive Frame / Screenshot Dropzone */}
        <div
          onDragOver={(e) => {
            e.preventDefault();
            setDropActive(true);
          }}
          onDragLeave={() => setDropActive(false)}
          onDrop={(e) => {
            e.preventDefault();
            setDropActive(false);
            const f = e.dataTransfer.files?.[0];
            if (f) loadImageFile(f, "перетаскивание");
          }}
          className={`p-4 bg-[#0B0D12] flex flex-col items-center justify-center min-h-[340px] transition ${
            dropActive ? "ring-2 ring-inset ring-white/30 bg-[#141720]" : ""
          }`}
        >
          {frameUrl ? (
            <div
              ref={boxRef}
              onPointerDown={handlePointerDown}
              onPointerMove={handlePointerMove}
              onPointerUp={handlePointerUp}
              className="relative inline-block max-w-full max-h-[58vh] select-none cursor-crosshair rounded-lg overflow-hidden border border-[#2A3045]"
            >
              <img
                src={frameUrl}
                alt="Стоп-кадр видео"
                draggable={false}
                onLoad={(e) => {
                  const im = e.currentTarget;
                  if (im.naturalWidth > 0 && im.naturalHeight > 0) {
                    const ratio = im.naturalWidth / im.naturalHeight;
                    if (ratio < 1.55 || ratio > 1.95) {
                      setAspectWarning(
                        "Скриншот не 16:9 — убедитесь, что захватили весь кадр целиком, иначе рамка вебки может сместиться"
                      );
                    } else {
                      setAspectWarning("");
                    }
                  }
                }}
                className="block max-w-full max-h-[58vh] w-auto h-auto pointer-events-none"
              />
              {/* Selected Webcam Box (movable + resizable) */}
              <div
                onPointerDown={handleBoxPointerDown}
                className="absolute border-2 border-[#FAFAFA] bg-white/10 shadow-[0_0_0_9999px_rgba(0,0,0,0.45)] cursor-move"
                style={{
                  left: `${region[0] * 100}%`,
                  top: `${region[1] * 100}%`,
                  width: `${region[2] * 100}%`,
                  height: `${region[3] * 100}%`,
                }}
              >
                <span className="pointer-events-none absolute -top-5 left-0 px-1.5 py-0.5 rounded bg-[#FAFAFA] text-[#09090B] text-[10px] font-bold whitespace-nowrap">
                  Вебка ({Math.round(region[2] * 100)}%×{Math.round(region[3] * 100)}%)
                </span>
                <div
                  onPointerDown={handleResizePointerDown}
                  title="Изменить размер"
                  className="absolute -bottom-1.5 -right-1.5 w-3.5 h-3.5 rounded-sm bg-[#FAFAFA] border border-[#09090B] cursor-nwse-resize"
                />
              </div>
            </div>
          ) : (
            <div className="flex flex-col items-center gap-3 text-slate-300 text-xs py-8 max-w-lg text-center">
              {loading || ytAuthLoading ? (
                <>
                  <Loader2 className="w-6 h-6 animate-spin text-[#F4F4F5]" />
                  <span>{status || "Захватываю кадр…"}</span>
                </>
              ) : ytNeedAuth || isYoutubeAuthError(error) ? (
                <div className="rounded-xl border border-white/[0.12] bg-[#18181B] p-4 space-y-3 text-left">
                  <div className="text-xs font-medium text-[#D4D4D8] leading-relaxed">
                    YouTube запросил проверку на бота. Войдите один раз — либо просто вставьте скриншот кадра через Ctrl+V.
                  </div>
                  <button
                    type="button"
                    disabled={ytAuthLoading}
                    onClick={handleYoutubeLoginAndRetry}
                    className="w-full py-2.5 px-4 rounded-xl bg-[#FAFAFA] hover:bg-[#E4E4E7] disabled:opacity-50 text-[#09090B] font-semibold text-xs flex items-center justify-center gap-2 transition"
                  >
                    {ytAuthLoading ? <Loader2 className="w-4 h-4 animate-spin" /> : <KeyRound className="w-4 h-4" />}
                    {ytAuthLoading ? "Открываем окно входа…" : "Войти в YouTube"}
                  </button>
                  {error && <div className="text-[11px] text-[#E57373]">{error}</div>}
                </div>
              ) : (
                <div className="w-full rounded-xl border border-dashed border-white/[0.14] bg-[#111113] p-6 space-y-3">
                  <ClipboardPaste className="w-7 h-7 mx-auto text-[#A1A1AA]" />
                  <div className="text-xs font-medium text-[#F4F4F5]">
                    Сделайте скриншот всего кадра 16:9 (Win+Shift+S) и нажмите Ctrl+V, либо выберите файл
                  </div>
                  <div className="text-[11px] text-[#71717A]">
                    Также можно перетащить PNG/JPG сюда, выбрать быстрый угол сверху или нажать «Взять кадр по ссылке».
                  </div>
                  <div className="pt-1 flex justify-center gap-2">
                    <button
                      type="button"
                      onClick={() => fileInputRef.current?.click()}
                      className="px-3.5 py-1.5 rounded-lg bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-xs font-semibold inline-flex items-center gap-1.5"
                    >
                      <ImageUp className="w-3.5 h-3.5" />
                      Выбрать файл
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}

          {aspectWarning && (
            <div className="mt-2.5 w-full rounded-lg border border-white/[0.12] bg-[#18181B] px-3 py-1.5 text-[11px] text-[#D4D4D8]">
              {aspectWarning}
            </div>
          )}

          <div className="mt-3 w-full flex flex-wrap items-center justify-between gap-2 text-xs">
            <span className={error ? "text-[#E57373]" : "text-slate-300"}>
              {error || status || "Зажмите левую кнопку мыши и растяните рамку вокруг вебки."}
            </span>
            <span className="font-mono text-[11px] text-slate-400">
              x={region[0].toFixed(2)} y={region[1].toFixed(2)} w={region[2].toFixed(2)} h={region[3].toFixed(2)}
            </span>
          </div>
        </div>

        {/* Footer */}
        <div className="px-4 py-3 border-t border-white/[0.07] bg-[#111113] flex items-center justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            className="px-3.5 py-1.5 rounded-lg text-xs font-medium bg-[#1A1E2B] hover:bg-[#23283A] border border-[#2B3248] text-slate-300 transition"
          >
            Отмена
          </button>
          <button
            type="button"
            disabled={loading}
            onClick={handleApplyClick}
            className="flex items-center gap-1.5 px-4 py-1.5 rounded-lg text-xs font-semibold bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] disabled:opacity-40 transition"
          >
            <Check className="w-3.5 h-3.5" />
            Применить вебку
          </button>
        </div>
      </div>
    </div>
  );
};
