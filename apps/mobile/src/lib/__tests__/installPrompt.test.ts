import { describe, expect, it, vi } from 'vitest';
import { InstallPromptStore } from '../installPrompt';

type Outcome = 'accepted' | 'dismissed';

/** Minimal BeforeInstallPromptEvent double that bubbles through EventTarget. */
function promptEvent(outcome: Outcome = 'accepted') {
  const event = new Event('beforeinstallprompt', { cancelable: true }) as Event & {
    prompt: ReturnType<typeof vi.fn>;
    userChoice: Promise<{ outcome: Outcome; platform: string }>;
  };
  event.prompt = vi.fn(async () => {});
  event.userChoice = Promise.resolve({ outcome, platform: 'web' });
  return event;
}

function makeStore(standalone = false) {
  const target = new EventTarget();
  const store = new InstallPromptStore({ target, standalone: () => standalone });
  store.attach();
  return { target, store };
}

describe('InstallPromptStore', () => {
  it('starts hidden and shows the install button after beforeinstallprompt', () => {
    const { target, store } = makeStore();
    expect(store.getSnapshot()).toEqual({ canInstall: false, installed: false });

    const listener = vi.fn();
    const unsubscribe = store.subscribe(listener);
    const event = promptEvent();
    target.dispatchEvent(event);

    expect(event.defaultPrevented).toBe(true);
    expect(store.getSnapshot()).toEqual({ canInstall: true, installed: false });
    expect(listener).toHaveBeenCalledTimes(1);

    // An identical state change does not notify again.
    target.dispatchEvent(promptEvent());
    expect(listener).toHaveBeenCalledTimes(1);
    unsubscribe();
  });

  it('prompts the browser and hides the button after the user accepts', async () => {
    const { target, store } = makeStore();
    const event = promptEvent('accepted');
    target.dispatchEvent(event);

    await expect(store.promptInstall()).resolves.toBe('accepted');
    expect(event.prompt).toHaveBeenCalledTimes(1);
    expect(store.getSnapshot()).toEqual({ canInstall: false, installed: true });

    // The deferred event is consumed: a second click cannot prompt again.
    await expect(store.promptInstall()).resolves.toBe('unavailable');
    expect(event.prompt).toHaveBeenCalledTimes(1);
  });

  it('keeps the app uninstalled and consumes the event when the user dismisses', async () => {
    const { target, store } = makeStore();
    const event = promptEvent('dismissed');
    target.dispatchEvent(event);

    await expect(store.promptInstall()).resolves.toBe('dismissed');
    expect(store.getSnapshot()).toEqual({ canInstall: false, installed: false });
    await expect(store.promptInstall()).resolves.toBe('unavailable');
  });

  it('treats a rejected prompt() as dismissed', async () => {
    const { target, store } = makeStore();
    const event = promptEvent('accepted');
    event.prompt = vi.fn(async () => {
      throw new Error('not allowed');
    });
    target.dispatchEvent(event);
    await expect(store.promptInstall()).resolves.toBe('dismissed');
    expect(store.getSnapshot()).toEqual({ canInstall: false, installed: false });
  });

  it('hides the button on appinstalled and ignores later prompts', async () => {
    const { target, store } = makeStore();
    target.dispatchEvent(promptEvent());
    expect(store.getSnapshot().canInstall).toBe(true);

    target.dispatchEvent(new Event('appinstalled'));
    expect(store.getSnapshot()).toEqual({ canInstall: false, installed: true });

    target.dispatchEvent(promptEvent());
    expect(store.getSnapshot()).toEqual({ canInstall: false, installed: true });
    await expect(store.promptInstall()).resolves.toBe('unavailable');
  });

  it('never offers installation when the app already runs standalone', async () => {
    const { target, store } = makeStore(true);
    expect(store.getSnapshot()).toEqual({ canInstall: false, installed: true });

    const event = promptEvent();
    target.dispatchEvent(event);
    expect(event.defaultPrevented).toBe(false);
    expect(store.getSnapshot()).toEqual({ canInstall: false, installed: true });
    await expect(store.promptInstall()).resolves.toBe('unavailable');
  });

  it('reference-counts attach/detach and stops listening after the last detach', () => {
    const { target, store } = makeStore();
    store.attach(); // second component attaches
    store.detach(); // first component detaches — still listening
    target.dispatchEvent(promptEvent());
    expect(store.getSnapshot().canInstall).toBe(true);

    store.reset();
    expect(store.getSnapshot()).toEqual({ canInstall: false, installed: false });

    store.detach(); // last listener gone
    target.dispatchEvent(promptEvent());
    expect(store.getSnapshot().canInstall).toBe(false);
  });

  it('is inert without a target (SSR / tests)', async () => {
    const store = new InstallPromptStore({ target: null, standalone: () => false });
    store.attach();
    store.detach();
    expect(store.getSnapshot()).toEqual({ canInstall: false, installed: false });
    await expect(store.promptInstall()).resolves.toBe('unavailable');
  });
});
