import { describe, expect, it } from 'vitest';
import {
  aspectOf,
  buildBreadcrumbs,
  clamp,
  extensionOf,
  formatBytes,
  formatCountdown,
  formatDate,
  normalizeForCompare,
  pathBaseName,
  pathParent,
  samePath,
} from '../format';

describe('formatBytes', () => {
  it('formats bytes with Russian units', () => {
    expect(formatBytes(0)).toBe('0 Б');
    expect(formatBytes(512)).toBe('512 Б');
    expect(formatBytes(1023)).toBe('1023 Б');
    expect(formatBytes(1024)).toBe('1,0 КБ');
    expect(formatBytes(1536)).toBe('1,5 КБ');
    expect(formatBytes(10 * 1024)).toBe('10,0 КБ');
    expect(formatBytes(150 * 1024)).toBe('150 КБ');
    expect(formatBytes(1024 * 1024)).toBe('1,0 МБ');
    expect(formatBytes(5.5 * 1024 * 1024)).toBe('5,5 МБ');
    expect(formatBytes(3 * 1024 * 1024 * 1024)).toBe('3,0 ГБ');
  });

  it('handles missing values', () => {
    expect(formatBytes(null)).toBe('—');
    expect(formatBytes(undefined)).toBe('—');
    expect(formatBytes(Number.NaN)).toBe('—');
    expect(formatBytes(-10)).toBe('0 Б');
  });
});

describe('clamp', () => {
  it('clamps to the range', () => {
    expect(clamp(5, 1, 4)).toBe(4);
    expect(clamp(0, 1, 4)).toBe(1);
    expect(clamp(2.5, 1, 4)).toBe(2.5);
    expect(clamp(Number.NaN, 1, 4)).toBe(1);
  });
});

describe('formatCountdown', () => {
  it('renders m:ss rounded up', () => {
    expect(formatCountdown(107000)).toBe('1:47');
    expect(formatCountdown(107001)).toBe('1:48');
    expect(formatCountdown(59000)).toBe('0:59');
    expect(formatCountdown(0)).toBe('0:00');
    expect(formatCountdown(-5000)).toBe('0:00');
    expect(formatCountdown(120000)).toBe('2:00');
    expect(formatCountdown(3600000)).toBe('60:00');
  });
});

describe('formatDate', () => {
  const ts = new Date(2024, 2, 12, 14, 5).getTime();
  it('shows the year only when it differs from now', () => {
    expect(formatDate(ts, new Date(2025, 0, 1).getTime())).toBe('12 мар 2024, 14:05');
    expect(formatDate(ts, new Date(2024, 11, 31).getTime())).toBe('12 мар, 14:05');
  });

  it('handles empty values', () => {
    expect(formatDate(null)).toBe('—');
    expect(formatDate(undefined)).toBe('—');
    expect(formatDate(0)).toBe('—');
  });
});

describe('path helpers', () => {
  it('builds Windows drive breadcrumbs', () => {
    expect(buildBreadcrumbs('C:\\Users\\Ann\\Docs')).toEqual([
      { label: 'C:', path: 'C:\\' },
      { label: 'Users', path: 'C:\\Users' },
      { label: 'Ann', path: 'C:\\Users\\Ann' },
      { label: 'Docs', path: 'C:\\Users\\Ann\\Docs' },
    ]);
    expect(buildBreadcrumbs('C:\\')).toEqual([{ label: 'C:', path: 'C:\\' }]);
    expect(buildBreadcrumbs('d:/work/project')).toEqual([
      { label: 'D:', path: 'D:\\' },
      { label: 'work', path: 'D:\\work' },
      { label: 'project', path: 'D:\\work\\project' },
    ]);
  });

  it('builds UNC and POSIX breadcrumbs', () => {
    expect(buildBreadcrumbs('\\\\server\\share\\dir\\sub')).toEqual([
      { label: '\\\\server\\share', path: '\\\\server\\share' },
      { label: 'dir', path: '\\\\server\\share\\dir' },
      { label: 'sub', path: '\\\\server\\share\\dir\\sub' },
    ]);
    expect(buildBreadcrumbs('/home/ann')).toEqual([
      { label: '/', path: '/' },
      { label: 'home', path: '/home' },
      { label: 'ann', path: '/home/ann' },
    ]);
  });

  it('returns an empty list for an empty path', () => {
    expect(buildBreadcrumbs('')).toEqual([]);
  });

  it('computes parents', () => {
    expect(pathParent('C:\\Users\\Ann\\Docs')).toBe('C:\\Users\\Ann');
    expect(pathParent('C:\\Users')).toBe('C:\\');
    expect(pathParent('C:\\')).toBeNull();
    expect(pathParent('\\\\server\\share')).toBeNull();
    expect(pathParent('\\\\server\\share\\dir')).toBe('\\\\server\\share');
    expect(pathParent('/home/ann')).toBe('/home');
    expect(pathParent('/home')).toBe('/');
    expect(pathParent('/')).toBeNull();
    expect(pathParent('')).toBeNull();
  });

  it('compares paths like Windows (case-insensitive, slash-agnostic)', () => {
    expect(normalizeForCompare('C:\\Work\\')).toBe('c:\\work');
    expect(normalizeForCompare('C:/Work/Sub/')).toBe('c:\\work\\sub');
    expect(normalizeForCompare('C:\\')).toBe('c:\\');
    expect(samePath('C:\\Work\\', 'c:/work')).toBe(true);
    expect(samePath('C:\\Work', 'C:\\Work2')).toBe(false);
    expect(samePath('C:\\', 'C:\\')).toBe(true);
    expect(samePath(null, 'C:\\')).toBe(false);
    expect(samePath('', '')).toBe(false);
  });

  it('extracts extensions and basenames', () => {
    expect(extensionOf('photo.JPG')).toBe('jpg');
    expect(extensionOf('archive.tar.gz')).toBe('gz');
    expect(extensionOf('.gitignore')).toBe('');
    expect(extensionOf('Makefile')).toBe('');
    expect(extensionOf('trailing.')).toBe('');
    expect(pathBaseName('C:\\Users\\Ann\\notes.txt')).toBe('notes.txt');
    expect(pathBaseName('/home/ann/')).toBe('ann');
    expect(pathBaseName('file')).toBe('file');
  });

  it('computes aspect ratios with a 16:9 fallback', () => {
    expect(aspectOf(1920, 1080)).toBeCloseTo(16 / 9, 5);
    expect(aspectOf(0, 1080)).toBeCloseTo(16 / 9, 5);
    expect(aspectOf(null, null)).toBeCloseTo(16 / 9, 5);
    expect(aspectOf(800, 600)).toBeCloseTo(4 / 3, 5);
  });
});
