"""Service worker: кэш не растёт без предела, неизменяемые файлы — из кэша.

До 16.12.2026 воркер складывал в ОДИН кэш каждый ответ GET: ленивые куски
`lazy/<хэш>.js` и скрипты с версией `?v=<отпечаток>`. Их адрес меняется на
каждом деплое, а старые копии не удалялись никогда (имя кэша не менялось
неделями) — хранилище телефона росло с каждой выкладкой. Ещё два изъяна:
неизменяемый файл шёл сеть-первым и на плохой связи ждал сеть, а офлайн на
запрос куска кода воркер отвечал HTML страницы — скрипт падал синтаксической
ошибкой вместо честной ошибки сети, по которой загрузчик лечит себя.

Проверка — настоящий mini_app/sw.js в node с поддельными caches/fetch: это
поведение, а не поиск строк в исходнике.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

SW = Path(__file__).resolve().parents[1] / "mini_app" / "sw.js"

_HARNESS = r"""
const vm = require('vm');
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const ORIGIN = 'https://app.test';
const SCOPE = ORIGIN + '/miniapp/';
const stores = new Map();               // имя кэша -> Map(url -> ответ)
let online = true, netCalls = [];
function resp(body, status) {
  return { body, status: status || 200, type: 'basic', clone() { return resp(body, status); } };
}
function keyOf(r) { return typeof r === 'string' ? new URL(r, SCOPE).href : r.url; }
function store(name) {
  if (!stores.has(name)) stores.set(name, new Map());
  const m = stores.get(name);
  return {
    async put(r, v) { const k = keyOf(r); m.delete(k); m.set(k, v); },
    async match(r) { return m.get(keyOf(r)); },
    async keys() { return [...m.keys()].map(url => ({ url })); },
    async delete(r) { return m.delete(keyOf(r)); },
    async add(u) { const k = keyOf(u); m.set(k, resp('shell:' + k)); },
  };
}
const caches = {
  async open(n) { return store(n); },
  async keys() { return [...stores.keys()]; },
  async delete(n) { return stores.delete(n); },
};
async function fetchFake(req) {
  netCalls.push(req.url);
  if (!online) throw new TypeError('offline');
  return resp('net:' + req.url);
}
const handlers = {};
const self = {
  location: new URL(SCOPE + 'sw.js'),
  registration: { scope: SCOPE },
  addEventListener(t, f) { handlers[t] = f; },
  skipWaiting() {}, clients: { claim: async () => {} },
};
vm.runInNewContext(src, { self, caches, fetch: fetchFake, URL, Promise, console, Response });

async function get(path, mode) {
  const req = { url: new URL(path, SCOPE).href, method: 'GET', mode: mode || 'no-cors',
                headers: { has() { return false; } } };
  let p = null; const waits = [];
  handlers.fetch({ request: req, respondWith(x) { p = x; }, waitUntil(x) { waits.push(x); } });
  if (!p) return { passed: true };
  try {
    const r = await p;
    await Promise.all(waits);
    await new Promise(r => setTimeout(r, 0));
    await Promise.all(waits);
    return { body: r && r.body, status: r && r.status };
  } catch (e) { await Promise.all(waits); return { error: String(e) }; }
}
function total() { let t = 0; for (const m of stores.values()) t += m.size; return t; }

(async () => {
  const out = {};
  // Старый раздутый кэш прошлой версии воркера.
  stores.set('infragram-shell-v5', new Map([[SCOPE + 'lazy/aaaaaaaaaaaaaaaa.js', resp('old')]]));
  await new Promise(r => handlers.install({ waitUntil: r }));
  await new Promise(r => handlers.activate({ waitUntil: p => p.then(r) }));
  out.oldCacheGone = !stores.has('infragram-shell-v5');

  // 1. Неизменяемый кусок: второй раз — без сети.
  netCalls = [];
  await get('lazy/0123456789abcdef.js');
  const second = await get('lazy/0123456789abcdef.js');
  out.chunkNetCalls = netCalls.length;
  out.chunkSecondFromCache = second.body === 'net:' + SCOPE + 'lazy/0123456789abcdef.js';

  // 2. Новая версия скрипта вытесняет старую того же пути.
  await get('ui_kit.css?v=1111111111111111');
  await get('ui_kit.css?v=2222222222222222');
  const assets = [...(stores.get('infragram-assets-v1') || new Map()).keys()];
  out.cssVersions = assets.filter(u => u.includes('ui_kit.css'));

  // 3. Потолок записей: 300 деплоев с новыми кусками.
  for (let i = 0; i < 300; i++) await get('lazy/' + i.toString(16).padStart(16, '0') + '.js');
  out.assetCount = total();   // во ВСЕХ кэшах воркера, а не в одном по имени

  // 4. Страница с разными параметрами Telegram — одна копия.
  const shellBefore = total();
  await get('?startapp=a', 'navigate');
  await get('?startapp=b&x=1', 'navigate');
  out.shellGrowth = total() - shellBefore;

  // 5. Офлайн: переход — отдельная страница «Нет связи» (503), не старая
  // оболочка; кусок, которого нет, — ошибка сети, не HTML.
  online = false;
  out.offlineNavStatus = (await get('?startapp=c', 'navigate')).status;
  out.offlineChunk = await get('lazy/ffffffffffffffff.js');
  out.offlineCachedChunk = (await get('lazy/' + (299).toString(16).padStart(16, '0') + '.js')).body;

  // 6. API и чужие адреса — мимо воркера.
  online = true;
  out.api = (await get('/api/accounts')).passed === true;
  out.foreign = (await get('https://telegram.org/js/x.js')).passed === true;
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""


@pytest.fixture(scope="module")
def result():
    if not shutil.which("node"):
        pytest.skip("нужен node")
    proc = subprocess.run(["node", "-e", _HARNESS, str(SW)], capture_output=True, text=True,
                          timeout=120)
    assert proc.returncode == 0, proc.stderr[-2000:]
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_old_worker_cache_is_dropped(result):
    assert result["oldCacheGone"], "кэш прошлой версии воркера остался в хранилище"


def test_immutable_chunk_is_taken_from_cache(result):
    assert result["chunkNetCalls"] == 1, "неизменяемый кусок второй раз пошёл в сеть"
    assert result["chunkSecondFromCache"]


def test_new_version_evicts_old_version_of_same_file(result):
    assert result["cssVersions"] == ["https://app.test/miniapp/ui_kit.css?v=2222222222222222"]


def test_asset_cache_is_capped(result):
    # Только неизменяемые файлы: оболочку воркер больше не кэширует (#559).
    assert result["assetCount"] <= 240, result["assetCount"]


def test_launch_page_never_enters_the_cache(result):
    # Адрес запуска с параметрами Telegram в CacheStorage не попадает вовсе.
    assert result["shellGrowth"] == 0, result["shellGrowth"]


def test_offline_page_is_standalone_and_chunk_is_not_html(result):
    assert result["offlineNavStatus"] == 503, "офлайн переход не получил страницу «Нет связи»"
    assert "error" in result["offlineChunk"], (
        f"офлайн кусок кода получил ответ вместо ошибки: {result['offlineChunk']}")
    assert result["offlineCachedChunk"], "взятый раньше кусок не отдан из кэша офлайн"


def test_api_and_foreign_requests_are_not_intercepted(result):
    assert result["api"] and result["foreign"]
