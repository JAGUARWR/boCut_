const VALIDATION_HINTS = [
  "укажите ссылку",
  "выберите видеофайл",
  "выберите файл",
  "вставьте ссылку",
  "ссылка пустая",
  "не выбран",
  "введите",
  "проверьте параметры",
  "заполните",
];

const REAL_FAILURE_MARKERS = [
  "error",
  "ошибка",
  "не удалось",
  "упал",
  "таймаут",
  "timeout",
  "403",
  "429",
  "winerror",
  "whisper",
  "e5",
  "gemini",
  "ии-",
  "ии ",
  "лимит",
  "ffmpeg",
  "рендер",
  "транскриб",
  "загруз",
  "api",
];

/** Показывать ли «Разобрать с ИИ»: обычная валидация формы — не повод. */
export function isAiRelevantError(message: string): boolean {
  const text = String(message || "").trim().toLowerCase();
  if (!text) return false;
  if (REAL_FAILURE_MARKERS.some((marker) => text.includes(marker))) return true;
  if (VALIDATION_HINTS.some((hint) => text.includes(hint))) return false;
  return false;
}
