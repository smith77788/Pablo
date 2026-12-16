"""Аккаунты добавляются пачкой за один проход: файлы → разбор → метка → проверка.

Раньше окно «Добавить аккаунт» брало по одному файлу за раз (вкладки «.session»
и «tdata»), а метку и проверку новым аккаунтам ставили потом, в списке. Не было
видно и того, какой файл не прошёл и почему. Вкладка «Файлы»
(раздел «пачкой» в mini_app/screens/accounts_list.js) делает всё сразу и только
существующими ручками сервера. Состояние каждого добавленного аккаунта
называется той же одной меткой, что строка списка (accStatusOf по серверному
verdict), поэтому экран исполняется здесь целиком, вместе со списком.

Проверка — настоящий текст экрана в node: поддельные DOM и api() записывают,
куда и с чем экран ходит, а ZIP-архивы собираются здесь же настоящим zipfile.
"""
from __future__ import annotations

import base64
import io
import json
import pathlib
import shutil
import subprocess
import zipfile

import pytest

from tests.miniapp_source import miniapp_html

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCREEN = ROOT / "mini_app" / "screens" / "accounts_list.js"

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="нет node")


def _zip(names: dict[str, bytes]) -> str:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in names.items():
            zf.writestr(name, data)
    return base64.b64encode(buf.getvalue()).decode()


_HARNESS = r"""
const vm = require('vm');
const fs = require('fs');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const els = {};
function el(id) {
  if (!els[id]) els[id] = { id, innerHTML: '', value: '', textContent: '', disabled: false,
    style: {}, dataset: {}, files: [] };
  return els[id];
}
const calls = [];
const toasts = [];
let opPolls = 0;
const ctx = {
  console, TextDecoder, File, Blob, FormData, Uint8Array, DataView, Promise, Map, Set, JSON, Math, Number, Array, String, Object,
  setTimeout: (f) => setImmediate(f),
  document: { getElementById: el, addEventListener() {} },
  window: { addEventListener() {} },
  toast: (m) => toasts.push(m),
  esc: (s) => String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'),
  errRu: (e, f) => (e && e.message) || f,
  _accErr: (m) => { el('accImportErr').textContent = m || ''; },
  _accProxy: () => ({ id: input.proxyId || null }),
  closeAccImportModal: () => calls.push(['close']),
  openAccount: (id) => calls.push(['openAccount', id]),
  loadAccounts: () => calls.push(['loadAccounts']),
  tg: { HapticFeedback: { notificationOccurred() {} } },
  isOnCooldown: () => false,   // из index.html: запасная цепочка метки без verdict
};
ctx.api = async (path, opts = {}) => {
  let body = opts.body;
  if (body instanceof FormData) {
    const parts = {};
    for (const [k, v] of body.entries()) parts[k] = (v && v.name !== undefined) ? ('file:' + v.name) : v;
    body = parts;
  } else if (typeof body === 'string') body = JSON.parse(body);
  calls.push(['api', opts.method || 'GET', path, body || null, opts.timeoutMs || null]);
  const r = input.responses;
  if (path === '/api/miniapp/accounts/tags') return { tags: [{ tag: 'инвайт', count: 3 }] };
  if (path.startsWith('/api/miniapp/account/add/')) {
    const name = String(body.file).slice(5);
    const ans = r.upload[name];
    if (ans && ans.error) throw new Error(ans.error);
    return ans;
  }
  if (path === '/api/miniapp/accounts/mass') {
    if (body.op === 'add_tag') return { ok: true, count: body.account_ids.length, tag: body.value };
    if (body.op === 'check') return { ok: true, op_id: 77, count: body.account_ids.length };
  }
  if (path === '/api/miniapp/operation/77') {
    opPolls++;
    return opPolls < 2
      ? { operation_id: '77', status: 'running', lifecycle: 'running', total_items: 3, done_items: 1 }
      : { operation_id: '77', status: 'done', lifecycle: 'done', lifecycle_label: 'Готово', total_items: 3, done_items: 3, summary: 'проверено 3' };
  }
  const m = /^\/api\/miniapp\/account\/(\d+)$/.exec(path);
  if (m) return r.details[m[1]];
  throw new Error('неожиданный запрос ' + path);
};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(input.screen, 'utf8'), ctx);
// Файл списка аккаунтов объявляет свой loadAccounts (он тянет экран целиком) —
// здесь нужен только факт вызова.
ctx.loadAccounts = () => calls.push(['loadAccounts']);
const mk = (f) => new File([Buffer.from(f.b64, 'base64')], f.name);
(async () => {
  const out = {};
  if (input.zipNames) {
    out.zipNames = await ctx._abZipNames(mk(input.zipNames));
  }
  el('abFiles').files = (input.files || []).map(mk);
  if (input.big) el('abFiles').files.push({ name: 'huge.session', size: 25 * 1024 * 1024 });
  await ctx.abPick(el('abFiles'));
  out.items = vm.runInContext('_abItems.map(r => ({name: r.file.name, kind: r.kind, state: r.state, count: r.count || 0, json: r.json ? r.json.name : null, note: r.note}))', ctx);
  out.button = { disabled: el('abStartBtn').disabled, text: el('abStartBtn').textContent };
  if (input.run) {
    el('abTag').value = input.tag || '';
    await ctx.abStart();
    out.after = vm.runInContext('_abItems.map(r => ({name: r.file.name, state: r.state, msg: r.msg, ids: r.ids}))', ctx);
    out.run = el('abRun').innerHTML;
    out.err = el('accImportErr').textContent;
  }
  out.calls = calls;
  out.toasts = toasts;
  process.stdout.write(JSON.stringify(out));
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
"""


