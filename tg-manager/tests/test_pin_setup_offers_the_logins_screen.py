"""Отказ «сначала задайте код Infragram» ведёт туда, где код задаётся.

Опасные ручки (запись известного пароля 2FA из #608, выгрузка сессии и tdata,
код входа) без заданного кода Infragram отвечают 403 с `need_pin_setup`.
Раньше мини-апп показывал только текст ошибки, и раздел «Мои входы» человек
искал сам. Теперь api() предлагает открыть его сразу.

Проверка — настоящий текст api()/_apiRaw() из index.html и pinSetupError() из
модуля экрана «Мои входы» в node с поддельным
fetch: что спрашивается, куда ведёт согласие и что остаётся при отказе.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from tests.miniapp_source import miniapp_html, miniapp_source

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="нет node")


def _fn(html: str, head: str) -> str:
    start = html.index(head)
    return html[start:html.index("\n}\n", start) + 3]


_HARNESS = r"""
const vm = require('vm');
const fs = require('fs');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const seen = { asked: [], closed: 0, opened: 0, sent: 0 };
const ctx = {
  console, Promise, Map, JSON, Number, String, Error,
  TK: 'tok', FETCH_TIMEOUT_MS: 30000, BOOT_RETRY_MAX: 0, BOOT_RETRY_MS: 0, BOOT_MSG: 'boot',
  _API_INFLIGHT: new Map(), _editorAuth: () => null,
  _readRetryDelay: async () => null, _serverBooting: async () => false,
  _httpRu: (s) => 'Ошибка ' + s,
  showPaywall: () => {}, askOwnerPin: async () => false,
  askConfirm: async (m) => { seen.asked.push(m); return input.agree; },
  closeAllModals: () => { seen.closed++; },
  openDevices: () => { seen.opened++; },
  fetchT: async () => {
    seen.sent++;
    const body = JSON.stringify(input.body);
    return { status: input.status, ok: input.status < 300, headers: { get: () => null },
      json: async () => JSON.parse(body), clone() { return this; } };
  },
};
vm.createContext(ctx);
vm.runInContext(input.code, ctx);
ctx.api('/api/miniapp/account/7/twofa_known', { method: 'POST', body: '{"password":"x"}' })
  .then((r) => ({ ok: true, r }), (e) => ({ ok: false, message: e.message, cancelled: !!e.cancelled,
                                            need_pin_setup: !!e.need_pin_setup }))
  .then((out) => { console.log(JSON.stringify(Object.assign(out, seen))); });
"""

_TEXT = "Сначала настройте код Infragram в разделе «Мои входы»"


def _run(status: int, body: dict, agree: bool) -> dict:
    html = miniapp_html()
    # Предложение «Мои входы» живёт в модуле рядом с openDevices (монолит
    # index.html только худеет) — берём его из общего источника мини-аппа.
    code = (_fn(html, "async function api(") + _fn(html, "async function _apiRaw(")
            + _fn(miniapp_source(), "async function pinSetupError("))
    out = subprocess.run(["node", "-e", _HARNESS], input=json.dumps(
        {"code": code, "status": status, "body": body, "agree": agree}),
        capture_output=True, text=True, timeout=60, check=True)
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_agreeing_opens_my_logins_and_closes_the_dialog():
    out = _run(403, {"error": _TEXT, "need_pin_setup": True}, agree=True)
    assert out["sent"] == 1
    assert out["asked"] == [_TEXT + "\n\nОткрыть «Мои входы»?"]
    assert (out["closed"], out["opened"]) == (1, 1)
    assert out["ok"] is False and out["need_pin_setup"] and out["cancelled"]


def test_declining_keeps_the_error_where_it_was():
    out = _run(403, {"error": _TEXT, "need_pin_setup": True}, agree=False)
    assert (out["closed"], out["opened"]) == (0, 0)
    assert out["ok"] is False and out["message"] == _TEXT and not out["cancelled"]


def test_other_refusals_ask_nothing():
    out = _run(403, {"error": "Нет доступа к аккаунту"}, agree=True)
    assert out["asked"] == [] and (out["closed"], out["opened"]) == (0, 0)
    assert out["message"] == "Нет доступа к аккаунту"
