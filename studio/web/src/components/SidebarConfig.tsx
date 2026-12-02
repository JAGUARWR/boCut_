import React, { useState } from "react";
import {
  ChevronDown,
  ChevronRight,
  Crosshair,
  Film,
  FolderKanban,
  Image as ImageIcon,
  Layers,
  Save,
  Settings,
  Sparkles,
  Trash2,
  Type,
  Wand2,
} from "lucide-react";
import type { AssetsInfo, HealthInfo, Preset, StudioConfig } from "../types";

export type NavTab = "studio" | "projects" | "settings";

interface Props {
  tab: NavTab;
  onTabChange: (t: NavTab) => void;
  config: StudioConfig;
  onChange: (patch: Partial<StudioConfig>) => void;
  assets: AssetsInfo | null;
  presets: Preset[];
  onSavePreset: (name: string) => Promise<void>;
  onApplyPreset: (preset: Preset) => void;
  onDeletePreset: (id: string) => Promise<void>;
  onAutoWebcam: () => Promise<void>;
  onOpenWebcamPicker: () => void;
  webcamFrameUrl: string | null;
  webcamLoading: boolean;
  webcamStatus: string;
  health: HealthInfo | null;
}

function Accordion({
  title,
  icon,
  open,
  onToggle,
  children,
}: {
  title: string;
  icon: React.ReactNode;
  open: boolean;
  onToggle: () => void;
  children: React.ReactNode;
}) {
  return (
    <div className="rounded-xl border border-[#232838] bg-[#151821] overflow-hidden">
      <button
        type="button"
        onClick={onToggle}
        className="w-full flex items-center justify-between px-3 py-2.5 text-xs font-semibold text-slate-200 hover:bg-[#1B1F2B] transition"
      >
        <span className="flex items-center gap-2">
          <span className="text-violet-400">{icon}</span>
          {title}
        </span>
        {open ? <ChevronDown className="w-3.5 h-3.5 text-slate-400" /> : <ChevronRight className="w-3.5 h-3.5 text-slate-400" />}
      </button>
      {open && <div className="px-3 pb-3 pt-1 space-y-2.5 border-t border-[#232838]/70">{children}</div>}
    </div>
  );
}

