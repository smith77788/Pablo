/* Service worker Infragram — ради установки как приложение и работы оболочки
 * офлайн.
 *
 * Два кэша с разными правилами (16.12.2026):
 *
 * 1. Оболочка (CACHE) — страница, манифест, SDK Telegram, значки и файлы без
 *    версии в адресе. Сеть-первым: мини-апп деплоится часто, показывать свежий
 *    интерфейс важнее; кэш — только запасной аэродром офлайн. Ключ — адрес БЕЗ
 *    строки запроса: Telegram открывает страницу с разными параметрами
 *    (?startapp=…, #tgWebAppData…), и раньше каждый вариант ложился в кэш
 *    отдельной копией страницы.
 *
 * 2. Неизменяемые файлы (ASSETS) — ленивые куски `lazy/<хэш>.js` и файлы с
 *    версией `?v=<отпечаток>` (services/miniapp_lazy.py, miniapp_assets.py).
 *    Адрес меняется вместе с содержимым, поэтому кэш-первым: взятый раз файл
 *    больше не идёт в сеть даже на плохой связи. Раньше эти ответы тоже
 *    складывались в общий кэш, и КАЖДЫЙ деплой добавлял новые копии кусков и
 *    скриптов, а старые не удалялись никогда — хранилище телефона росло без
 *    предела. Теперь: новая версия файла вытесняет старую версию того же
 *    пути, а всего в кэше не больше MAX_ASSETS записей (старые — первыми).
 *
 * Запросы к API (/api/*) и всё, кроме GET, НЕ трогаем — данные всегда живые.
 * Офлайн-запасная страница отдаётся только на переход по странице: кусок
 * кода, получивший вместо себя HTML, упал бы синтаксической ошибкой.
 */
const CACHE = 'infragram-shell-v6';
const ASSETS = 'infragram-assets-v1';
const MAX_ASSETS = 240;
const SHELL = ['.', 'manifest.webmanifest', 'telegram-web-app.js',
               'icon.svg', 'icon-maskable.svg'];
const LAZY_RE = /\/lazy\/[0-9a-f]{16}\.js$/;

self.addEventListener('install', function (e) {
  self.skipWaiting();
  e.waitUntil(caches.open(CACHE).then(function (c) {
    return Promise.all(SHELL.map(function (u) {
      return c.add(u).catch(function () {});   // один сбой не валит установку
    }));
  }));
});

self.addEventListener('activate', function (e) {
  e.waitUntil(
    caches.keys().then(function (keys) {
      return Promise.all(keys.map(function (k) {
        return (k === CACHE || k === ASSETS) ? null : caches.delete(k);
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

function shellKey(url) {
  return url.origin + url.pathname;
}

self.addEventListener('fetch', function (e) {
  const req = e.request;
  if (req.method !== 'GET') return;                 // мутации — только по сети
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;  // чужие адреса — мимо
  if (url.pathname.indexOf('/api/') !== -1) return;  // API — всегда живьём

  if (isImmutable(url)) {
    e.respondWith(
      caches.open(ASSETS).then(function (c) { return c.match(req); }).then(function (hit) {
        if (hit) return hit;
        return fetch(req).then(function (resp) {
          if (resp && resp.status === 200 && resp.type === 'basic') {
            const copy = resp.clone();
            e.waitUntil(putAsset(req, copy));
          }
          return resp;
        });
      })
    );
    return;
  }

  const nav = req.mode === 'navigate';
  const key = shellKey(url);
  e.respondWith(
    fetch(req).then(function (resp) {
      // Свежая копия оболочки — для офлайна. Страница ложится под адрес
      // области воркера ('.'), остальное — под адрес без строки запроса.
      if (resp && resp.status === 200 && resp.type === 'basic') {
        const copy = resp.clone();
        e.waitUntil(caches.open(CACHE).then(function (c) {
          return c.put(nav ? self.registration.scope : key, copy);
        }).catch(function () {}));
      }
      return resp;
    }).catch(function (err) {
      return caches.open(CACHE).then(function (c) {
        return c.match(nav ? self.registration.scope : key).then(function (hit) {
          if (hit) return hit;
          if (nav) return c.match(self.registration.scope);
          throw err;   // не страница: честная ошибка сети, а не HTML вместо кода
        });
      }).then(function (hit) {
        if (hit) return hit;
        throw err;
      });
    })
  );
});
