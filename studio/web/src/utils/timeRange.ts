export const MIN_RANGE_SECONDS = 10;

/** 'HH:MM:SS' / 'MM:SS' / секунды -> секунды; пусто -> null; ошибка -> NaN. */
export function parseTimecode(value: unknown): number | null {
  const text = String(value ?? "").trim();
  if (!text) return null;
  if (text.includes(":")) {
    const parts = text.split(":");
    if (parts.length !== 2 && parts.length !== 3) return Number.NaN;
    const numbers = parts.map((part) => Number(part.trim() || 0));
    if (numbers.some((n) => !Number.isFinite(n) || n < 0)) return Number.NaN;
    const [hours, minutes, seconds] = parts.length === 2 ? [0, numbers[0], numbers[1]] : numbers;
    if (minutes >= 60 || seconds >= 60) return Number.NaN;
    return hours * 3600 + minutes * 60 + seconds;
  }
  const numeric = Number(text.replace(",", "."));
  return Number.isFinite(numeric) && numeric >= 0 ? numeric : Number.NaN;
}

export function validateTimeRange(start: unknown, end: unknown): string {
  const rangeStart = parseTimecode(start);
  const rangeEnd = parseTimecode(end);
  if (Number.isNaN(rangeStart) || Number.isNaN(rangeEnd)) {
    return "Время укажите как ЧЧ:ММ:СС, ММ:СС или в секундах.";
  }
  if (rangeStart === null && rangeEnd === null) return "";
  const effectiveStart = rangeStart ?? 0;
  if (rangeEnd !== null) {
    if (rangeEnd <= effectiveStart) return "Конец должен быть позже начала.";
    if (rangeEnd - effectiveStart < MIN_RANGE_SECONDS) {
      return `Минимальная длина диапазона — ${MIN_RANGE_SECONDS} секунд.`;
    }
  }
  return "";
}

export function formatTimecode(seconds: number | null): string {
  if (seconds === null) return "";
  const total = Math.max(0, Math.round(seconds));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  return [hours, minutes, secs].map((v) => String(v).padStart(2, "0")).join(":");
}

export function rangeSummary(start: unknown, end: unknown): string {
  const rangeStart = parseTimecode(start);
  const rangeEnd = parseTimecode(end);
  if (Number.isNaN(rangeStart) || Number.isNaN(rangeEnd)) return "Некорректный диапазон";
  if (rangeStart === null && rangeEnd === null) return "Всё видео";
  return `${formatTimecode(rangeStart ?? 0)} - ${rangeEnd === null ? "конец" : formatTimecode(rangeEnd)}`;
}
