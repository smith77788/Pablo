/* Service worker Infragram (16.12.2026: офлайн-страница из #559 + кэш
 * неизменяемых файлов из #610).
 *
 * 1. Переход на страницу мини-аппа — только сеть. Без связи воркер отдаёт
 *    отдельную страницу «Нет связи» со своим кодом и CSP: старая оболочка
 *    никогда не смешивается с файлами нового деплоя, а адрес запуска
 *    (?startapp=…, #tgWebAppData…) и ответы приложения в CacheStorage не
 *    попадают.
 *
 * 2. Неизменяемые файлы — ленивые куски `lazy/<хэш>.js` и файлы с версией
 *    `?v=<отпечаток>` (services/miniapp_lazy.py, miniapp_assets.py) — кэш-первым
 *    в ASSETS. Адрес меняется вместе с содержимым, поэтому взятый раз файл
 *    больше не идёт в сеть даже на плохой связи, а смешать версии нельзя:
 *    страница просит ровно тот адрес, с которым собрана. Новая версия файла
 *    вытесняет старую того же пути, всего не больше MAX_ASSETS записей.
 *    В ASSETS только общий для всех код, никаких данных аккаунта.
 *
 * API (/api/*), всё, кроме GET, запросы с Authorization и чужие адреса воркер
 * не трогает. Старые кэши оболочки infragram-shell-vN удаляются при активации.
 */
const ROOT = new URL(self.registration.scope);
const LEGACY_SHELL_CACHE = /^infragram-shell-v[0-9]+$/;
const ASSETS = 'infragram-assets-v1';
const MAX_ASSETS = 240;
const LAZY_RE = /\/lazy\/[0-9a-f]{16}\.js$/;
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
      // Хранилище недоступно — воркер всё равно берёт управление: старый слот
      // этот воркер никогда не читает.
      return Promise.all(keys.filter(function (key) {
        return LEGACY_SHELL_CACHE.test(key);
      }).map(function (key) {
        return Promise.resolve().then(function () { return caches.delete(key); })
          .catch(function () { return false; });
      }));
    }).then(function () { return self.clients.claim(); })
  );
});

function isImmutable(url) {
  return LAZY_RE.test(url.pathname) || url.searchParams.has('v');
}

// Положить неизменяемый файл и прибрать: старые версии того же пути и
// всё, что сверх MAX_ASSETS (Cache.keys() отдаёт в порядке добавления).
function putAsset(req, resp) {
  return caches.open(ASSETS).then(function (c) {
    return c.put(req, resp).then(function () { return c.keys(); }).then(function (keys) {
      const path = new URL(req.url).pathname;
      const drop = [];
      const rest = [];
      keys.forEach(function (k) {
        const u = new URL(k.url);
        if (u.pathname === path && k.url !== req.url) drop.push(k);
        else rest.push(k);
      });
      while (rest.length > MAX_ASSETS) drop.push(rest.shift());
      return Promise.all(drop.map(function (k) { return c.delete(k); }));
    });
  }).catch(function () {});
}

function offlinePage() {
  return new Response(OFFLINE_PAGE, { status: 503, headers: {
    'Content-Type': 'text/html; charset=utf-8',
    'Cache-Control': 'no-store',
    'Content-Security-Policy': `default-src 'none'; script-src 'sha256-${OFFLINE_RETRY_HASH}'; style-src 'unsafe-inline'; base-uri 'none'`,
    'Referrer-Policy': 'no-referrer',
  }});
}

self.addEventListener('fetch', function (e) {
  const req = e.request;
  if (req.method !== 'GET' || req.headers.has('Authorization')) return;
  const url = new URL(req.url);
  if (url.origin !== ROOT.origin) return;               // чужие адреса — мимо
  if (url.pathname.indexOf('/api/') !== -1) return;     // API — всегда живьём

  if (req.mode !== 'navigate' && isImmutable(url)) {
    e.respondWith(
      caches.open(ASSETS).then(function (c) { return c.match(req); })
        .catch(function () { return null; })
        .then(function (hit) {
          if (hit) return hit;
          return fetch(req).then(function (resp) {
            if (resp && resp.status === 200 && resp.type === 'basic') {
              e.waitUntil(putAsset(req, resp.clone()));
            }
            return resp;   // офлайн — честная ошибка сети, загрузчик лечит себя
          });
        })
    );
    return;
  }

  if (req.mode !== 'navigate' || url.pathname !== ROOT.pathname) return;
  e.respondWith(fetch(req).catch(offlinePage));
});