def _run(payload: dict) -> dict:
    payload = {"screen": str(SCREEN), **payload}
    res = subprocess.run(["node", "-e", _HARNESS], input=json.dumps(payload),
                         capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr[-2000:]
    return json.loads(res.stdout)


def _f(name: str, data: bytes = b"x" * 64) -> dict:
    return {"name": name, "b64": base64.b64encode(data).decode()}


def _zf(name: str, members: dict[str, bytes]) -> dict:
    return {"name": name, "b64": _zip(members)}


TDATA = {
    "acc1/tdata/key_datas": b"k", "acc1/tdata/D877F783D5D3EF8C/maps": b"m",
    "acc2/tdata/key_datas": b"k", "acc2/tdata/D877F783D5D3EF8C/maps": b"m",
}
PAIRS = {"a.session": b"s", "a.json": b"{}", "b.session": b"s", "c.session": b"s", "c.json": b"{}"}


def test_zip_contents_are_read_without_unpacking():
    out = _run({"zipNames": _zf("t.zip", TDATA)})
    assert sorted(out["zipNames"]) == sorted(TDATA)


def test_each_file_is_sorted_out_before_upload():
    out = _run({"files": [
        _f("one.session"), _f("one.json", b"{}"),          # пара по имени
        _f("two.session"),                                  # без .json
        _f("lonely.json", b"{}"),                           # .json без .session
        _f("notes.txt"),                                    # не тот формат
        _zf("fleet.zip", TDATA),                            # 2 папки tdata
        _zf("pairs.zip", PAIRS),                            # 3 пары, одна без .json
        _zf("empty.zip", {"readme.txt": b"hi"}),            # ни tdata, ни .session
        _f("broken.zip", b"not a zip at all"),              # оглавление не читается
    ], "big": True})
    items = {i["name"]: i for i in out["items"]}
    assert items["one.session"]["kind"] == "session" and items["one.session"]["json"] == "one.json"
    assert items["two.session"]["kind"] == "session" and items["two.session"]["json"] is None
    assert "устройство подставится" in items["two.session"]["note"]
    assert items["lonely.json"]["kind"] == "bad" and "нет .session" in items["lonely.json"]["note"]
    assert items["notes.txt"]["kind"] == "bad"
    assert items["huge.session"]["kind"] == "bad" and "20 МБ" in items["huge.session"]["note"]
    assert items["fleet.zip"]["kind"] == "tdata" and items["fleet.zip"]["count"] == 2
    assert items["pairs.zip"]["kind"] == "pairs" and items["pairs.zip"]["count"] == 3
    assert "без .json: 1" in items["pairs.zip"]["note"]
    assert items["empty.zip"]["kind"] == "bad" and "key_datas" in items["empty.zip"]["note"]
    assert items["broken.zip"]["kind"] == "zip", "нечитаемый ZIP решает сервер, а не экран"
    assert "one.json" not in items, ".json пары не отдельная строка"
    # Непригодное не грузится: кнопка считает только годное.
    assert out["button"]["disabled"] is False
    assert "аккаунтов: 7+" in out["button"]["text"]   # 1 + 1 + 2 + 3, и неразобранный архив


def _run_batch(**over) -> dict:
    payload = {
        "files": [_f("one.session"), _f("one.json", b"{}"), _zf("fleet.zip", TDATA), _f("bad.session")],
        "run": True, "tag": "#Инвайт", "proxyId": "5",
        "responses": {
            "upload": {
                "one.session": {"ok": True, "account_id": 11, "username": "first"},
                "fleet.zip": {"ok": True, "added": 2, "found": 2, "account_id": 12,
                              "account_ids": [12, 13], "errors": []},
                "bad.session": {"error": "Сессия не авторизована"},
            },
            # Карточка аккаунта отдаёт ту же метку, что строка списка
            # (services/account_verdict.for_account).
            "details": {
                "11": {"id": 11, "username": "first", "acc_status": "ok", "is_active": True,
                       "verdict": {"level": "ok", "label": "Работает", "reason": "готов к действиям"}},
                "12": {"id": 12, "phone": "+100", "acc_status": "spamblock", "is_active": True,
                       "verdict": {"level": "action", "label": "Нужно действие",
                                   "reason": "спам-блок: ответ SpamBot"}},
                "13": {"id": 13, "first_name": "Третий", "acc_status": "session_expired", "is_active": False,
                       "verdict": {"level": "off", "label": "Выключен",
                                   "reason": "выключен вами — операции его не берут"}},
            },
        },
    }
    payload.update(over)
    return _run(payload)


def test_one_pass_imports_tags_checks_and_names_every_outcome():
    out = _run_batch()
    api = [c for c in out["calls"] if c[0] == "api"]
    paths = [c[2] for c in api]
    # 1. каждый файл своей ручкой, .session вместе со своим .json, долгий тайм-аут,
    #    с прокси из общего выбора окна
    up = [c for c in api if c[2].startswith("/api/miniapp/account/add/")]
    assert [(c[2].rsplit("/", 1)[1], c[3]["file"]) for c in up] == [
        ("session_file", "file:one.session"), ("tdata", "file:fleet.zip"), ("session_file", "file:bad.session")]
    assert up[0][3]["json"] == "file:one.json"
    assert all(c[4] and c[4] >= 240000 for c in up), "конвертация tdata идёт до 240 с"
    assert all(c[3]["proxy_id"] == "5" for c in up)
    # 2. метка и проверка — по всем добавленным, общей дверью
    mass = [c[3] for c in api if c[2] == "/api/miniapp/accounts/mass"]
    assert mass[0] == {"op": "add_tag", "account_ids": [11, 12, 13], "value": "Инвайт"}
    assert mass[1] == {"op": "check", "account_ids": [11, 12, 13]}
    # 3. итог по каждому файлу и по каждому аккаунту
    after = {a["name"]: a for a in out["after"]}
    assert after["one.session"]["state"] == "ok"
    assert after["fleet.zip"]["state"] == "ok" and after["fleet.zip"]["ids"] == [12, 13]
    assert after["bad.session"]["state"] == "err" and after["bad.session"]["msg"] == "Сессия не авторизована"
    run = out["run"]
    assert "Добавлено аккаунтов: <b>3</b>" in run and "файлов с ошибкой: 1" in run
    assert "С проблемой: 2 из 3" in run
    # Метка — та же, что в списке аккаунтов, с причиной от сервера.
    assert "🔧 Нужно действие · спам-блок: ответ SpamBot" in run
    assert "Выключен · выключен вами" in run
    assert "✅ Работает" in run
    # проблемные — первыми и с переходом в карточку; рабочий — без кнопки
    assert run.index("+100") < run.index("@first")
    assert "abOpenAccount(12)" in run and "abOpenAccount(13)" in run and "abOpenAccount(11)" not in run


def test_a_paused_account_is_not_reported_as_a_problem():
    """«Пауза» (кулдаун, карантин) вернётся сама — в итоге пачки это не беда."""
    out = _run_batch(files=[_f("one.session")], tag="", responses={
        "upload": {"one.session": {"ok": True, "account_id": 11, "username": "first"}},
        "details": {"11": {"id": 11, "username": "first", "acc_status": "cooldown", "is_active": True,
                           "verdict": {"level": "pause", "label": "Пауза", "reason": "кулдаун",
                                       "ready_in_sec": None}}},
    })
    assert "Все 1 работают" in out["run"] and "⏳ Пауза" in out["run"]
    assert "abOpenAccount(11)" not in out["run"]


def test_the_dialog_has_one_place_for_proxies():
    """Прокси выбирают и добавляют вверху окна; второго поля «список прокси» нет."""
    html = miniapp_html()
    assert 'id="accImportProxy"' in html and 'id="accImportProxyNew"' in html
    assert 'id="abProxies"' not in html
    paths = [c[2] for c in _run_batch()["calls"] if c[0] == "api"]
    assert "/api/miniapp/proxies/import" not in paths


def test_server_that_names_only_the_first_account_is_reported_honestly():
    out = _run_batch(files=[_zf("fleet.zip", TDATA)], tag="", responses={
        "upload": {"fleet.zip": {"ok": True, "added": 2, "found": 2, "account_id": 12, "errors": []}},
        "details": {"12": {"id": 12, "acc_status": "ok", "is_active": True}},
    })
    mass = [c[3] for c in out["calls"] if c[0] == "api" and c[2] == "/api/miniapp/accounts/mass"]
    assert mass == [{"op": "check", "account_ids": [12]}]
    assert "Ещё 1 добавлены без метки и проверки" in out["run"]


def test_files_tab_replaces_single_file_tabs_in_the_add_dialog():
    html = miniapp_html()
    assert "accSetLoginMethod('batch')" in html
    assert 'onchange="abPick(this)"' in html and 'multiple accept=".session,.json,.zip"' in html
    assert 'onclick="abStart()"' in html
    assert '<script src="screens/accounts_list.js"></script>' in html
    assert "screens/account_batch.js" not in html
    # Старые одиночные вкладки — частный случай пачки: двух путей к одному делу нет.
    assert "accFileUpload" not in html and "accTdataUpload" not in html
