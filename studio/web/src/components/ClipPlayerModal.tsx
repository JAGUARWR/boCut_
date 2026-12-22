import { useDialog } from "../hooks/useDialog";
import React, { useEffect, useMemo, useRef } from "react";
import {
  ChevronLeft,
  ChevronRight,
  Clock,
  FolderOpen,
  Pencil,
  Send,
  X,
} from "lucide-react";
import type { Clip } from "../types";

interface Props {
  clips: Clip[];
  clipId: string | null;
  onSelectClipId: (id: string) => void;
  onClose: () => void;
  onEditClip: (clip: Clip) => void;
  onRevealClip: (clip: Clip) => void;
  onOpenSendToBot?: (clip: Clip) => void;
}

function fmtSec(sec: number): string {
  const s = Math.max(0, Math.round(sec));
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return `${String(m).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
}

export const ClipPlayerModal: React.FC<Props> = ({
  clips,
  clipId,
  onSelectClipId,
  onClose,
  onEditClip,
  onRevealClip,
  onOpenSendToBot,
}) => {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const readyClips = useMemo(
    () => clips.filter((c) => c.status === "ready"),
    [clips]
  );
  const idx = readyClips.findIndex((c) => c.id === clipId);
  const clip = idx >= 0 ? readyClips[idx] : null;

  useEffect(() => {
    if (!clip) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented) return;
      if (e.key === "ArrowLeft" && idx > 0) {
        e.preventDefault();
        onSelectClipId(readyClips[idx - 1].id);
      } else if (e.key === "ArrowRight" && idx < readyClips.length - 1) {
        e.preventDefault();
        onSelectClipId(readyClips[idx + 1].id);
      } else if (e.key === " " && document.activeElement?.tagName !== "BUTTON") {
        e.preventDefault();
        const v = videoRef.current;
        if (v) {
          if (v.paused) void v.play();
          else v.pause();
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [clip, idx, readyClips, onSelectClipId, onClose]);

  const dialogRef = useDialog(Boolean(clip), onClose);
  if (!clip) return null;

  const videoSrc = `/api/media/clip/${clip.id}?v=${encodeURIComponent(clip.updated_at || clip.mp4_path || "")}`;

  return (
    <div
      className="fixed inset-0 z-50 bg-black/85 flex items-center justify-center p-4"
      onClick={onClose}
    >
      <div ref={dialogRef} role="dialog" aria-modal="true" aria-label="Просмотр клипа"
        onClick={(e) => e.stopPropagation()}
        className="w-full max-w-4xl max-h-[calc(var(--ui-vh)-32px)] rounded-2xl bg-[#111113] border border-white/[0.08] flex flex-col overflow-hidden"
      >
        {/* Header */}
        <div className="px-5 py-3 border-b border-white/[0.07] flex items-center justify-between gap-3">
          <div className="min-w-0 flex items-center gap-3">
            <span className="text-[13px] text-[#A1A1AA] tabular-nums shrink-0">
              {idx + 1} / {readyClips.length}
            </span>
            <h3 className="text-sm font-medium text-[#F4F4F5] truncate">
              {clip.title || `Клип #${clip.index_num + 1}`}
            </h3>
          </div>
          <div className="flex items-center gap-1.5 shrink-0">
            <button
              type="button"
              disabled={idx <= 0}
              onClick={() => idx > 0 && onSelectClipId(readyClips[idx - 1].id)}
              className="px-2.5 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.07] text-[13px] text-[#F4F4F5] disabled:opacity-35 inline-flex items-center gap-1 transition-colors"
              title="Предыдущий клип (←)"
            >
              <ChevronLeft className="w-3.5 h-3.5" />
              Предыдущий
            </button>
            <button
              type="button"
              disabled={idx >= readyClips.length - 1}
              onClick={() => idx < readyClips.length - 1 && onSelectClipId(readyClips[idx + 1].id)}
              className="px-2.5 py-1.5 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.07] text-[13px] text-[#F4F4F5] disabled:opacity-35 inline-flex items-center gap-1 transition-colors"
              title="Следующий клип (→)"
            >
              Следующий
              <ChevronRight className="w-3.5 h-3.5" />
            </button>
            <button
              type="button"
              onClick={onClose}
              className="p-1.5 rounded-lg text-[#A1A1AA] hover:text-[#F4F4F5] hover:bg-[#222226] transition-colors"
              title="Закрыть (Esc)"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* Body: 9:16 Video + Sidebar actions */}
        <div className="flex-1 min-h-0 grid grid-cols-1 md:grid-cols-[1fr_260px] overflow-hidden">
          <div className="bg-[#09090B] flex items-center justify-center p-4 min-h-0">
            <video
              key={videoSrc}
              ref={videoRef}
              src={videoSrc}
              controls
              autoPlay
              playsInline
              className="max-h-[calc(var(--ui-vh)-144px)] max-w-full aspect-[9/16] rounded-xl bg-black border border-white/[0.08] object-contain"
            />
          </div>

          <div className="min-h-0 overflow-y-auto p-5 border-t md:border-t-0 md:border-l border-white/[0.07] flex flex-col justify-between gap-4 bg-[#111113]">
            <div className="space-y-4">
              <div>
                <div className="text-[13px] text-[#A1A1AA] mb-1.5">Метаданные</div>
                <div className="rounded-xl bg-[#18181B] border border-white/[0.07] p-3 space-y-2 text-[13px]">
                  <div className="flex items-center justify-between text-[#A1A1AA]">
                    <span className="inline-flex items-center gap-1.5">
                      <Clock className="w-3.5 h-3.5" />
                      Длительность
                    </span>
                    <span className="text-[#F4F4F5] tabular-nums font-medium">
                      {Number.isFinite(Number(clip.duration_sec)) ? Number(clip.duration_sec).toFixed(1) : "0.0"} с
                    </span>
                  </div>
                  <div className="flex items-center justify-between text-[#A1A1AA]">
                    <span>Таймкод</span>
                    <span className="text-[#F4F4F5] tabular-nums font-mono text-[13px]">
                      {fmtSec(clip.start_sec)} — {fmtSec(clip.end_sec)}
                    </span>
                  </div>
                </div>
              </div>

              <div className="space-y-2">
                <div className="text-[13px] text-[#A1A1AA]">Быстрые действия</div>
                <button
                  type="button"
                  onClick={() => {
                    onClose();
                    onEditClip(clip);
                  }}
                  className="w-full px-3.5 py-2 rounded-lg bg-[#FAFAFA] hover:bg-[#E4E4E7] text-[#09090B] text-[13px] font-medium inline-flex items-center justify-center gap-2 transition-colors"
                >
                  <Pencil className="w-3.5 h-3.5" />
                  Изменить клип
                </button>
                <button
                  type="button"
                  onClick={() => onRevealClip(clip)}
                  className="w-full px-3.5 py-2 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.07] text-[13px] font-medium text-[#F4F4F5] inline-flex items-center justify-center gap-2 transition-colors"
                >
                  <FolderOpen className="w-3.5 h-3.5" />
                  Показать в папке
                </button>
                {onOpenSendToBot && (
                  <button
                    type="button"
                    onClick={() => {
                      onClose();
                      onOpenSendToBot(clip);
                    }}
                    className="w-full px-3.5 py-2 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.07] text-[13px] font-medium text-[#F4F4F5] inline-flex items-center justify-center gap-2 transition-colors"
                  >
                    <Send className="w-3.5 h-3.5" />
                    Отправить в бота
                  </button>
                )}
              </div>
            </div>

            <div className="text-[13px] text-[#A1A1AA] leading-relaxed">
              Навигация: <span className="text-[#A1A1AA]">←</span> / <span className="text-[#A1A1AA]">→</span> смена клипа, <span className="text-[#A1A1AA]">Пробел</span> пауза, <span className="text-[#A1A1AA]">Esc</span> закрыть.
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