export const SidebarConfig: React.FC<Props> = ({
  tab,
  onTabChange,
  config,
  onChange,
  assets,
  presets,
  onSavePreset,
  onApplyPreset,
  onDeletePreset,
  onAutoWebcam,
  onOpenWebcamPicker,
  webcamFrameUrl,
  webcamLoading,
  webcamStatus,
  health,
}) => {
  const [openSec, setOpenSec] = useState<string>("crop");
  const [presetName, setPresetName] = useState("");
  const toggle = (k: string) => setOpenSec((prev) => (prev === k ? "" : k));

  const fonts = assets?.fonts || ["Montserrat ExtraBold", "Arial", "Impact", "Segoe UI", "Verdana"];
  const accents = assets?.accents || [
    { name: "Жёлтый", hex: "#FFE24A" },
    { name: "Белый", hex: "#FFFFFF" },
    { name: "Голубой", hex: "#3DC8FF" },
    { name: "Зелёный", hex: "#6BFF8C" },
    { name: "Розовый", hex: "#FF5C8A" },
    { name: "Оранжевый", hex: "#FF8A3D" },
  ];
  const banners = assets?.banners || [];

  return (
    <aside className="w-[310px] shrink-0 border-r border-[#232838] bg-[#11131B] flex flex-col h-full">
      {/* Brand + Nav */}
      <div className="p-3 border-b border-[#232838] space-y-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div className="w-8 h-8 rounded-lg bg-violet-600 flex items-center justify-center font-bold text-sm text-white shadow-lg shadow-violet-950/50">
              ▶
            </div>
            <div>
              <div className="text-sm font-bold tracking-tight text-white leading-none">boCut Studio</div>
              <div className="text-[11px] text-slate-400 mt-0.5">Pro Video Editor 9:16</div>
            </div>
          </div>
          {health && (
            <span
              title={health.hardware?.plan?.summary || health.encoder}
              className={`text-[10px] px-2 py-0.5 rounded-full border font-medium ${
                health.encoder && health.encoder !== "libx264" && health.encoder !== "none"
                  ? "bg-emerald-500/10 text-emerald-400 border-emerald-500/30"
                  : "bg-slate-800 text-slate-300 border-[#232838]"
              }`}
            >
              {health.encoder_badge || (health.nvenc ? "NVENC" : "CPU")}
            </span>
          )}
        </div>

        <nav className="grid grid-cols-3 gap-1 bg-[#0D0F14] p-1 rounded-xl border border-[#232838]">
          {[
            { id: "studio" as const, label: "Студия", icon: <Film className="w-3.5 h-3.5" /> },
            { id: "projects" as const, label: "Проекты", icon: <FolderKanban className="w-3.5 h-3.5" /> },
            { id: "settings" as const, label: "Настройки", icon: <Settings className="w-3.5 h-3.5" /> },
          ].map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => onTabChange(item.id)}
              className={`flex items-center justify-center gap-1.5 py-1.5 rounded-lg text-xs font-medium transition ${
                tab === item.id
                  ? "bg-violet-600 text-white shadow-sm"
                  : "text-slate-400 hover:text-slate-200 hover:bg-[#181C27]"
              }`}
            >
              {item.icon}
              {item.label}
            </button>
          ))}
        </nav>
      </div>

      {/* Studio Accordions */}
      {tab === "studio" ? (
        <div className="flex-1 overflow-y-auto p-3 space-y-2.5">
          <Accordion
            title="Формат кадра 9:16"
            icon={<Layers className="w-3.5 h-3.5" />}
            open={openSec === "crop"}
            onToggle={() => toggle("crop")}
          >
            <div className="grid grid-cols-2 gap-1.5 pt-1">
              {[
                { id: "center" as const, label: "Кроп" },
                { id: "blur" as const, label: "Размытие" },
                { id: "auto" as const, label: "Умный кроп" },
                { id: "split" as const, label: "Сплит-вебка" },
              ].map((m) => (
                <button
                  key={m.id}
                  type="button"
                  onClick={() => onChange({ crop_mode: m.id })}
                  className={`py-1.5 px-2 rounded-lg text-xs font-medium border transition ${
                    config.crop_mode === m.id
                      ? "bg-violet-600/20 border-violet-500 text-violet-200"
                      : "bg-[#0D0F14] border-[#232838] text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {m.label}
                </button>
              ))}
            </div>

            {config.crop_mode === "split" && (
              <div className="space-y-2 pt-1 border-t border-[#232838]/70">
                <div className="grid grid-cols-2 gap-1.5">
                  <button
                    type="button"
                    onClick={() => onChange({ cam_top: true })}
                    className={`py-1 rounded-lg text-[11px] border ${
                      config.cam_top
                        ? "bg-violet-600/20 border-violet-500 text-violet-200"
                        : "bg-[#0D0F14] border-[#232838] text-slate-400"
                    }`}
                  >
                    Вебка сверху
                  </button>
                  <button
                    type="button"
                    onClick={() => onChange({ cam_top: false })}
                    className={`py-1 rounded-lg text-[11px] border ${
                      !config.cam_top
                        ? "bg-violet-600/20 border-violet-500 text-violet-200"
                        : "bg-[#0D0F14] border-[#232838] text-slate-400"
                    }`}
                  >
                    Вебка снизу
                  </button>
                </div>

                <div>
                  <div className="flex justify-between text-[11px] text-slate-400 mb-1">
                    <span>Доля вебки</span>
                    <span className="text-slate-200 font-medium">{config.cam_pct}%</span>
                  </div>
                  <input
                    type="range"
                    min={25}
                    max={50}
                    value={config.cam_pct}
                    onChange={(e) => onChange({ cam_pct: Number(e.target.value) })}
                    className="w-full"
                  />
                </div>

                <div className="grid grid-cols-2 gap-1.5">
                  <button
                    type="button"
                    disabled={webcamLoading}
                    onClick={onOpenWebcamPicker}
                    className="flex items-center justify-center gap-1 py-1.5 px-2 rounded-lg text-[11px] font-medium bg-violet-600 hover:bg-violet-500 disabled:opacity-50 text-white transition"
                    title="Открыть кадр видео и обвести вебку мышью"
                  >
                    <Crosshair className="w-3.5 h-3.5 shrink-0" />
                    На кадре
                  </button>
                  <button
                    type="button"
                    disabled={webcamLoading}
                    onClick={onAutoWebcam}
                    className="flex items-center justify-center gap-1 py-1.5 px-2 rounded-lg text-[11px] font-medium bg-[#1B1F2E] hover:bg-[#242A3E] border border-[#2B3248] disabled:opacity-50 text-slate-200 transition"
                    title="Автоматически найти вебку через OpenCV"
                  >
                    <Wand2 className="w-3.5 h-3.5 shrink-0" />
                    {webcamLoading ? "Поиск…" : "Авто-вебка"}
                  </button>
                </div>

                {webcamFrameUrl && (
                  <button
                    type="button"
                    onClick={onOpenWebcamPicker}
                    className="relative w-full aspect-video rounded-lg overflow-hidden border border-[#2A3045] bg-[#07080C] group block"
                    title="Нажмите, чтобы поправить выделение вебки на кадре"
                  >
                    <img
                      src={webcamFrameUrl}
                      alt="Выбранная область вебки"
                      className="w-full h-full object-cover"
                    />
                    <div
                      className="absolute border-2 border-emerald-400 bg-emerald-400/15"
                      style={{
                        left: `${config.webcam_region[0] * 100}%`,
                        top: `${config.webcam_region[1] * 100}%`,
                        width: `${config.webcam_region[2] * 100}%`,
                        height: `${config.webcam_region[3] * 100}%`,
                      }}
                    />
                    <span className="absolute inset-x-0 bottom-0 py-0.5 bg-black/65 text-[10px] text-slate-200 opacity-0 group-hover:opacity-100 transition">
                      Нажмите, чтобы выделить заново
                    </span>
                  </button>
                )}

                <div className="text-[11px] leading-snug space-y-1">
                  {webcamStatus ? (
                    <p className="text-slate-300">{webcamStatus}</p>
                  ) : config.webcam_locked ? (
                    <p className="text-emerald-400/90">
                      Область: {config.webcam_region.map((v) => v.toFixed(2)).join(", ")}
                    </p>
                  ) : (
                    <p className="text-slate-400">
                      Найдётся автоматически до рендера, либо укажите вручную кнопкой «На кадре».
                    </p>
                  )}
                  {config.webcam_locked && (
                    <button
                      type="button"
                      onClick={() => onChange({ webcam_locked: false })}
                      className="text-[10px] text-slate-400 hover:text-slate-200 underline"
                    >
                      Сбросить на автопоиск до рендера
                    </button>
                  )}
                </div>
              </div>
            )}
          </Accordion>

          <Accordion
            title="Субтитры"
            icon={<Sparkles className="w-3.5 h-3.5" />}
            open={openSec === "subs"}
            onToggle={() => toggle("subs")}
          >
            <div className="grid grid-cols-3 gap-1 pt-1">
              {(["Караоке", "Фразы", "Выкл"] as const).map((st) => (
                <button
                  key={st}
                  type="button"
                  onClick={() => onChange({ sub_style: st })}
                  className={`py-1.5 rounded-lg text-xs font-medium border transition ${
                    config.sub_style === st
                      ? "bg-violet-600/20 border-violet-500 text-violet-200"
                      : "bg-[#0D0F14] border-[#232838] text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {st}
                </button>
              ))}
            </div>

            {config.sub_style !== "Выкл" && (
              <>
                <div className="grid grid-cols-2 gap-2">
                  <div>
                    <label className="block text-[11px] text-slate-400 mb-1">Шрифт</label>
                    <select
                      value={config.sub_font}
                      onChange={(e) => onChange({ sub_font: e.target.value })}
                      className="w-full bg-[#0D0F14] border border-[#232838] rounded-lg px-2 py-1.5 text-xs text-slate-200"
                    >
                      {fonts.map((f) => (
                        <option key={f} value={f}>{f}</option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className="block text-[11px] text-slate-400 mb-1">Модель / Язык</label>
                    <div className="flex gap-1">
                      <select
                        value={config.sub_model}
                        onChange={(e) => onChange({ sub_model: e.target.value })}
                        className="w-1/2 bg-[#0D0F14] border border-[#232838] rounded-lg px-1.5 py-1.5 text-xs text-slate-200"
                      >
                        {["tiny", "base", "small", "medium"].map((m) => (
                          <option key={m} value={m}>{m}</option>
                        ))}
                      </select>
                      <select
                        value={config.sub_lang || ""}
                        onChange={(e) => onChange({ sub_lang: e.target.value || null })}
                        className="w-1/2 bg-[#0D0F14] border border-[#232838] rounded-lg px-1.5 py-1.5 text-xs text-slate-200"
                      >
                        <option value="">Авто</option>
                        <option value="ru">RU</option>
                        <option value="en">EN</option>
                      </select>
                    </div>
                  </div>
                </div>

                <div>
                  <div className="flex justify-between text-[11px] text-slate-400 mb-1">
                    <span>Размер шрифта</span>
                    <span className="text-slate-200">{config.sub_size} px</span>
                  </div>
                  <input
                    type="range"
                    min={48}
                    max={140}
                    value={config.sub_size}
                    onChange={(e) => onChange({ sub_size: Number(e.target.value) })}
                    className="w-full"
                  />
                </div>

                <div>
                  <div className="flex justify-between text-[11px] text-slate-400 mb-1">
                    <span>Позиция Y (отступ снизу)</span>
                    <span className="text-slate-200">{config.sub_margin_v} px</span>
                  </div>
                  <input
                    type="range"
                    min={120}
                    max={1600}
                    value={config.sub_margin_v}
                    onChange={(e) => onChange({ sub_margin_v: Number(e.target.value) })}
                    className="w-full"
                  />
                </div>

                {config.sub_style === "Караоке" && (
                  <div className="space-y-2">
                    <div className="flex items-center justify-between">
                      <span className="text-[11px] text-slate-400">Цвет акцента</span>
                      <label className="flex items-center gap-1.5 text-xs text-slate-300 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={config.sub_caps}
                          onChange={(e) => onChange({ sub_caps: e.target.checked })}
                          className="rounded border-[#232838] bg-[#0D0F14]"
                        />
                        КАПС
                      </label>
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {accents.map((a) => (
                        <button
                          key={a.name}
                          type="button"
                          onClick={() => onChange({ sub_accent: a.name })}
                          title={a.name}
                          className={`w-6 h-6 rounded-full border-2 transition ${
                            config.sub_accent === a.name ? "border-white scale-110" : "border-transparent opacity-75 hover:opacity-100"
                          }`}
                          style={{ backgroundColor: a.hex }}
                        />
                      ))}
                    </div>
                  </div>
                )}
              </>
            )}
          </Accordion>

          <Accordion
            title="Баннер"
            icon={<ImageIcon className="w-3.5 h-3.5" />}
            open={openSec === "banner"}
            onToggle={() => toggle("banner")}
          >
            <div>
              <label className="block text-[11px] text-slate-400 mb-1">Файл из папки баннеров</label>
              <select
                value={config.banner_file}
                onChange={(e) => onChange({ banner_file: e.target.value })}
                className="w-full bg-[#0D0F14] border border-[#232838] rounded-lg px-2 py-1.5 text-xs text-slate-200"
              >
                <option value="">Без баннера</option>
                {banners.map((b) => (
                  <option key={b.name} value={b.name}>{b.name}</option>
                ))}
              </select>
            </div>

            {config.banner_file && (
              <>
                <div className="grid grid-cols-2 gap-1.5">
                  <button
                    type="button"
                    onClick={() => onChange({ banner_mode: "loop" })}
                    className={`py-1.5 px-2 rounded-lg text-[11px] border ${
                      config.banner_mode === "loop"
                        ? "bg-violet-600/20 border-violet-500 text-violet-200"
                        : "bg-[#0D0F14] border-[#232838] text-slate-400"
                    }`}
                  >
                    Постоянный
                  </button>
                  <button
                    type="button"
                    onClick={() => onChange({ banner_mode: "timed" })}
                    className={`py-1.5 px-2 rounded-lg text-[11px] border ${
                      config.banner_mode === "timed"
                        ? "bg-violet-600/20 border-violet-500 text-violet-200"
                        : "bg-[#0D0F14] border-[#232838] text-slate-400"
                    }`}
                  >
                    Вставка 10–20 с
                  </button>
                </div>

                <div>
                  <div className="flex justify-between text-[11px] text-slate-400 mb-1">
                    <span>Масштаб (% ширины)</span>
                    <span className="text-slate-200">{config.banner_scale}%</span>
                  </div>
                  <input
                    type="range"
                    min={15}
                    max={100}
                    value={config.banner_scale}
                    onChange={(e) => onChange({ banner_scale: Number(e.target.value) })}
                    className="w-full"
                  />
                </div>

                <div>
                  <div className="flex justify-between text-[11px] text-slate-400 mb-1">
                    <span>Позиция Y (центр)</span>
                    <span className="text-slate-200">{config.banner_y} px</span>
                  </div>
                  <input
                    type="range"
                    min={120}
                    max={1800}
                    value={config.banner_y}
                    onChange={(e) => onChange({ banner_y: Number(e.target.value) })}
                    className="w-full"
                  />
                </div>

                <div className="grid grid-cols-2 gap-2">
                  <div>
                    <label className="block text-[11px] text-slate-400 mb-1">Удаление фона</label>
                    <select
                      value={config.banner_key_mode}
                      onChange={(e) => onChange({ banner_key_mode: e.target.value as StudioConfig["banner_key_mode"] })}
                      className="w-full bg-[#0D0F14] border border-[#232838] rounded-lg px-2 py-1.5 text-xs text-slate-200"
                    >
                      <option value="off">Выкл</option>
                      <option value="green">Зелёный</option>
                      <option value="black">Чёрный</option>
                    </select>
                  </div>
                  <div>
                    <div className="flex justify-between text-[11px] text-slate-400 mb-1">
                      <span>Duck фона</span>
                      <span className="text-slate-200">{Math.round(config.banner_duck * 100)}%</span>
                    </div>
                    <input
                      type="range"
                      min={0}
                      max={100}
                      value={Math.round(config.banner_duck * 100)}
                      onChange={(e) => onChange({ banner_duck: Number(e.target.value) / 100 })}
                      className="w-full mt-1"
                    />
                  </div>
                </div>
              </>
            )}
          </Accordion>

          <Accordion
            title="Надпись сверху (Хук)"
            icon={<Type className="w-3.5 h-3.5" />}
            open={openSec === "hook"}
            onToggle={() => toggle("hook")}
          >
            <label className="flex items-center gap-2 text-xs text-slate-200 pt-1 cursor-pointer">
              <input
                type="checkbox"
                checked={config.hook_enabled}
                onChange={(e) => onChange({ hook_enabled: e.target.checked })}
                className="rounded border-[#232838] bg-[#0D0F14]"
              />
              Показывать заголовок поверх клипа
            </label>
            {config.hook_enabled && (
              <>
                <input
                  type="text"
                  value={config.hook_text}
                  onChange={(e) => onChange({ hook_text: e.target.value })}
                  placeholder="Например: ЭТО СЛОМАЛО ИГРУ 🔥"
                  className="w-full bg-[#0D0F14] border border-[#232838] rounded-lg px-2.5 py-1.5 text-xs text-slate-100"
                />
                <div className="flex items-center gap-2">
                  <div className="flex-1">
                    <div className="flex justify-between text-[11px] text-slate-400 mb-1">
                      <span>Размер</span>
                      <span>{config.hook_size} px</span>
                    </div>
                    <input
                      type="range"
                      min={32}
                      max={110}
                      value={config.hook_size}
                      onChange={(e) => onChange({ hook_size: Number(e.target.value) })}
                      className="w-full"
                    />
                  </div>
                  <div>
                    <label className="block text-[11px] text-slate-400 mb-1">Цвет</label>
                    <input
                      type="color"
                      value={config.hook_color}
                      onChange={(e) => onChange({ hook_color: e.target.value })}
                      className="w-9 h-7 rounded border border-[#232838] bg-transparent cursor-pointer"
                    />
                  </div>
                </div>
              </>
            )}
          </Accordion>

          <Accordion
            title="Пресеты оформления"
            icon={<Save className="w-3.5 h-3.5" />}
            open={openSec === "presets"}
            onToggle={() => toggle("presets")}
          >
            <div className="flex gap-1.5 pt-1">
              <input
                type="text"
                value={presetName}
                onChange={(e) => setPresetName(e.target.value)}
                placeholder="Имя канала / стиля"
                className="flex-1 bg-[#0D0F14] border border-[#232838] rounded-lg px-2.5 py-1.5 text-xs text-slate-100"
              />
              <button
                type="button"
                onClick={async () => {
                  if (!presetName.trim()) return;
                  await onSavePreset(presetName.trim());
                  setPresetName("");
                }}
                className="px-2.5 py-1.5 rounded-lg bg-violet-600 hover:bg-violet-500 text-xs font-medium text-white"
              >
                Сохранить
              </button>
            </div>
            {presets.length === 0 ? (
              <p className="text-[11px] text-slate-500">Сохранённых пресетов пока нет.</p>
            ) : (
              <div className="space-y-1 max-h-36 overflow-y-auto">
                {presets.map((p) => (
                  <div
                    key={p.id}
                    className="flex items-center justify-between gap-1 bg-[#0D0F14] border border-[#232838] rounded-lg px-2 py-1.5"
                  >
                    <button
                      type="button"
                      onClick={() => onApplyPreset(p)}
                      className="flex-1 text-left text-xs text-slate-200 hover:text-violet-300 truncate"
                    >
                      {p.name}
                    </button>
                    <button
                      type="button"
                      onClick={() => onDeletePreset(p.id)}
                      className="text-slate-500 hover:text-red-400 p-0.5"
                      title="Удалить пресет"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </div>
                ))}
              </div>
            )}
          </Accordion>
        </div>
      ) : (
        <div className="flex-1 p-4 text-xs text-slate-400 space-y-2">
          <p className="text-slate-300 font-medium">
            {tab === "projects" ? "История проектов" : "Конфигурация студии"}
          </p>
          <p>
            {tab === "projects"
              ? "Все нарезки и распознанные пословные субтитры сохраняются в локальной SQLite-базе studio.db."
              : "Настройки сохраняются безопасно в .env. Секреты маскируются при отображении."}
          </p>
        </div>
      )}
    </aside>
  );
};
