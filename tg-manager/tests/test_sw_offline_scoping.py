"""Run the service worker policy with local, synthetic CacheStorage in Node."""
import shutil
import subprocess
from pathlib import Path

import pytest

SW = Path(__file__).resolve().parents[1] / "mini_app" / "sw.js"

SCRIPT = r"""
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { runInNewContext } = require('node:vm');
const root = 'https://fixture.invalid/miniapp/';
const listeners = {};
const keys = new Map();
const entry = (key) => new URL(typeof key === 'string' ? key : key.url, root).href;
let networkFails = false;
let cacheControl = '';
const basic = (key) => ({
  type: 'basic', status: 200, redirected: false, url: entry(key),
  headers: new Headers({'Cache-Control': cacheControl}),
  clone() { return this; },
  label: entry(key),
});
const caches = {
  async open(name) {
    if (!keys.has(name)) keys.set(name, new Map());
    const store = keys.get(name);
    return {
      match: async (url) => store.get(entry(url)),
      add: async (url) => { store.set(entry(url), basic(url)); },
      put: async (url, value) => { store.set(entry(url), value); },
    };
  },
  keys: async () => [...keys.keys()],
  delete: async (name) => keys.delete(name),
  async match(url) {
    for (const store of keys.values()) if (store.has(entry(url))) return store.get(entry(url));
  },
};
async function fetch(req) {
  if (networkFails) throw Error('fixture offline');
  return basic(req);
}
const worker = {
  registration: { scope: root },
  clients: { claim: async () => {} },
  skipWaiting: async () => {},
  addEventListener: (type, fn) => { listeners[type] = fn; },
};
runInNewContext(readFileSync(process.argv[1], 'utf8'), {
  URL, Headers, Response, Promise, caches, fetch, self: worker,
});
async function dispatch(type, request) {
  let response;
  const tasks = [];
  listeners[type]({
    request,
    respondWith(task) { response = task; },
    waitUntil(task) { tasks.push(task); },
  });
  const value = await response;
  await Promise.all(tasks);
  return { handled: response !== undefined, value };
}
const req = (href, mode = 'same-origin', method = 'GET', headers = {}) =>
  ({ url: entry(href), mode, method, headers: new Headers(headers) });

(async () => {
  switch (process.argv[2]) {
  case 'activate': {
    await caches.open('infragram-shell-v2');
    await caches.open('workspace-static');
    await dispatch('install');
    await dispatch('activate');
    assert.ok(keys.has('workspace-static'), 'activation erased an unrelated cache');
    assert.ok(!keys.has('infragram-shell-v2'), 'the actual old shell cache should be retired');
    break;
  }
  case 'scope': {
    await dispatch('install');
    for (const request of [req('/api/fixture'), req('/other-static.js'),
      req('https://foreign.invalid/miniapp/icon.svg'), req('unknown-route'),
      req('icon.svg?subject=fixture'), req('icon.svg', 'same-origin', 'POST'),
      req('icon.svg', 'same-origin', 'GET', {authorization: 'fixture'})]) {
      assert.equal((await dispatch('fetch', request)).handled, false, request.url);
    }
    break;
  }
  case 'private': {
    cacheControl = 'max-age=0, private, no-store';
    await dispatch('install');
    await dispatch('fetch', req('screens/fixture.js?v=123'));
    await dispatch('fetch', req('.', 'navigate'));
    assert.ok(![...keys.values()].some((m) => m.size), 'private response stored');
    break;
  }
  case 'offline': {
    await dispatch('install');
    await dispatch('fetch', req('screens/fixture.js?v=123'));
    await dispatch('fetch', req('ui_kit.css?v=123'));
    await dispatch('fetch', req('?start=fixture', 'navigate'));
    assert.ok(![...keys.values()].some(m => m.has(entry('?start=fixture'))), 'launch query was stored');
    await (await caches.open('workspace-static')).put('screens/missing.js', {label: 'foreign cache'});
    networkFails = true;
    assert.equal((await dispatch('fetch', req('screens/fixture.js?v=123'))).value.label,
      entry('screens/fixture.js?v=123'));
    assert.equal((await dispatch('fetch', req('ui_kit.css?v=123'))).value.label, entry('ui_kit.css?v=123'));
    assert.equal((await dispatch('fetch', req('?start=fixture', 'navigate'))).value.label, root);
    assert.equal((await dispatch('fetch', req('screens/missing.js'))).value.status, 503);
    break;
  }
  default: throw Error('invalid test case');
  }
})().catch((error) => { console.error(error); process.exitCode = 1; });
"""


@pytest.mark.parametrize("scenario", ("activate", "scope", "private", "offline"))
def test_offline_cache_is_a_bounded_public_shell(scenario):
    if not shutil.which("node"):
        pytest.skip("нужен node")
    run = subprocess.run(
        ["node", "-e", SCRIPT, str(SW), scenario],
        capture_output=True,
        text=True,
        timeout=8,
        check=False,
    )
    assert run.returncode == 0, run.stderr
