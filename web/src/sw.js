// PackCheck service worker (M6b, QUALITY_BAR). A template: the build (vite.config.js, plugin
// `serviceWorker`) fills in __PRECACHE__ and __VERSION__ and writes it to dist/sw.js. Never
// imported by the app.
//
// What it caches, and why:
//   * the app SHELL of this build (HTML, JS, CSS, font, icons), all at install, so the app
//     opens with no network and a cached page can never point at chunks that aren't cached;
//   * other same-site hashed assets (the barcode decoder, only when someone scans) on first use.
// What it never touches: product data. Supabase is another origin, so those requests go straight
// to the network as if there were no service worker: data is always live, never a stale copy.
//
// Updates: a deploy changes this file (new __VERSION__). The browser installs it in the
// background; it takes over once every old tab is closed (no skipWaiting), so a tab that is open
// during a deploy keeps loading the chunks it was built with. Old caches are deleted then.

const VERSION = '__VERSION__';
const SHELL = `packcheck-shell-${VERSION}`;
const RUNTIME = `packcheck-runtime-${VERSION}`;
const PRECACHE = __PRECACHE__;
const PAGE_TIMEOUT_MS = 3000; // slow phone network: show the cached shell instead of waiting

// Install: fetch the whole shell fresh (cache: 'reload' skips the HTTP cache), check every
// response, and only then store any of it. A deploy landing mid-install, or a host answering a
// missing file with its home page (200, text/html), fails the install instead of caching a page
// whose chunks are HTML (M6b review); the browser simply tries again on the next visit.
self.addEventListener('install', (event) => {
  event.waitUntil(
    (async () => {
      const responses = await Promise.all(
        PRECACHE.map(async (path) => {
          const res = await fetch(new Request(path, { cache: 'reload' }));
          if (!cacheable(res, path)) throw new Error(`precache: bad response for ${path}`);
          return [path, res];
        }),
      );
      const cache = await caches.open(SHELL);
      await Promise.all(responses.map(([path, res]) => cache.put(path, res)));
    })(),
  );
});

/** A response worth keeping: a real 200 for this URL, and HTML only where HTML is expected. */
function cacheable(res, path) {
  if (!res.ok || res.redirected || res.type === 'opaque') return false;
  const html = (res.headers.get('content-type') ?? '').includes('text/html');
  return path === '/' ? html : !html;
}

self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      for (const key of await caches.keys()) {
        if (key.startsWith('packcheck-') && key !== SHELL && key !== RUNTIME) await caches.delete(key);
      }
      await self.clients.claim(); // a first visit is offline-ready without a reload
    })(),
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  const url = new URL(req.url);
  if (req.method !== 'GET' || url.origin !== self.location.origin) return; // Supabase: untouched
  if (req.mode === 'navigate') {
    event.respondWith(page(req));
  } else if (url.pathname.startsWith('/assets/') || PRECACHE.includes(url.pathname)) {
    event.respondWith(cacheFirst(event, req, url.pathname));
  }
});

// Pages: the network first (a fresh deploy shows at once), the cached shell when offline or slow.
// Every route is the one index.html ("/"): the router reads the #hash.
async function page(req) {
  const network = fetch(req);
  network.catch(() => {}); // if the cache answers first, a later network failure isn't an error
  try {
    return await Promise.race([
      network,
      new Promise((_, reject) => setTimeout(() => reject(new Error('slow')), PAGE_TIMEOUT_MS)),
    ]);
  } catch {
    const cached = await caches.match('/', { cacheName: SHELL, ignoreVary: true });
    // no shell cached (storage evicted): wait for the slow network instead of failing at 3 s
    return cached ?? network;
  }
}

// Hashed files never change under the same name, so a cached copy is always right.
// ignoreVary: the page asks for scripts, CSS and the font with an Origin header (crossorigin), the
// install-time copy had none, and a server answering `Vary: Origin` would make every lookup miss
// offline. Same bytes whoever asks, so Vary carries no meaning here.
async function cacheFirst(event, req, path) {
  const hit = await caches.match(req, { ignoreVary: true });
  if (hit) return hit;
  const res = await fetch(req);
  if (cacheable(res, path)) {
    const copy = res.clone();
    // kept alive until stored; a full disk only means no copy, never a failed page
    event.waitUntil(
      caches
        .open(RUNTIME)
        .then((cache) => cache.put(req, copy))
        .catch(() => {}),
    );
  }
  return res;
}
