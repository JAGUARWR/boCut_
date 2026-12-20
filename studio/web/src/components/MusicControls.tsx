import React, { useEffect, useState } from "react";
import { Loader2, Music, Trash2, Upload } from "lucide-react";
import { api } from "../api";
import type { MusicTrack, StudioConfig } from "../types";
import { safeNum } from "../utils/configNorm";

const MAX_MUSIC_DURATION_HINT =
  "С музыкой длительность клипа автоматически ограничена до 59 сек, чтобы YouTube не блокировал ролик за авторские права";

interface Props {
  value: Partial<StudioConfig>;
  fallback: Partial<StudioConfig>;
  music?: MusicTrack[];
  onChange: (patch: Partial<StudioConfig>) => void;
  onMusicUpdated?: (items: MusicTrack[]) => void;
  compact?: boolean;
  disabled?: boolean;
  onError?: (message: string) => void;
}

export const MusicControls: React.FC<Props> = ({
  value,
  fallback,
  music,
  onChange,
  onMusicUpdated,
  compact = false,
  disabled = false,
  onError,
}) => {
  const [tracks, setTracks] = useState<MusicTrack[]>(() => (Array.isArray(music) ? music : []));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (Array.isArray(music)) setTracks(music);
  }, [music]);

  useEffect(() => {
    if (Array.isArray(music)) return;
    let cancelled = false;
    api
      .listMusic()
      .then((res) => {
        if (cancelled) return;
        const items = Array.isArray(res.music) ? res.music : Array.isArray(res.items) ? res.items : [];
        setTracks(items);
      })
      .catch(() => {
        /* список треков опционален при недоступном API */
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const rawMusic = value.music_file !== undefined ? value.music_file : fallback.music_file;
  const musicFile = rawMusic ? String(rawMusic) : "";
  const volume = Math.max(0.05, Math.min(1, safeNum(value.music_volume ?? fallback.music_volume, 0.25)));
  const volumePct = Math.round(volume * 100);
  const fadeOut =
    value.music_fade_out !== undefined
      ? value.music_fade_out !== false
      : fallback.music_fade_out !== false;

  const report = (message: string) => {
    setError(message);
    onError?.(message);
  };

  const handleUpload = async (file: File) => {
    setBusy(true);
    setError("");
    try {
      const res = await api.uploadMusic(file);
      const items = Array.isArray(res.music) ? res.music : [];
      setTracks(items);
      onMusicUpdated?.(items);
      if (res.uploaded?.name) onChange({ music_file: res.uploaded.name });
    } catch (e) {
      report(e instanceof Error ? e.message : "Не удалось загрузить трек");
    } finally {
      setBusy(false);
    }
  };

  const handleDelete = async () => {
    if (!musicFile) return;
    if (!window.confirm(`Удалить трек «${musicFile}» из папки музыки?`)) return;
    setBusy(true);
    setError("");
    try {
      const res = await api.deleteMusic(musicFile);
      const items = Array.isArray(res.music) ? res.music : [];
      setTracks(items);
      onMusicUpdated?.(items);
      onChange({ music_file: null });
    } catch (e) {
      report(e instanceof Error ? e.message : "Не удалось удалить трек");
    } finally {
      setBusy(false);
    }
  };

  const trackList = musicFile && !tracks.some((t) => t.name === musicFile)
    ? [{ name: musicFile, size: 0 }, ...tracks]
    : tracks;

  return (
    <div
      className={`rounded-xl bg-[#09090B] border border-white/[0.07] ${
        compact ? "p-2.5 space-y-2" : "p-3 space-y-2.5"
      }`}
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 min-w-0">
          <Music className="w-3.5 h-3.5 text-[#A1A1AA] shrink-0" />
          <span className="text-[13px] font-medium text-[#F4F4F5] truncate">Фоновая музыка</span>
        </div>
        <label
          className={`px-2.5 py-1 rounded-lg bg-[#18181B] hover:bg-[#222226] border border-white/[0.07] text-[12.5px] text-[#F4F4F5] inline-flex items-center gap-1.5 shrink-0 transition-colors ${
            disabled || busy ? "opacity-50 pointer-events-none" : "cursor-pointer"
          }`}
          title="Загрузить MP3, WAV, M4A, AAC, OGG или FLAC"
        >
          {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Upload className="w-3.5 h-3.5" />}
          Загрузить
          <input
            type="file"
            accept=".mp3,.wav,.m4a,.aac,.ogg,.flac,audio/*"
            className="hidden"
            disabled={disabled || busy}
            onChange={(e) => {
              const el = e.currentTarget;
              const file = el.files?.[0];
              el.value = "";
              if (file) void handleUpload(file);
            }}
          />
        </label>
      </div>

      <div className="flex items-center gap-1.5">
        <select
          aria-label="Фоновая музыка"
          value={musicFile}
          disabled={disabled || busy}
          onChange={(e) => onChange({ music_file: e.target.value || null })}
          className="min-w-0 flex-1 bg-[#111113] border border-white/[0.07] rounded-lg px-2.5 py-1.5 text-[13px] text-[#F4F4F5] disabled:opacity-50"
        >
          <option value="">Без музыки</option>
          {trackList.map((t) => (
            <option key={t.name} value={t.name}>
              {t.name}{t.duration && t.duration > 0 ? ` · ${t.duration.toFixed(1)} с` : ""}
            </option>
          ))}
        </select>
        <button
          type="button"
          disabled={disabled || busy || !musicFile}
          onClick={() => void handleDelete()}
          title="Удалить выбранный трек"
          aria-label="Удалить выбранный трек"
          className="p-1.5 rounded-lg bg-[#18181B] hover:bg-[#2A1D21] border border-white/[0.07] text-[#E57373] disabled:opacity-35 disabled:pointer-events-none transition-colors"
        >
          <Trash2 className="w-3.5 h-3.5" />
        </button>
      </div>

      <div>
        <div className="flex items-center justify-between text-[12.5px] text-[#A1A1AA] mb-1">
          <span>Громкость музыки</span>
          <span className="tabular-nums text-[#F3F4F6]">{volumePct}%</span>
        </div>
        <input
          type="range"
          aria-label="Громкость фоновой музыки"
          min={5}
          max={100}
          step={1}
          value={volumePct}
          disabled={disabled}
          onChange={(e) => onChange({ music_volume: Number(e.target.value) / 100 })}
          className="w-full accent-[#F4F4F5]"
        />
      </div>

      {musicFile && (
        <>
          <label className="flex items-center gap-2 text-[12.5px] text-slate-300 cursor-pointer">
            <input
              type="checkbox"
              checked={fadeOut}
              disabled={disabled}
              onChange={(e) => onChange({ music_fade_out: e.target.checked })}
              className="rounded accent-[#F4F4F5]"
            />
            Плавное затухание в конце клипа
          </label>
          <div
            role="note"
            className="rounded-lg border border-amber-300/20 bg-amber-300/[0.06] px-2.5 py-1.5 text-[12px] leading-snug text-[#FBBF24]"
          >
            {MAX_MUSIC_DURATION_HINT}
          </div>
        </>
      )}

      {error && (
        <div role="alert" className="text-[12px] text-[#E57373] leading-snug break-words">
          {error}
        </div>
      )}
    </div>
  );
};
