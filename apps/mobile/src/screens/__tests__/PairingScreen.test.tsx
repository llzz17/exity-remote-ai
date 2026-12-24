// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { installPromptStore } from '../../lib/installPrompt';
import { PairingScreen } from '../PairingScreen';

vi.mock('../../state/ExityProvider', () => ({
  useExity: () => ({
    state: { fatalError: null, creds: null },
    pair: vi.fn(async () => {}),
  }),
}));

const IPHONE_UA =
  'Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1';
const ANDROID_UA =
  'Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36';

function setUserAgent(ua: string): void {
  Object.defineProperty(window.navigator, 'userAgent', { configurable: true, value: ua });
}

function installEvent(outcome: 'accepted' | 'dismissed' = 'accepted') {
  const event = new Event('beforeinstallprompt', { cancelable: true }) as Event & {
    prompt: ReturnType<typeof vi.fn>;
    userChoice: Promise<{ outcome: 'accepted' | 'dismissed'; platform: string }>;
  };
  event.prompt = vi.fn(async () => {});
  event.userChoice = Promise.resolve({ outcome, platform: 'web' });
  return event;
}

describe('PairingScreen — platform-aware onboarding', () => {
  const originalUa = window.navigator.userAgent;
  let originalMatchMedia: typeof window.matchMedia | undefined;

  beforeEach(() => {
    installPromptStore.reset();
    originalMatchMedia = window.matchMedia;
    delete (window as unknown as { matchMedia?: unknown }).matchMedia;
  });

  afterEach(() => {
    cleanup();
    installPromptStore.reset();
    setUserAgent(originalUa);
    if (originalMatchMedia === undefined) {
      delete (window as unknown as { matchMedia?: unknown }).matchMedia;
    } else {
      window.matchMedia = originalMatchMedia;
    }
  });

  it('shows Chrome Android installation steps and no Safari-only wording', () => {
    setUserAgent(ANDROID_UA);
    render(<PairingScreen />);
    expect(screen.getByText(/меню ⋮ → «Установить приложение»/)).toBeTruthy();
    const guide = screen.getByText(/меню ⋮ → «Установить приложение»/).closest('.pairing-guide-item');
    expect(guide?.textContent).toContain('Google Lens');
    expect(guide?.textContent).toContain('Chrome');
    expect(guide?.textContent).not.toMatch(/Safari|iPhone|Домой/);
    expect(document.body.textContent).not.toMatch(/Safari|iPhone/);
    // The prompt button is not shown until Chrome offers installation.
    expect(screen.queryByRole('button', { name: /Установить приложение/ })).toBeNull();
  });

  it('shows Safari Home Screen instructions on iOS and never an install button', () => {
    setUserAgent(IPHONE_UA);
    render(<PairingScreen />);
    expect(screen.getByText(/«Поделиться» → «На экран „Домой“»/)).toBeTruthy();
    const guide = screen.getByText(/«Поделиться» → «На экран „Домой“»/).closest('.pairing-guide-item');
    expect(guide?.textContent).toContain('Safari');
    expect(guide?.textContent).not.toContain('Google Lens');
    expect(guide?.textContent).not.toContain('Chrome');
    expect(screen.queryByRole('button', { name: /Установить приложение/ })).toBeNull();
  });

  it('shows «Установить приложение» after beforeinstallprompt and hides it after install', async () => {
    setUserAgent(ANDROID_UA);
    render(<PairingScreen />);
    expect(screen.queryByRole('button', { name: /Установить приложение/ })).toBeNull();

    const event = installEvent('accepted');
    act(() => {
      window.dispatchEvent(event);
    });
    const installButton = screen.getByRole('button', { name: /Установить приложение/ });
    fireEvent.click(installButton);

    expect(event.prompt).toHaveBeenCalledTimes(1);
    await waitFor(() => {
      expect(screen.queryByRole('button', { name: /Установить приложение/ })).toBeNull();
    });
  });

  it('hides the install button when the app is already running standalone', () => {
    setUserAgent(ANDROID_UA);
    window.matchMedia = vi.fn((query: string) => ({
      matches: query === '(display-mode: standalone)',
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })) as unknown as typeof window.matchMedia;
    render(<PairingScreen />);

    const event = installEvent('accepted');
    act(() => {
      window.dispatchEvent(event);
    });
    expect(screen.queryByRole('button', { name: /Установить приложение/ })).toBeNull();
  });
});
