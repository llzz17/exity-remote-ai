/**
 * PWA install prompt support (Android Chrome / desktop Chromium).
 *
 * Chrome fires `beforeinstallprompt` when the app is installable (HTTPS,
 * manifest with icons, service worker). The event is deferred and exposed via
 * a tiny external store so a UI button can call `prompt()` inside a user
 * gesture. `appinstalled` (or display-mode standalone) hides the button.
 *
 * iOS Safari never fires `beforeinstallprompt` (nor do Firefox/desktop
 * Safari), so `canInstall` simply stays false there and the pairing screen
 * shows the platform-specific manual instructions instead.
 */
import { useEffect, useSyncExternalStore } from 'react';
import { isStandalone } from './platform';

export type InstallOutcome = 'accepted' | 'dismissed' | 'unavailable';

/** Minimal shape of Chrome's BeforeInstallPromptEvent. */
export interface InstallPromptEvent extends Event {
  prompt: () => Promise<void>;
  readonly userChoice: Promise<{ outcome: 'accepted' | 'dismissed'; platform?: string }>;
}

export interface InstallPromptState {
  /** The browser offered an install prompt and the app is not installed yet. */
  canInstall: boolean;
  /** The app is installed (standalone) or was installed during this session. */
  installed: boolean;
}

export interface InstallPromptStoreOptions {
  /** Event target that receives `beforeinstallprompt` / `appinstalled` (window). */
  target?: EventTarget | null;
  /** Standalone probe — injectable for tests. */
  standalone?: () => boolean;
}

type Listener = () => void;

export class InstallPromptStore {
  private readonly target: EventTarget | null;
  private readonly standalone: () => boolean;
  private listeners = new Set<Listener>();
  private deferred: InstallPromptEvent | null = null;
  private installedInSession = false;
  private attachCount = 0;
  private snapshot: InstallPromptState;

  constructor(options: InstallPromptStoreOptions = {}) {
    this.target = options.target ?? (typeof window !== 'undefined' ? window : null);
    this.standalone = options.standalone ?? isStandalone;
    this.snapshot = this.computeSnapshot();
  }

  subscribe = (listener: Listener): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  getSnapshot = (): InstallPromptState => this.snapshot;

  /**
   * Starts listening to the browser events. Reference-counted, so several
   * components may attach and detach independently.
   */
  attach(): void {
    if (!this.target) return;
    this.attachCount += 1;
    if (this.attachCount > 1) return;
    this.target.addEventListener('beforeinstallprompt', this.onBeforeInstallPrompt);
    this.target.addEventListener('appinstalled', this.onAppInstalled);
    this.refresh();
  }

  detach(): void {
    if (!this.target || this.attachCount === 0) return;
    this.attachCount -= 1;
    if (this.attachCount > 0) return;
    this.target.removeEventListener('beforeinstallprompt', this.onBeforeInstallPrompt);
    this.target.removeEventListener('appinstalled', this.onAppInstalled);
  }

  /**
   * Shows the browser install dialog. Must be called from a user gesture.
   * The deferred event can only be used once, so it is consumed either way.
   */
  async promptInstall(): Promise<InstallOutcome> {
    const event = this.deferred;
    if (!event || this.computeSnapshot().installed) {
      this.deferred = null;
      this.refresh();
      return 'unavailable';
    }
    this.deferred = null;
    this.refresh();
    try {
      await event.prompt();
      const choice = await event.userChoice;
      if (choice && choice.outcome === 'accepted') {
        this.installedInSession = true;
        this.refresh();
        return 'accepted';
      }
      return 'dismissed';
    } catch {
      return 'dismissed';
    }
  }

  /** Re-evaluates the standalone/installed state (e.g. after a display-mode change). */
  refresh(): void {
    const next = this.computeSnapshot();
    if (next.canInstall === this.snapshot.canInstall && next.installed === this.snapshot.installed) return;
    this.snapshot = next;
    this.listeners.forEach((listener) => {
      try {
        listener();
      } catch {
        /* listeners must never break the store */
      }
    });
  }

  /** Clears the deferred event and the session install flag (tests / re-pairing). */
  reset(): void {
    this.deferred = null;
    this.installedInSession = false;
    this.refresh();
  }

  private computeSnapshot(): InstallPromptState {
    let standalone = false;
    try {
      standalone = this.standalone() === true;
    } catch {
      standalone = false;
    }
    const installed = standalone || this.installedInSession;
    return { canInstall: this.deferred !== null && !installed, installed };
  }

  private onBeforeInstallPrompt = (event: Event): void => {
    // An installed app must never offer installation again.
    if (this.computeSnapshot().installed) return;
    // Keep Chrome's own mini-infobar from competing with our explicit button.
    if (typeof event.preventDefault === 'function') event.preventDefault();
    this.deferred = event as InstallPromptEvent;
    this.refresh();
  };

  private onAppInstalled = (): void => {
    this.deferred = null;
    this.installedInSession = true;
    this.refresh();
  };
}

/** App-wide singleton: attached early in main.tsx so the event is never missed. */
export const installPromptStore = new InstallPromptStore();

export interface UseInstallPromptResult extends InstallPromptState {
  promptInstall: () => Promise<InstallOutcome>;
}

/**
 * Subscribes a component to the install prompt state. Components use the
 * app-wide singleton; tests may pass their own store.
 */
export function useInstallPrompt(store: InstallPromptStore = installPromptStore): UseInstallPromptResult {
  const snapshot = useSyncExternalStore(store.subscribe, store.getSnapshot, store.getSnapshot);
  useEffect(() => {
    store.attach();
    return () => store.detach();
  }, [store]);
  return { ...snapshot, promptInstall: () => store.promptInstall() };
}
