/* Public Mini App shell only. Online responses remain network-first.
 * The install-time shell is fetched without credentials so launch navigation
 * can fall back offline without persisting a user-specific response or URL.
 */
const CACHE = 'infragram-shell-v4';
const ROOT = new URL(self.registration.scope);
const SHELL = ['.', 'manifest.webmanifest', 'telegram-web-app.js',
               'icon.svg', 'icon-maskable.svg'];
const OWN_VERSION = /^infragram-shell-v[0-9]+$/;

function cacheable(resp) {
  if (!resp || resp.status !== 200 || resp.type !== 'basic' || resp.redirected) return false;
  const control = resp.headers.get('Cache-Control') || '';
  const vary = resp.headers.get('Vary') || '';
  return !/(?:^|,)\s*(?:private|no-store)\b/i.test(control) &&
    !/(?:^|,)\s*(?:cookie|authorization|\*)\s*(?:,|$)/i.test(vary);
}

function publicAsset(url) {
  const path = url.pathname.slice(ROOT.pathname.length);
  const versioned = !url.search || /^\?v=[a-z0-9._-]{1,64}$/i.test(url.search);
  return versioned && path !== 'sw.js' && (
    SHELL.includes(path) ||
    /^(?:screens\/)?[a-z0-9_-]+\.(?:js|css|svg)$/i.test(path) ||
    /^lazy\/[0-9a-f]{16}\.js$/.test(path)
  );
}

self.addEventListener('install', function (e) {
  self.skipWaiting();
  e.waitUntil(caches.open(CACHE).then(function (c) {
    return Promise.all(SHELL.map(async function (name) {
      const url = new URL(name, ROOT).href;
      try {
        const response = await fetch(url, { credentials: 'omit', cache: 'no-cache' });
        if (cacheable(response)) await c.put(url, response);
      } catch (_) { /* installation works even if one asset is unavailable */ }
    }));
  }));
});

self.addEventListener('activate', function (e) {
  e.waitUntil(
    caches.keys().then(function (keys) {
      return Promise.all(keys
        .filter(function (key) { return key !== CACHE && OWN_VERSION.test(key); })
        .map(function (key) { return caches.delete(key); }));
    }).then(function () { return self.clients.claim(); })
  );
});

self.addEventListener('fetch', function (e) {
  const req = e.request;
  if (req.method !== 'GET' || req.headers.has('Authorization')) return;
  const url = new URL(req.url);
  if (url.origin !== ROOT.origin || !url.pathname.startsWith(ROOT.pathname) ||
      url.pathname.includes('/api/')) return;
  const navigation = req.mode === 'navigate' && url.pathname === ROOT.pathname;
  if (!navigation && !publicAsset(url)) return;

  let saved = Promise.resolve();
  const response = fetch(req).then(function (resp) {
    if (!navigation && cacheable(resp)) {
      const copy = resp.clone();
      saved = caches.open(CACHE).then(function (c) { return c.put(req, copy); }).catch(function () {});
    }
    return resp;
  }).catch(async function () {
    try {
      const c = await caches.open(CACHE);
      const hit = await c.match(navigation ? ROOT.href : req);
      if (hit) return hit;
    } catch (_) { /* the cache may be unavailable, too */ }
    return new Response('Offline', { status: 503, headers: { 'Content-Type': 'text/plain' } });
  });
  e.respondWith(response);
  e.waitUntil(response.then(function () { return saved; }));
});
