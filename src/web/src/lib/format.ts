/**
 * Shared cell-value formatting for tables (plan D5 follow-up).
 *
 * Used by both `.astro` pages (SSR-only) and the DataTable React island, so
 * a byte count or timestamp reads the same everywhere in the viewer.
 */

const BYTE_UNITS = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];

/** `4 MB`, `3 KB`, `4.5 GB` — base-1024 divisor, one decimal, trailing `.0` dropped. */
export function formatBytes(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return 'n/a';
  }
  if (value === 0) {
    return '0 B';
  }
  const sign = value < 0 ? '-' : '';
  let size = Math.abs(value);
  let unitIndex = 0;
  while (size >= 1024 && unitIndex < BYTE_UNITS.length - 1) {
    size /= 1024;
    unitIndex += 1;
  }
  const text = unitIndex === 0 ? String(Math.round(size)) : trimTrailingZero(size.toFixed(1));
  return `${sign}${text} ${BYTE_UNITS[unitIndex]}`;
}

function trimTrailingZero(text: string): string {
  return text.endsWith('.0') ? text.slice(0, -2) : text;
}

/** `Jul 4, 2026, 6:35:20 PM` — no ISO "T", fixed locale so SSR and hydration agree. */
export function formatTimestamp(value: string | null | undefined): string {
  if (value === null || value === undefined || value === '') {
    return '';
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  return date.toLocaleString('en-US', {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
    second: '2-digit',
  });
}
