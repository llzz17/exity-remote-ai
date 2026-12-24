// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { installPromptStore } from '../../lib/installPrompt';
import { Header } from '../Header';

vi.mock('../../state/ExityProvider', () => ({
  useExity: () => ({
    state: {
      connection: 'connected',
      agentOnline: true,
      deviceName: 'DESKTOP-TEST',
      rttMs: 14,
      phonesOnline: 1,
      remoteEnabled: true,
      remoteKnown: true,
      screen: { width: 1920, height: 1080 },
      ai: { configured: true, model: 'deepseek-chat', workspace: 'C:\\work', busy: false },
      aiKnown: true,
      hello: { version: '1.0.0', os: 'Windows 11' },
      fatalError: null,
      creds: null,
    },
    reconnect: vi.fn(),
    unpair: vi.fn(),
  }),
}));

function installEvent(outcome: 'accepted' | 'dismissed' = 'accepted') {
  const event = new Event('beforeinstallprompt', { cancelable: true }) as Event & {
    prompt: ReturnType<typeof vi.fn>;
    userChoice: Promise<{ outcome: 'accepted' | 'dismissed'; platform: string }>;
  };
  event.prompt = vi.fn(async () => {});
  event.userChoice = Promise.resolve({ outcome, platform: 'web' });
  return event;
}

function openStatusSheet() {
  fireEvent.click(screen.getByRole('button', { name: /Статус подключения/ }));
}

describe('Header status sheet — Android / install prompt', () => {
  let originalMatchMedia: typeof window.matchMedia | undefined;

  beforeEach(() => {
    installPromptStore.reset();
    originalMatchMedia = window.matchMedia;
    delete (window as unknown as { matchMedia?: unknown }).matchMedia;
  });

  afterEach(() => {
    cleanup();
    installPromptStore.reset();
    if (originalMatchMedia === undefined) {
      delete (window as unknown as { matchMedia?: unknown }).matchMedia;
    } else {
      window.matchMedia = originalMatchMedia;
    }
  });

  it('uses a neutral mode label and offers «Установить приложение» when Chrome allows it', () => {
    render(<Header />);
    openStatusSheet();
    expect(screen.getByText('Вкладка браузера')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /Установить приложение/ })).toBeNull();

    const event = installEvent('accepted');
    act(() => {
      window.dispatchEvent(event);
    });
    const installButton = screen.getByRole('button', { name: /Установить приложение/ });
    fireEvent.click(installButton);
    expect(event.prompt).toHaveBeenCalledTimes(1);
    // The sheet closes after starting the install flow.
    expect(screen.queryByRole('dialog', { name: 'Состояние системы' })).toBeNull();
  });

  it('labels an installed PWA without «Домой» wording and hides the install button', () => {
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

    render(<Header />);
    openStatusSheet();
    expect(screen.getByText('Установленное приложение')).toBeTruthy();
    expect(document.body.textContent).not.toContain('Домой');

    const event = installEvent('accepted');
    act(() => {
      window.dispatchEvent(event);
    });
    expect(screen.queryByRole('button', { name: /Установить приложение/ })).toBeNull();
  });
});
