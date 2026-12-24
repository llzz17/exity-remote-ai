/**
 * User interface preferences persisted in `localStorage` (pure, testable helpers).
 * Missing, invalid or unavailable storage always falls back to safe defaults and
 * storage errors (private/incognito mode, quota) never break the UI.
 */

export const TOUCHPAD_SENSITIVITY_KEY = 'exity.touchpad.sensitivity';

/** Default touchpad pointer gain (same value the touchpad always used). */
export const SENSITIVITY_DEFAULT = 1.6;
export const SENSITIVITY_MIN = 0.4;
export const SENSITIVITY_MAX = 3.0;

function defaultStorage(): Storage | null {
  try {
    if (typeof window === 'undefined') return null;
    return window.localStorage;
  } catch {
    return null;
  }
}

/** Clamps a sensitivity value to the supported range (≈ 0.1 grid, two decimals kept). */
export function clampSensitivity(value: unknown): number {
  const n =
    typeof value === 'number'
      ? value
      : typeof value === 'string' && value.trim() !== ''
        ? Number(value)
        : Number.NaN;
  if (!Number.isFinite(n)) return SENSITIVITY_DEFAULT;
  const clamped = Math.min(SENSITIVITY_MAX, Math.max(SENSITIVITY_MIN, n));
  return Math.round(clamped * 100) / 100;
}

/** Parses a raw localStorage value; garbage or missing data → default (1.6). */
export function parseSensitivity(raw: string | null | undefined): number {
  if (raw === null || raw === undefined || raw.trim() === '') return SENSITIVITY_DEFAULT;
  return clampSensitivity(raw);
}

/** Reads the saved touchpad sensitivity (never throws). */
export function loadSensitivity(storage: Storage | null = defaultStorage()): number {
  if (!storage) return SENSITIVITY_DEFAULT;
  try {
    return parseSensitivity(storage.getItem(TOUCHPAD_SENSITIVITY_KEY));
  } catch {
    return SENSITIVITY_DEFAULT;
  }
}

/** Saves the clamped touchpad sensitivity and returns the value actually applied. */
export function saveSensitivity(value: unknown, storage: Storage | null = defaultStorage()): number {
  const next = clampSensitivity(value);
  if (!storage) return next;
  try {
    storage.setItem(TOUCHPAD_SENSITIVITY_KEY, String(next));
  } catch {
    /* quota / privacy mode — the in-memory value still applies */
  }
  return next;
}
