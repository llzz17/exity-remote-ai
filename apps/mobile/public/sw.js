/* EXITY Remote AI — app-shell service worker.
 * Strategy:
 *   - /api/* and /ws are never touched (relay + WebSocket).
 *   - Same-origin /assets/* (hashed by Vite) are cache-first and fill the cache at runtime.
 *   - Static shell files (/, /index.html, manifest, icons) are network-first with cache fallback,
 *     so a fresh deploy is picked up as soon as the network answers.
 *   - Navigations: network-first, falling back to the cached /index.html when offline.
 */
const VERSION = 'exity-mobile-v2';
const SHELL_CACHE = `${VERSION}-shell`;
const ASSET_CACHE = `${VERSION}-assets`;

const SHELL_FILES = [
  '/',
  '/index.html',
  '/manifest.webmanifest',
  '/favicon.svg',
  '/apple-touch-icon.png',
  '/icons/icon-192.png',
  '/icons/icon-512.png',
  '/icons/icon-maskable-192.png',
  '/icons/icon-maskable-512.png',
];

function isBypassed(url) {
  return (
    url.origin !== self.location.origin ||
    url.pathname.startsWith('/api/') ||
    url.pathname === '/api' ||
    url.pathname === '/ws' ||
    url.pathname.startsWith('/ws/')
  );
}

self.addEventListener('install', (event) => {
  event.waitUntil(
    (async () => {
      const cache = await caches.open(SHELL_CACHE);
      await Promise.all(
        SHELL_FILES.map(async (file) => {
          try {
            const request = new Request(file, { cache: 'reload' });
            const response = await fetch(request);
            if (response && response.ok) await cache.put(file, response);
          } catch {
            /* a single missing shell file must not abort installation */
          }
        }),
      );
      await self.skipWaiting();
    })(),
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      const keys = await caches.keys();
      await Promise.all(
        keys
          .filter((key) => key.startsWith('exity-mobile-') && key !== SHELL_CACHE && key !== ASSET_CACHE)
          .map((key) => caches.delete(key)),
      );
      await self.clients.claim();
    })(),
  );
});

self.addEventListener('message', (event) => {
  if (event.data && event.data.type === 'SKIP_WAITING') {
    self.skipWaiting();
  }
});

async function networkFirst(request, cacheKey) {
  const cache = await caches.open(SHELL_CACHE);
  try {
    const fresh = await fetch(request, { cache: 'no-store' });
    if (fresh && fresh.ok) {
      cache.put(cacheKey || request, fresh.clone()).catch(() => {});
    }
    return fresh;
  } catch (error) {
    const cached = await cache.match(cacheKey || request, { ignoreSearch: true });
    if (cached) return cached;
    throw error;
  }
}

async function cacheFirstAsset(request) {
  const cache = await caches.open(ASSET_CACHE);
  const cached = await cache.match(request);
  if (cached) return cached;
  const fresh = await fetch(request);
  if (fresh && fresh.ok) {
    cache.put(request, fresh.clone()).catch(() => {});
  }
  return fresh;
}

self.addEventListener('fetch', (event) => {
  const { request } = event;
  if (request.method !== 'GET') return;

  let url;
  try {
    url = new URL(request.url);
  } catch {
    return;
  }
  if (isBypassed(url)) return;

  // Client-side navigations (start_url, deep links, hash links): always the SPA shell.
  if (request.mode === 'navigate') {
    event.respondWith(
      networkFirst(request, '/index.html').catch(
        async () =>
          (await caches.match('/index.html')) ||
          (await caches.match('/')) ||
          new Response('EXITY Remote AI', {
            status: 503,
            headers: { 'Content-Type': 'text/plain; charset=utf-8' },
          }),
      ),
    );
    return;
  }

  if (url.pathname.startsWith('/assets/')) {
    event.respondWith(
      cacheFirstAsset(request).catch(async () => {
        const cached = await caches.match(request);
        if (cached) return cached;
        return new Response('', { status: 504, statusText: 'Offline' });
      }),
    );
    return;
  }

  if (SHELL_FILES.includes(url.pathname)) {
    event.respondWith(networkFirst(request));
  }
});
