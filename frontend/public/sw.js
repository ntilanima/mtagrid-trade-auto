/* Service worker for the MtaaGrid Auto console.
 *
 * The rule that matters: this worker must never hold an authenticated response.
 * A trading console cached on a shared phone would be a data leak, and a stale
 * balance presented as current would be worse than no balance at all.
 *
 *   /api/*, /metrics, /health*, /livez, /ready   -> never touched, never cached
 *   anything with Authorization / X-API-Key       -> never touched, never cached
 *   non-GET                                        -> never touched
 *   navigations                                    -> network first, offline page
 *   /app/assets/* (content-hashed by Vite)         -> cache first
 */

const VERSION = 'mt5-console-v1';
const SHELL = `${VERSION}-shell`;
const ASSETS = `${VERSION}-assets`;

const OFFLINE_URL = '/app/offline.html';

/*: Paths that carry data. Never cache, never serve from cache. */
const PRIVATE_PREFIXES = ['/api/', '/metrics', '/health', '/livez', '/ready', '/docs'];

function isPrivate(url) {
  return PRIVATE_PREFIXES.some(
    (prefix) => url.pathname === prefix || url.pathname.startsWith(prefix)
  );
}

function hasCredentials(request) {
  return Boolean(
    request.headers.get('authorization') || request.headers.get('x-api-key')
  );
}

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(SHELL).then((cache) => cache.addAll(['/app/', OFFLINE_URL])).then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((key) => key !== SHELL && key !== ASSETS)
            .map((key) => caches.delete(key))
        )
      )
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (request.method !== 'GET') return;

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  /* Refuse to touch anything that could hold account data. */
  if (isPrivate(url) || hasCredentials(request)) return;

  if (request.mode === 'navigate') {
    event.respondWith(
      fetch(request)
        .then((response) => {
          const copy = response.clone();
          caches.open(SHELL).then((cache) => cache.put('/app/', copy));
          return response;
        })
        .catch(async () => {
          const cached = await caches.match('/app/');
          return cached || caches.match(OFFLINE_URL);
        })
    );
    return;
  }

  if (url.pathname.startsWith('/app/')) {
    event.respondWith(
      caches.match(request).then(
        (cached) =>
          cached ||
          fetch(request).then((response) => {
            if (response.ok && response.type === 'basic') {
              const copy = response.clone();
              caches.open(ASSETS).then((cache) => cache.put(request, copy));
            }
            return response;
          })
      )
    );
  }
});

/* The console can ask the worker to drop everything, e.g. after a sign-out. */
self.addEventListener('message', (event) => {
  if (event.data === 'clear-caches') {
    event.waitUntil(
      caches.keys().then((keys) => Promise.all(keys.map((key) => caches.delete(key))))
    );
  }
});
