import { useDialog } from "../hooks/useDialog";
import React, { useEffect, useState } from "react";
import { CheckCircle2, Cpu, FolderUp, HardDrive, Loader2, Rocket } from "lucide-react";
import { api, nativePickFolder } from "../api";
import type { HealthInfo, StorageDriveInfo } from "../types";

interface Props {
  open: boolean;
  health: HealthInfo | null;
  onDefer: () => void;
  onCompleted: () => Promise<void> | void;
}

export const OnboardingModal: React.FC<Props> = ({ open, health, onCompleted, onDefer }) => {
  const [drives, setDrives] = useState<StorageDriveInfo[]>([]);
  const [storageRoot, setStorageRoot] = useState("");
  const [loadingDrives, setLoadingDrives] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!open) return;
    setLoadingDrives(true);
    setError("");
    api
      .getOnboardingDrives()
      .then((res) => {
        const list = res.drives || [];
        setDrives(list);
        const rec = list.find((d) => d.recommended) || list[0];
        if (rec) {
          setStorageRoot(rec.suggested_path);
        } else if (health?.storage_root) {
          setStorageRoot(health.storage_root);
        }
      })
      .catch((e) => setError((e as Error).message))
      .finally(() => setLoadingDrives(false));
  }, [open, health?.storage_root]);

  const dialogRef = useDialog(open, () => { if (!saving) onDefer(); });
  if (!open) return null;

  const hw = health?.hardware;

  const handleConfirm = async () => {
    setSaving(true);
    setError("");
    try {
      await api.completeOnboarding(storageRoot.trim());
      await onCompleted();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/80 flex items-center justify-center p-4">
      <div ref={dialogRef} role="dialog" aria-modal="true" aria-label="Первоначальная настройка" className="w-full max-w-2xl max-h-[calc(var(--ui-vh)-24px)] rounded-2xl border border-line-strong bg-bg1 shadow-none overflow-hidden flex flex-col modal-surface">
        <div className="modal-compact-head px-5 py-4 border-b border-line flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <HardDrive className="w-5 h-5 text-text" />
            <div>
              <h2 className="text-sm font-semibold text-text">
                Добро пожаловать в boCut Studio{health?.app_version ? ` v${health.app_version}` : ""}
              </h2>
              <p className="text-[13px] text-text2">
                Выберите диск и папку для видео, временных файлов и кэша Whisper (чтобы не забивать диск C:)
              </p>
            </div>
          </div>
        </div>

        <div className="flex-1 min-h-0 p-5 pb-8 space-y-4 overflow-y-auto">
          {/* Detected Hardware card */}
          {hw && (
            <div className="rounded-xl bg-bg0 border border-line p-3.5 space-y-1.5">
              <div className="flex items-center justify-between text-[13px]">
                <span className="font-semibold text-text flex items-center gap-1.5">
                  <Cpu className="w-4 h-4 text-text2" />
                  Обнаруженное железо ПК
                </span>
                <span className="text-[13px] font-medium text-text2">
                  {hw.plan?.summary || health?.encoder_badge}
                </span>
              </div>
              <div className="grid grid-cols-1 md:grid-cols-3 gap-2 text-[13px] text-text2 pt-1">
                <div className="truncate" title={hw.cpu_name}>
                  <span className="text-text3">CPU:</span> {hw.cpu_name} ({hw.cpu_logical_cores} пот.)
                </div>
                <div>
                  <span className="text-text3">RAM:</span> {hw.ram_available_gb} / {hw.ram_total_gb} ГБ
                </div>
                <div className="truncate" title={hw.gpu_name}>
                  <span className="text-text3">GPU:</span>{" "}
                  {hw.gpu_name ? `${hw.gpu_name} (${hw.gpu_vram_total_gb} ГБ)` : "Встроенная / CPU"}
                </div>
              </div>
            </div>
          )}

          {/* Drives list */}
          <div className="space-y-2">
            <div className="text-[13px] font-medium text-text2">
              Доступные диски
            </div>
            {loadingDrives ? (
              <div className="text-[13px] text-text2 flex items-center gap-2 py-2">
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
                Определяем свободное место…
              </div>
            ) : (
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                {drives.map((d) => {
                  const selected =
                    storageRoot.trim().toLowerCase() === d.suggested_path.toLowerCase();
                  return (
                    <button
                      key={d.drive}
                      type="button"
                      onClick={() => setStorageRoot(d.suggested_path)}
                      className={`p-3 rounded-xl border text-left transition ${
 selected
 ? "bg-card border-line-strong text-text"
 : "bg-bg0 border-line text-text2 hover:border-line-strong"
 }`}
                    >
                      <div className="flex items-center justify-between text-[13px] font-semibold">
                        <span>
                          Диск {d.drive}
                          {d.is_system ? " (Система)" : ""}
                        </span>
                        <div className="flex items-center gap-1.5">
                          {d.recommended && (
                            <span className="px-1.5 py-0.5 rounded bg-card text-text2 text-[12.5px]">
                              Рекомендуем
                            </span>
                          )}
                          {selected && <CheckCircle2 className="w-3.5 h-3.5 text-text" />}
                        </div>
                      </div>
                      <div className="text-[13px] text-text2 mt-1">
                        Свободно <strong className="text-text">{d.free_gb} ГБ</strong> из {d.total_gb} ГБ
                      </div>
                      <div className="text-[12.5px] text-text3 mt-0.5 truncate font-mono">
                        {d.suggested_path}
                      </div>
                    </button>
                  );
                })}
              </div>
            )}
          </div>

          {/* Custom path */}
          <div className="space-y-1.5">
            <label className="text-[13px] font-medium text-text2 block">
              Папка для данных и клипов (`STORAGE_ROOT`)
            </label>
            <div className="flex gap-2">
              <input
                type="text"
                value={storageRoot}
                onChange={(e) => setStorageRoot(e.target.value)}
                placeholder="Например, D:\boCut_data"
                className="flex-1 px-3 py-2 rounded-xl bg-bg0 border border-line focus:border-accent text-[13px] text-text outline-none font-mono"
              />
              <button
                type="button"
                onClick={async () => {
                  const chosen = await nativePickFolder();
                  if (chosen) setStorageRoot(chosen);
                }}
                className="px-3 py-2 rounded-xl bg-card hover:bg-raised border border-line-strong text-[13px] text-text flex items-center gap-1.5"
              >
                <FolderUp className="w-3.5 h-3.5" />
                Обзор…
              </button>
            </div>
            <p className="text-[13px] text-text3">
              Все настройки позже можно изменить во вкладке «Настройки».
            </p>
          </div>

          {error && (
            <div className="text-[13px] text-danger bg-card border border-line rounded-lg px-3 py-2">
              {error}
            </div>
          )}
        </div>

        <div className="px-5 py-3.5 border-t border-line bg-bg1 flex items-center justify-end gap-2">
          <button type="button" disabled={saving} onClick={onDefer} className="px-3 py-2 text-sm text-text2 hover:text-text">
            Настроить позже
          </button>
          <button
            type="button"
            disabled={saving || !storageRoot.trim()}
            onClick={handleConfirm}
            className="flex items-center gap-1.5 px-5 py-2 rounded-xl text-[13px] font-semibold bg-cta hover:bg-cta-hover text-cta-ink font-medium transition disabled:opacity-50"
          >
            {saving ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
            ) : (
              <Rocket className="w-3.5 h-3.5" />
            )}
            Сохранить и начать работу
          </button>
        </div>
      </div>
    </div>
  );
};
