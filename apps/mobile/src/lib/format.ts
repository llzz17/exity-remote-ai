/** Pure formatting helpers (no Intl dependency — deterministic across engines). */

const MONTHS_SHORT = ['янв', 'фев', 'мар', 'апр', 'мая', 'июн', 'июл', 'авг', 'сен', 'окт', 'ноя', 'дек'];

export function clamp(value: number, min: number, max: number): number {
  if (Number.isNaN(value)) return min;
  return value < min ? min : value > max ? max : value;
}

/** 0 → "0 Б", 1024 → "1,0 КБ", 1536 → "1,5 КБ", 1048576 → "1,0 МБ". */
export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) return '—';
  const n = Math.max(0, Math.round(bytes));
  if (n < 1024) return `${n} Б`;
  const units = ['КБ', 'МБ', 'ГБ', 'ТБ'];
  let value = n / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  const digits = value >= 100 ? 0 : 1;
  return `${value.toFixed(digits).replace('.', ',')} ${units[unit]}`;
}

function pad2(n: number): string {
  return n < 10 ? `0${n}` : String(n);
}

export function formatClock(ts: number): string {
  const d = new Date(ts);
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

/** "12 мар 2024, 14:05" (year omitted when it matches `now`). */
export function formatDate(ts: number | null | undefined, now: number = Date.now()): string {
  if (ts === null || ts === undefined || !Number.isFinite(ts) || ts <= 0) return '—';
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return '—';
  const nowDate = new Date(now);
  const datePart = `${d.getDate()} ${MONTHS_SHORT[d.getMonth()]}`;
  const yearPart = d.getFullYear() === nowDate.getFullYear() ? '' : ` ${d.getFullYear()}`;
  return `${datePart}${yearPart}, ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

/** "1:47" for 107000 ms; negative → "0:00". */
export function formatCountdown(ms: number): string {
  const total = Math.max(0, Math.ceil(ms / 1000));
  const minutes = Math.floor(total / 60);
  const seconds = total % 60;
  return `${minutes}:${pad2(seconds)}`;
}

/* ------------------------------ Paths ------------------------------ */

export interface PathSegment {
  label: string;
  path: string;
}

/**
 * Splits a Windows / POSIX path into clickable breadcrumb segments.
 * "C:\\Users\\Ann\\Docs" → [{C:, C:\\}, {Users, C:\\Users}, {Ann, ...}, {Docs, ...}]
 */
export function buildBreadcrumbs(path: string): PathSegment[] {
  if (!path) return [];
  const win = /^([A-Za-z]):[\\/](.*)$/.exec(path);
  if (win) {
    const drive = `${win[1].toUpperCase()}:`;
    const root = `${drive}\\`;
    const segments: PathSegment[] = [{ label: drive, path: root }];
    appendSegments(segments, root, win[2], '\\');
    return segments;
  }
  const unc = /^\\\\([^\\]+)\\([^\\]+)(?:[\\/](.*))?$/.exec(path);
  if (unc) {
    const root = `\\\\${unc[1]}\\${unc[2]}`;
    const segments: PathSegment[] = [{ label: `\\\\${unc[1]}\\${unc[2]}`, path: root }];
    appendSegments(segments, root, unc[3] ?? '', '\\');
    return segments;
  }
  if (path.startsWith('/')) {
    const segments: PathSegment[] = [{ label: '/', path: '/' }];
    appendSegments(segments, '/', path.slice(1), '/');
    return segments;
  }
  // Relative path (should not normally occur) — show as a single crumb.
  return [{ label: path, path }];
}

function appendSegments(segments: PathSegment[], root: string, rest: string, sep: string): void {
  const parts = rest.split(/[\\/]+/).filter((part) => part.length > 0);
  let current = root;
  for (const part of parts) {
    current = current.endsWith(sep) || current === '' ? `${current}${part}` : `${current}${sep}${part}`;
    segments.push({ label: part, path: current });
  }
}

/** Last path component ("C:\\a\\b.txt" → "b.txt"). */
export function pathBaseName(path: string): string {
  const trimmed = path.replace(/[\\/]+$/, '');
  const idx = Math.max(trimmed.lastIndexOf('\\'), trimmed.lastIndexOf('/'));
  return idx >= 0 ? trimmed.slice(idx + 1) : trimmed;
}

/** Parent directory or null when at a root. Mirrors typical Windows semantics. */
export function pathParent(path: string): string | null {
  if (!path) return null;
  if (/^[A-Za-z]:[\\/]?$/.test(path)) return null;
  if (/^\\\\[^\\]+\\[^\\]+$/.test(path)) return null;
  if (path === '/') return null;
  const trimmed = path.replace(/[\\/]+$/, '');
  const idx = Math.max(trimmed.lastIndexOf('\\'), trimmed.lastIndexOf('/'));
  if (idx < 0) return null;
  if (idx === 0) return '/';
  const parent = trimmed.slice(0, idx);
  if (/^[A-Za-z]:$/.test(parent)) return `${parent}\\`;
  return parent;
}

/** Normalises a path for comparison (Windows-ish: case-insensitive, no trailing slash). */
export function normalizeForCompare(path: string): string {
  let p = path.trim().replace(/\//g, '\\');
  if (p.length > 3) p = p.replace(/\\+$/, '');
  return p.toLowerCase();
}

export function samePath(a: string | null | undefined, b: string | null | undefined): boolean {
  if (!a || !b) return false;
  return normalizeForCompare(a) === normalizeForCompare(b);
}

/** Lower-case extension without the dot; "" when none. */
export function extensionOf(name: string): string {
  const idx = name.lastIndexOf('.');
  if (idx <= 0 || idx === name.length - 1) return '';
  return name.slice(idx + 1).toLowerCase();
}

/** Aspect ratio (w/h) with a safe fallback. */
export function aspectOf(width: number | null | undefined, height: number | null | undefined): number {
  if (!width || !height || width <= 0 || height <= 0) return 16 / 9;
  return width / height;
}
