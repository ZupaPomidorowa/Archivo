const dateFormat = new Intl.DateTimeFormat("en-GB", { day: "2-digit", month: "short", year: "numeric" });
const dateTimeFormat = new Intl.DateTimeFormat("en-GB", {
  day: "2-digit",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
});

// Tesseract codes that are not plain ISO 639 codes.
const SPECIAL_LANGUAGES = {
  chi_sim: "Chinese (Simplified)",
  chi_tra: "Chinese (Traditional)",
  deu_frak: "German (Fraktur)",
};

const MEDIA_LABELS = {
  "application/pdf": "PDF",
  "image/jpeg": "JPEG image",
  "image/png": "PNG image",
  "image/tiff": "TIFF image",
  "image/webp": "WebP image",
};

export function formatDate(value) {
  return value ? dateFormat.format(new Date(value)) : "";
}

export function formatDateTime(value) {
  return value ? dateTimeFormat.format(new Date(value)) : "";
}

export function formatBytes(bytes) {
  if (!Number.isFinite(bytes)) return "";
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB"];
  let value = bytes / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value >= 10 ? Math.round(value) : value.toFixed(1)} ${units[unit]}`;
}

export function languageName(code) {
  if (!code) return "";
  if (SPECIAL_LANGUAGES[code]) return SPECIAL_LANGUAGES[code];
  try {
    return new Intl.DisplayNames(["en"], { type: "language" }).of(code.split("_")[0]) || code;
  } catch {
    return code;
  }
}

export function percent(fraction) {
  return `${Math.round(fraction * 100)}%`;
}

export function mediaLabel(mediaType) {
  return MEDIA_LABELS[mediaType] || "File";
}

export function plural(count, word, many = `${word}s`) {
  return `${count} ${count === 1 ? word : many}`;
}

export function documentTitle(document) {
  return document.title || document.original_filename;
}

/** "Anna Kowalska" → "AK"; without a name, from the email ("anna.kowalska@…" → "AK"). */
export function initials(user) {
  const name = user?.display_name?.trim();
  if (name) {
    const words = name.split(/\s+/).filter(Boolean);
    const letters = words.length > 1 ? words[0][0] + words[words.length - 1][0] : name.slice(0, 2);
    return letters.toLocaleUpperCase();
  }
  const local = (user?.email || "").split("@")[0];
  const parts = local.split(/[._-]+/).filter(Boolean);
  const letters = parts.length > 1 ? parts[0][0] + parts[1][0] : local.slice(0, 2);
  return letters.toUpperCase() || "?";
}
