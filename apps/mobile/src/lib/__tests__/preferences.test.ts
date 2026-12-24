import { describe, expect, it, vi } from 'vitest';
import {
  clampSensitivity,
  loadSensitivity,
  parseSensitivity,
  saveSensitivity,
  SENSITIVITY_DEFAULT,
  SENSITIVITY_MAX,
  SENSITIVITY_MIN,
  TOUCHPAD_SENSITIVITY_KEY,
} from '../preferences';

function memoryStorage(initial: Record<string, string> = {}): Storage {
  const data = new Map<string, string>(Object.entries(initial));
  return {
    get length() {
      return data.size;
    },
    clear: () => data.clear(),
    getItem: (key: string) => (data.has(key) ? (data.get(key) as string) : null),
    key: (index: number) => Array.from(data.keys())[index] ?? null,
    removeItem: (key: string) => {
      data.delete(key);
    },
    setItem: (key: string, value: string) => {
      data.set(key, String(value));
    },
  };
}

describe('touchpad sensitivity preferences', () => {
  it('uses 1.6 as the default', () => {
    expect(SENSITIVITY_DEFAULT).toBe(1.6);
    expect(clampSensitivity(undefined)).toBe(1.6);
    expect(clampSensitivity(Number.NaN)).toBe(1.6);
    expect(clampSensitivity('')).toBe(1.6);
    expect(parseSensitivity(null)).toBe(1.6);
    expect(loadSensitivity(null)).toBe(1.6);
    expect(loadSensitivity(memoryStorage())).toBe(1.6);
  });

  it('clamps to the 0.4–3.0 range', () => {
    expect(SENSITIVITY_MIN).toBe(0.4);
    expect(SENSITIVITY_MAX).toBe(3);
    expect(clampSensitivity(0)).toBe(0.4);
    expect(clampSensitivity(-5)).toBe(0.4);
    expect(clampSensitivity(0.39)).toBe(0.4);
    expect(clampSensitivity(10)).toBe(3);
    expect(clampSensitivity(2.2)).toBe(2.2);
    expect(clampSensitivity(' 2.2 ')).toBe(2.2);
    expect(clampSensitivity('abc')).toBe(1.6);
  });

  it('saves, reloads and clamps the value under exity.touchpad.sensitivity', () => {
    const storage = memoryStorage();
    expect(TOUCHPAD_SENSITIVITY_KEY).toBe('exity.touchpad.sensitivity');
    expect(saveSensitivity(2.3, storage)).toBe(2.3);
    expect(storage.getItem(TOUCHPAD_SENSITIVITY_KEY)).toBe('2.3');
    expect(loadSensitivity(storage)).toBe(2.3);

    // Out-of-range values are stored clamped.
    expect(saveSensitivity(99, storage)).toBe(3);
    expect(storage.getItem(TOUCHPAD_SENSITIVITY_KEY)).toBe('3');
    expect(loadSensitivity(storage)).toBe(3);
  });

  it('falls back to the default when stored data or storage is broken', () => {
    expect(loadSensitivity(memoryStorage({ [TOUCHPAD_SENSITIVITY_KEY]: 'oops' }))).toBe(1.6);
    expect(loadSensitivity(memoryStorage({ [TOUCHPAD_SENSITIVITY_KEY]: '' }))).toBe(1.6);
    const throwing = {
      getItem: vi.fn(() => {
        throw new Error('denied');
      }),
      setItem: vi.fn(() => {
        throw new Error('quota');
      }),
    } as unknown as Storage;
    expect(loadSensitivity(throwing)).toBe(1.6);
    expect(saveSensitivity(2, throwing)).toBe(2);
  });
});
