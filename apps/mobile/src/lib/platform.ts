/**
 * Platform detection for the mobile PWA (iPhone Safari + Android Chrome).
 * Every probe is guarded and falls back to "other", so the helpers are safe in
 * SSR, tests (node/jsdom) and insecure contexts.
 */

export type Platform = 'ios' | 'android' | 'other';

export interface PlatformHints {
  userAgent?: string | null;
  /** `navigator.userAgentData.platform` (Chromium: "Android", "iOS", "Windows", …). */
  userAgentDataPlatform?: string | null;
  /** `navigator.maxTouchPoints` — iPadOS 13+ reports a Macintosh UA but has touch. */
  maxTouchPoints?: number | null;
  /** `navigator.platform` (legacy; "MacIntel" on iPadOS desktop mode). */
  navigatorPlatform?: string | null;
}

/** Pure platform detection — unit-testable without a DOM. */
export function detectPlatform(hints: PlatformHints): Platform {
  const ua = typeof hints.userAgent === 'string' ? hints.userAgent : '';
  const uaData = typeof hints.userAgentDataPlatform === 'string' ? hints.userAgentDataPlatform.toLowerCase() : '';
  const navPlatform = typeof hints.navigatorPlatform === 'string' ? hints.navigatorPlatform : '';
  const touchPoints = typeof hints.maxTouchPoints === 'number' && hints.maxTouchPoints > 0 ? hints.maxTouchPoints : 0;

  // iPadOS 13+ in desktop mode reports a Macintosh UA but has a touch screen.
  const iPadDesktopMode = touchPoints > 1 && (/macintosh/i.test(ua) || /macintel/i.test(navPlatform));
  if (/iphone|ipad|ipod/i.test(ua) || uaData === 'ios' || iPadDesktopMode) return 'ios';
  if (/android/i.test(ua) || uaData === 'android') return 'android';
  return 'other';
}

/** Current device platform (re-reads `navigator` on every call). */
export function platform(): Platform {
  try {
    if (typeof navigator === 'undefined') return 'other';
    const nav = navigator as Navigator & { userAgentData?: { platform?: string } };
    return detectPlatform({
      userAgent: nav.userAgent,
      userAgentDataPlatform: nav.userAgentData?.platform,
      maxTouchPoints: typeof nav.maxTouchPoints === 'number' ? nav.maxTouchPoints : 0,
      navigatorPlatform: nav.platform,
    });
  } catch {
    return 'other';
  }
}

export function isIOS(): boolean {
  return platform() === 'ios';
}

export function isAndroid(): boolean {
  return platform() === 'android';
}

export interface StandaloneHints {
  /** `matchMedia('(display-mode: standalone)').matches` */
  displayModeStandalone?: boolean;
  /** iOS Safari's `navigator.standalone`. */
  navigatorStandalone?: boolean;
}

/** Pure standalone detection (installed PWA / Home Screen app). */
export function detectStandalone(hints: StandaloneHints): boolean {
  return hints.displayModeStandalone === true || hints.navigatorStandalone === true;
}

/**
 * True when the app runs as an installed application:
 *  - Android Chrome / desktop Chromium: `display-mode: standalone` (or minimal-ui/fullscreen);
 *  - iOS Home Screen app: `navigator.standalone === true` (plus display-mode).
 */
export function isStandalone(): boolean {
  try {
    if (typeof window === 'undefined') return false;
    let displayMode = false;
    if (typeof window.matchMedia === 'function') {
      displayMode =
        window.matchMedia('(display-mode: standalone)').matches === true ||
        window.matchMedia('(display-mode: minimal-ui)').matches === true ||
        window.matchMedia('(display-mode: fullscreen)').matches === true;
    }
    const nav = typeof navigator !== 'undefined' ? (navigator as Navigator & { standalone?: boolean }) : null;
    return detectStandalone({ displayModeStandalone: displayMode, navigatorStandalone: nav?.standalone === true });
  } catch {
    return false;
  }
}

export interface InstallGuide {
  /** Bold lead-in of the instruction. */
  title: string;
  /** Body of the instruction for this platform. */
  text: string;
}

/**
 * "First time?" installation instruction shown on the pairing screen.
 *  - iOS: Safari → «Поделиться» → «На экран „Домой“»;
 *  - Android: camera / Google Lens → Chrome → ⋮ → «Установить приложение»;
 *  - desktop / unknown: neutral browser-menu hint.
 */
export function installGuide(p: Platform = platform()): InstallGuide {
  if (p === 'ios') {
    return {
      title: 'Впервые?',
      text: 'На iPhone наведите камеру на QR-код в панели агента на компьютере → откройте ссылку в Safari → «Поделиться» → «На экран „Домой“».',
    };
  }
  if (p === 'android') {
    return {
      title: 'Впервые?',
      text: 'Отсканируйте QR-код камерой телефона или Google Lens → откройте ссылку в Chrome → меню ⋮ → «Установить приложение» (или «Добавить на главный экран»).',
    };
  }
  return {
    title: 'Впервые?',
    text: 'Отсканируйте QR-код камерой телефона или откройте ссылку в браузере → меню браузера → «Установить приложение» (Chrome) или «На экран „Домой“» (Safari).',
  };
}
