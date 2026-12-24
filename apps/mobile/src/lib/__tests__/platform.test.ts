import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  detectPlatform,
  detectStandalone,
  installGuide,
  isAndroid,
  isIOS,
  isStandalone,
  platform,
} from '../platform';

const IPHONE_UA =
  'Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1';
const IPAD_UA =
  'Mozilla/5.0 (iPad; CPU OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1';
const ANDROID_UA =
  'Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36';
const ANDROID_REDUCED_UA =
  'Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36';
const DESKTOP_UA =
  'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36';

describe('detectPlatform', () => {
  it('detects iPhone and iPad user agents as iOS', () => {
    expect(detectPlatform({ userAgent: IPHONE_UA, maxTouchPoints: 5 })).toBe('ios');
    expect(detectPlatform({ userAgent: IPAD_UA, maxTouchPoints: 5 })).toBe('ios');
  });

  it('detects iPadOS desktop mode (Macintosh UA + touch) as iOS', () => {
    const macUa =
      'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15';
    expect(detectPlatform({ userAgent: macUa, maxTouchPoints: 5 })).toBe('ios');
    // A real Mac (no touch) is not iOS.
    expect(detectPlatform({ userAgent: macUa, maxTouchPoints: 0 })).toBe('other');
    expect(detectPlatform({ userAgent: macUa, maxTouchPoints: 5, navigatorPlatform: 'MacIntel' })).toBe('ios');
  });

  it('detects Android Chrome (full and reduced UA) and userAgentData', () => {
    expect(detectPlatform({ userAgent: ANDROID_UA, maxTouchPoints: 5 })).toBe('android');
    expect(detectPlatform({ userAgent: ANDROID_REDUCED_UA, maxTouchPoints: 5 })).toBe('android');
    expect(detectPlatform({ userAgent: 'Mozilla/5.0', userAgentDataPlatform: 'Android', maxTouchPoints: 5 })).toBe(
      'android',
    );
    expect(detectPlatform({ userAgent: 'Mozilla/5.0', userAgentDataPlatform: 'iOS', maxTouchPoints: 5 })).toBe('ios');
  });

  it('falls back to other for desktop and missing hints', () => {
    expect(detectPlatform({ userAgent: DESKTOP_UA, maxTouchPoints: 0 })).toBe('other');
    expect(detectPlatform({})).toBe('other');
    expect(detectPlatform({ userAgent: null, userAgentDataPlatform: null, maxTouchPoints: null })).toBe('other');
  });
});

describe('platform()', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('reads navigator.userAgent / userAgentData', () => {
    vi.stubGlobal('navigator', { userAgent: ANDROID_UA, maxTouchPoints: 5 });
    expect(platform()).toBe('android');
    expect(isAndroid()).toBe(true);
    expect(isIOS()).toBe(false);

    vi.stubGlobal('navigator', { userAgent: IPHONE_UA, maxTouchPoints: 5 });
    expect(platform()).toBe('ios');
    expect(isIOS()).toBe(true);
    expect(isAndroid()).toBe(false);

    vi.stubGlobal('navigator', {
      userAgent: ANDROID_REDUCED_UA,
      userAgentData: { platform: 'Android', mobile: true },
      maxTouchPoints: 5,
    });
    expect(platform()).toBe('android');

    vi.stubGlobal('navigator', { userAgent: DESKTOP_UA, maxTouchPoints: 0 });
    expect(platform()).toBe('other');
  });

  it('isStandalone() is false without a window (node/jsdom-safe)', () => {
    expect(isStandalone()).toBe(false);
  });
});

describe('detectStandalone', () => {
  it('accepts display-mode standalone and iOS navigator.standalone', () => {
    expect(detectStandalone({ displayModeStandalone: true })).toBe(true);
    expect(detectStandalone({ navigatorStandalone: true })).toBe(true);
    expect(detectStandalone({ displayModeStandalone: false, navigatorStandalone: false })).toBe(false);
    expect(detectStandalone({})).toBe(false);
  });
});

describe('installGuide', () => {
  it('gives iOS Safari instructions for iOS', () => {
    const guide = installGuide('ios');
    expect(guide.text).toContain('Safari');
    expect(guide.text).toContain('Поделиться');
    expect(guide.text).toContain('На экран „Домой“');
    expect(guide.text).not.toContain('Chrome');
  });

  it('gives Chrome Android instructions for Android', () => {
    const guide = installGuide('android');
    expect(guide.text).toContain('Google Lens');
    expect(guide.text).toContain('Chrome');
    expect(guide.text).toContain('Установить приложение');
    expect(guide.text).toContain('Добавить на главный экран');
    expect(guide.text).not.toMatch(/Safari|iPhone|Домой/);
  });

  it('gives a neutral browser-menu hint for desktop/unknown', () => {
    const guide = installGuide('other');
    expect(guide.text).toContain('меню браузера');
    expect(guide.text).toContain('Установить приложение');
    expect(guide.text).toContain('На экран „Домой“');
  });
});
