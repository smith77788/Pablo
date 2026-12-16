"""Докачка в фоне начинает с того, чем человек пользуется.

После старта ленивая страница (services/miniapp_lazy.py) докачивает ~20 кусков
кода и ~8 кусков разметки ПО ОДНОМУ в простое. На мобильной сети это десятки
секунд, и если человек открывает раздел раньше, чем его кусок пришёл, загрузчик
берёт кусок синхронным запросом — интерфейс подвисает на время запроса. Раньше
порядок докачки был один для всех (порядок в странице), и раздел, который
человек открывает каждый день, мог стоять последним.

Теперь загрузчик запоминает в localStorage функции и экраны, понадобившиеся до
конца докачки, и на следующем открытии качает их куски первыми. Проверка —
настоящий текст загрузчика в node с поддельным DOM: два «открытия» подряд.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from services import miniapp_lazy as lz


def _loader_js() -> str:
    chunks = []
    for i, names in enumerate((["fa"], ["fb"], ["fc", "fd"])):
        c = lz.Chunk("x", False, names, "")
        c.hash = f"{i:016x}"
        chunks.append(c)
    markup = []
    for i, ids in enumerate((["s-one"], ["s-two"], ["s-three"])):
        c = lz.Chunk("markup", False, ids, "")
        c.hash = f"{i + 8:016x}"
        markup.append(c)
    return lz._loader(chunks, markup, {}, [])


_HARNESS = r"""
const vm = require('vm');
const loader = process.argv[1];
const CODE = {
  'lazy/0000000000000000.js': 'function fa(){return "A"}',
  'lazy/0000000000000001.js': 'function fb(){return "B"}',
  'lazy/0000000000000002.js': 'function fc(){return "C"} function fd(){return "D"}',
  'lazy/0000000000000008.js': '__lzHtml({"s-one":"<b>1</b>"});',
  'lazy/0000000000000009.js': '__lzHtml({"s-two":"<b>2</b>"});',
  'lazy/000000000000000a.js': '__lzHtml({"s-three":"<b>3</b>"});',
};
const store = {};
function session() {
  const ctx = {};
  class Node {}
  class Element extends Node {
    constructor(id) { super(); this.id = id; this.attrs = { 'data-lz': '1' }; this.innerHTML = ''; this.nodeType = 1; }
    hasAttribute(a) { return a in this.attrs; }
    removeAttribute(a) { delete this.attrs[a]; }
    dispatchEvent() {}
    querySelector() { return null; }
    querySelectorAll() { return []; }
    getElementsByClassName() { return []; }
    getElementsByTagName() { return []; }
    remove() {}
  }
  const els = { 's-one': new Element('s-one'), 's-two': new Element('s-two'), 's-three': new Element('s-three') };
  class Document {
    getElementById(id) { return els[id] || null; }
    querySelector() { return null; } querySelectorAll() { return []; }
    getElementsByClassName() { return []; } getElementsByTagName() { return []; }
    getElementsByName() { return []; }
    createElement() {
      const s = { set text(t) { this._t = t; }, get text() { return this._t; }, remove() {} };
      return s;
    }
  }
  const doc = new Document();
  const head = { appendChild(s) { if (s._t !== undefined) vm.runInContext(s._t, ctx); } };
  doc.head = head; doc.documentElement = head; doc.body = head;
  class XMLHttpRequest {
    open(m, u) { this.u = u; }
    send() { this.status = CODE[this.u] ? 200 : 404; this.responseText = CODE[this.u] || ''; }
  }
  const ls = { getItem: k => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); } };
  Object.assign(ctx, {
    document: doc, Document, Element, XMLHttpRequest, localStorage: ls,
    sessionStorage: { getItem() { return null; }, setItem() {} },
    location: { href: 'https://x/miniapp', replace() { throw new Error('reload'); } },
    MutationObserver: class { observe() {} disconnect() {} },
    CustomEvent: class {}, setTimeout, JSON, Object, String, Date, Error,
    addEventListener() {}, __lzNoIdle: true,
  });
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(loader, ctx);
  return ctx;
}
const out = {};
let w = session();
out.firstOrder = w.__lazyState().order;
out.firstMarkup = w.__lazyState().markup_order;
out.fdResult = w.fd();                         // раздел из последнего куска
w.document.getElementById('s-three');          // экран из последнего куска разметки
out.filled = w.document.getElementById('s-three').innerHTML;
out.stored = JSON.parse(store.__lz_hot);
w = session();                                  // следующее открытие
out.secondOrder = w.__lazyState().order;
out.secondMarkup = w.__lazyState().markup_order;
out.secondResult = w.fa();                     // остальные по-прежнему работают
store.__lz_hot = '{broken';                     // испорченная запись — порядок по умолчанию
w = session();
out.brokenOrder = w.__lazyState().order;
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def result():
    if not shutil.which("node"):
        pytest.skip("нужен node")
    proc = subprocess.run(["node", "-e", _HARNESS, _loader_js()], capture_output=True,
                          text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr[-2000:]
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_first_open_keeps_page_order_and_calls_work(result):
    assert result["firstOrder"] == ["0", "1", "2"]
    assert result["firstMarkup"] == ["h0", "h1", "h2"]
    assert result["fdResult"] == "D"
    assert result["filled"] == "<b>3</b>"


def test_used_function_and_screen_are_remembered(result):
    assert result["stored"]["f"][0] == "fd"
    assert result["stored"]["h"][0] == "s-three"


def test_next_open_prefetches_used_chunks_first(result):
    assert result["secondOrder"] == ["2", "0", "1"], result["secondOrder"]
    assert result["secondMarkup"] == ["h2", "h0", "h1"], result["secondMarkup"]
    assert result["secondResult"] == "A"


def test_broken_memory_falls_back_to_page_order(result):
    assert result["brokenOrder"] == ["0", "1", "2"]
