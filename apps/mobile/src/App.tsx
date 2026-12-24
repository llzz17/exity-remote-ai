import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { ApprovalModal } from './components/ApprovalModal';
import { Header } from './components/Header';
import { TabBar, type TabKey } from './components/TabBar';
import { ToastHost } from './components/Toasts';
import { extractPairingCode } from './lib/crypto';
import { PairingScreen } from './screens/PairingScreen';
import { ExityProvider, useAiChat, useExity } from './state/ExityProvider';
import { AITab } from './tabs/AITab';
import { DesktopTab } from './tabs/DesktopTab';
import { FilesTab } from './tabs/FilesTab';

/**
 * Keeps the app shell glued to the visual viewport so the on-screen keyboard
 * (iOS Safari, Chrome Android) never hides the AI composer or the virtual
 * keyboard dock.
 */
function useVisualViewport(): void {
  useEffect(() => {
    const root = document.documentElement;
    const viewport = window.visualViewport;
    const update = () => {
      const height = viewport ? viewport.height : window.innerHeight;
      const top = viewport ? viewport.offsetTop : 0;
      const keyboard = viewport ? Math.max(0, window.innerHeight - height - top) : 0;
      root.style.setProperty('--app-height', `${Math.round(height)}px`);
      root.style.setProperty('--vv-top', `${Math.max(0, Math.round(top))}px`);
      root.style.setProperty('--kb', `${Math.round(keyboard)}px`);
    };
    update();
    viewport?.addEventListener('resize', update);
    viewport?.addEventListener('scroll', update);
    window.addEventListener('resize', update);
    window.addEventListener('orientationchange', update);
    return () => {
      viewport?.removeEventListener('resize', update);
      viewport?.removeEventListener('scroll', update);
      window.removeEventListener('resize', update);
      window.removeEventListener('orientationchange', update);
    };
  }, []);
}

function Shell() {
  const { state } = useExity();
  const { live } = useAiChat();
  const [tab, setTab] = useState<TabKey>('desktop');
  useVisualViewport();

  const hasCreds = state.creds !== null;

  // Already paired → a stale `#pair=…` fragment in the address bar is never needed.
  useEffect(() => {
    if (!hasCreds) return;
    try {
      if (extractPairingCode(window.location.hash)) {
        history.replaceState(null, '', location.pathname + location.search);
      }
    } catch {
      /* ignore */
    }
  }, [hasCreds]);

  if (!hasCreds) {
    return <PairingScreen />;
  }

  const aiBusy = live.activeRequestId !== null || state.ai.busy;

  return (
    <div className="app-shell">
      <div className="app-bg" aria-hidden="true" />
      <Header />
      <main className="app-main">
        <DesktopTab active={tab === 'desktop'} />
        <AITab active={tab === 'ai'} />
        <FilesTab active={tab === 'files'} />
      </main>
      <TabBar active={tab} onChange={setTab} aiBusy={aiBusy} />
      {/* Portaled to <body>: the app shell creates its own stacking context, so
          overlays inside it would sit below dialogs/sheets that are portaled out. */}
      {createPortal(<ApprovalModal />, document.body)}
      {createPortal(<ToastHost />, document.body)}
    </div>
  );
}

export default function App() {
  return (
    <ExityProvider>
      <Shell />
    </ExityProvider>
  );
}
