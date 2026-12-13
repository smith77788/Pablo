"""Exercise the service worker with synthetic network and CacheStorage inputs."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SW = Path(__file__).resolve().parents[1] / "mini_app" / "sw.js"
SCRIPT = r"""
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { createHash } = require('node:crypto');
const { runInNewContext } = require('node:vm');
const source = readFileSync(process.argv[1], 'utf8');
const root = 'https://fixture.invalid/miniapp/';
const listeners = {};
const entries = new Map();
const mutations = [];
let network = true, response, fetches = 0, claims = 0;
const href = value => new URL(typeof value === 'string' ? value : value.url, root).href;
const caches = {
  async open(name) {
    if (!entries.has(name)) entries.set(name, new Map());
    const store = entries.get(name);
    return {
      async match(url) { return store.get(href(url)); },
      async add(url) { mutations.push('add'); store.set(href(url), new Response('old launch')); },
      async put(url, data) { mutations.push('put'); store.set(href(url), data); },
    };
  },
  async match(url) {
    for (const store of entries.values()) if (store.has(href(url))) return store.get(href(url));
  },
  async keys() { return [...entries.keys()]; },
  async delete(key) { return entries.delete(key); },
};
const self = {
  registration: { scope: root },
  async skipWaiting() {},
  clients: { async claim() { claims++; } },
  addEventListener(type, listener) { listeners[type] = listener; },
};
async function fetch() {
  fetches++;
  if (!network) throw Error('network unavailable');
  return response;
}
runInNewContext(source, { URL, Headers, Response, fetch, caches, self });
function req(path, mode = 'navigate', method = 'GET', headers = {}) {
  return { url: href(path), method, mode, headers: new Headers(headers) };
}
async function dispatch(event, request) {
  let result, waits = [];
  listeners[event]({
    request,
    waitUntil(task) { waits.push(task); },
    respondWith(task) { result = task; },
  });
  return {handled: result !== undefined, value: await result, waits: await Promise.all(waits)};
}
(async () => {
  switch (process.argv[2]) {
  case 'cleanup': {
    // These are synthetic slot names, not actual cached records.
    for (const key of ['infragram-shell-v4', 'infragram-shell-v5', 'infragram-shell-v200',
                       'workspace-static', 'infragram-shell-v5-other']) await caches.open(key);
    await dispatch('install');
    await dispatch('activate');
    assert.deepEqual(await caches.keys(), ['workspace-static', 'infragram-shell-v5-other']);
    assert.deepEqual(mutations, [], 'install cached an app resource');
    assert.equal(claims, 1);
    break;
  }
  case 'cleanup-enumeration-error': {
    caches.keys = async () => { throw Error('storage unavailable'); };
    await dispatch('activate');
    assert.equal(claims, 1);
    assert.deepEqual(mutations, []);
    break;
  }
  case 'cleanup-delete-error': {
    for (const key of ['infragram-shell-v4', 'infragram-shell-v5', 'workspace-static']) {
      await caches.open(key);
    }
    const originalDelete = caches.delete;
    let attemptedDelete, releaseDelete;
    const deleteStarted = new Promise(resolve => { attemptedDelete = resolve; });
    const deleteGate = new Promise(resolve => { releaseDelete = resolve; });
    caches.delete = async key => {
      if (key.endsWith('v4')) throw Error('one cache cannot be removed');
      attemptedDelete();
      await deleteGate;
      return originalDelete(key);
    };
    const activation = dispatch('activate');
    // Keep the old candidate's rejection observable without an unhandled-rejection race.
    activation.catch(() => {});
    try {
      await deleteStarted;
      assert.equal(claims, 0, 'activation did not await the healthy cleanup');
    } finally {
      releaseDelete();
    }
    await activation;
    assert.equal(claims, 1);
    assert.deepEqual(await caches.keys(), ['infragram-shell-v4', 'workspace-static']);
    assert.deepEqual(mutations, []);
    break;
  }
  case 'pass-through': {
    for (const request of [req('screens/settings.js', 'same-origin'), req('ui_kit.css', 'same-origin'),
                          req('/api/fixture'), req('api/fixture'), req('/outside'), req('elsewhere'),
                          req('https://foreign.invalid/miniapp/'), req('.', 'navigate', 'POST'),
                          req('.', 'navigate', 'GET', { authorization: 'fixture' })]) {
      assert.equal((await dispatch('fetch', request)).handled, false, request.url);
    }
    assert.equal(fetches, 0);
    break;
  }
  case 'online': {
    // Both a current app response and an HTTP refusal must pass through unmodified.
    for (const status of [200, 403, 503]) {
      response = {status, type: 'basic', clone() { return this; }};
      assert.equal((await dispatch('fetch', req('?start=private-fixture'))).value, response);
    }
    await Promise.resolve();
    assert.deepEqual(mutations, [], 'online launch mutated CacheStorage');
    break;
  }
  case 'offline': {
    (await caches.open('unrelated')).put('.', new Response('foreign fixture'));
    (await caches.open('infragram-shell-v5')).put('.', new Response('old app fixture'));
    network = false;
    const result = (await dispatch('fetch', req('?start=private-fixture'))).value;
    assert.equal(result.status, 503);
    assert.equal(result.headers.get('Cache-Control'), 'no-store');
    const body = await result.text();
    assert.match(body, /Нет связи с Infragram/);
    assert.match(body, /Повторить/);
    assert.doesNotMatch(body, /foreign fixture|old app fixture|private-fixture|<script\s|<link/);
    const retryCode = body.match(/<script>([^<]+)<\/script>/)[1];
    const csp = result.headers.get('Content-Security-Policy');
    const sha = createHash('sha256').update(retryCode).digest('base64');
    assert.equal(retryCode, 'document.getElementById("retry").onclick = () => location.reload();');
    assert.match(csp, /default-src 'none'/);
    assert.ok(csp.includes("script-src 'sha256-" + sha + "'"));
    assert.ok(!csp.includes("script-src 'unsafe-inline'"));
    break;
  }
  default: throw Error('invalid scenario');
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


@pytest.mark.parametrize("scenario", ("cleanup", "cleanup-enumeration-error", "cleanup-delete-error", "pass-through", "online", "offline"))
def test_offline_worker_is_a_standalone_recovery_page(scenario):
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


def test_offline_recovery_stays_coherent_across_rollouts():
    if not shutil.which("node") or not os.getenv("CHROME_BIN") or not os.getenv("PLAYWRIGHT_JS"):
        pytest.skip("нужны локальные Chromium и Playwright")
    root = SW.parents[1]
    run = subprocess.run(
        ["node", str(root / "deploy" / "scripts" / "check_sw_offline_rollout.mjs")],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=40,
        check=False,
    )
    assert run.returncode == 0, run.stderr
