/* Mini App navigation is network-first. The no-connection page is standalone:
 * it never combines an old shell with assets from a newer deployment, and
 * launch URLs, app responses and account data never enter CacheStorage.
 */
const ROOT = new URL(self.registration.scope);
const LEGACY_SHELL_CACHE = /^infragram-shell-v[0-9]+$/;
const OFFLINE_RETRY = 'document.getElementById("retry").onclick = () => location.reload();';
const OFFLINE_RETRY_HASH = 'zBda4fRx0C9tN3ZyA+tsIEjlSkcI5/aywjr0VuXwZwA=';
const OFFLINE_PAGE = `<!doctype html>
<html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Infragram · Нет связи</title>
<style>
:root { color-scheme: light dark; font: 1rem system-ui, sans-serif; }
body { margin: 0; min-height: 100vh; display: grid; place-items: center; }
main { width: min(100% - 2rem, 28rem); }
button { font: inherit; padding-inline: 1rem; min-height: 44px; }
</style>
<main>
  <h1>Нет связи с Infragram</h1>
  <p>Для открытия приложения нужно подключение к интернету. Когда связь появится, попробуйте снова.</p>
  <button type="button" id="retry">Повторить</button>
</main><script>${OFFLINE_RETRY}</script></html>`;

self.addEventListener('install', function (e) {
  e.waitUntil(self.skipWaiting());
});

self.addEventListener('activate', function (e) {
  e.waitUntil(
    Promise.resolve().then(function () {
      return caches.keys();
    }).catch(function () { return []; }).then(function (keys) {
      // If storage is unavailable, the network-only worker can still take over.
      // An undeleted slot is never read by this worker.
      return Promise.all(keys.filter(function (key) {
        return LEGACY_SHELL_CACHE.test(key);
      }).map(function (key) {
        return Promise.resolve().then(function () { return caches.delete(key); })
          .catch(function () { return false; });
      }));
    }).then(function () { return self.clients.claim(); })
  );
});

self.addEventListener('fetch', function (e) {
  const req = e.request;
  if (req.method !== 'GET' || req.mode !== 'navigate' || req.headers.has('Authorization')) return;
  const url = new URL(req.url);
  if (url.origin !== ROOT.origin || url.pathname !== ROOT.pathname) return;

  e.respondWith(fetch(req).catch(function () {
    return new Response(OFFLINE_PAGE, { status: 503, headers: {
      'Content-Type': 'text/html; charset=utf-8',
      'Cache-Control': 'no-store',
      'Content-Security-Policy': `default-src 'none'; script-src 'sha256-${OFFLINE_RETRY_HASH}'; style-src 'unsafe-inline'; base-uri 'none'`,
      'Referrer-Policy': 'no-referrer',
    }});
  }));
});
