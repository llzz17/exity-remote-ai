import { createRoot } from 'react-dom/client';

// Bundled fonts (no external CDN): Manrope for UI, JetBrains Mono for technical text.
import '@fontsource/manrope/cyrillic-400.css';
import '@fontsource/manrope/latin-400.css';
import '@fontsource/manrope/cyrillic-500.css';
import '@fontsource/manrope/latin-500.css';
import '@fontsource/manrope/cyrillic-600.css';
import '@fontsource/manrope/latin-600.css';
import '@fontsource/manrope/cyrillic-700.css';
import '@fontsource/manrope/latin-700.css';
import '@fontsource/manrope/cyrillic-800.css';
import '@fontsource/manrope/latin-800.css';
import '@fontsource/jetbrains-mono/cyrillic-400.css';
import '@fontsource/jetbrains-mono/latin-400.css';
import '@fontsource/jetbrains-mono/cyrillic-500.css';
import '@fontsource/jetbrains-mono/latin-500.css';
import '@fontsource/jetbrains-mono/cyrillic-600.css';
import '@fontsource/jetbrains-mono/latin-600.css';

import './styles/index.css';
import App from './App';
import { installPromptStore } from './lib/installPrompt';

const container = document.getElementById('root');
if (!container) {
  throw new Error('EXITY: #root element is missing');
}

createRoot(container).render(<App />);

// Attach before the first render so Chrome's deferred `beforeinstallprompt`
// event (Android/desktop) is captured no matter which screen opens first.
installPromptStore.attach();

// App-shell service worker (production builds only).
if (import.meta.env.PROD && 'serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(() => {
      /* offline shell is a progressive enhancement */
    });
  });
}
