"""Видно, какие функции почти никто не находит.

РАЗРЫВ (26.12.2026). Геном знает, какие двери есть и насколько глубоко, но не
знает, ходят ли в них люди. Фото товара и «Проверка номеров» были на месте в
коде, а владельцы их не находили — узнали об этом только с его слов. Нужен
второй сигнал: какие плитки «Разделов» и главной открывают, а какие нет.

Теперь мини-апп раз в сутки на плитку отмечает её открытие
(services/feature_opens.py, таблица v661, одна строка на владельца и плитку),
а админ в «Статистике» видит плитки, которые реже всего открывают за 30 дней,
включая те, что не открывал никто.
"""
from __future__ import annotations

import asyncio
import json
import pathlib
import shutil
import subprocess

import pytest
from services import feature_opens as fo

ROOT = pathlib.Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "discovery_words.js").read_text(encoding="utf-8")
HTML = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")
ADMIN_PY = (ROOT / "services" / "mini_app_admin.py").read_text(encoding="utf-8")
ADMIN_JS = (ROOT / "mini_app" / "screens" / "app_settings.js").read_text(encoding="utf-8")


def test_only_tiles_from_the_genome_are_accepted():
    assert fo.validate("openVault();") == "openVault()"
    assert fo.validate("openPhoneChecker()") == "openPhoneChecker()"
    assert fo.validate("deleteEverything()") is None
    assert fo.validate(None) is None


class _Pool:
    def __init__(self):
        self.rows: dict[tuple, int] = {}

    async def execute(self, sql, owner, entry):
        assert "ON CONFLICT (owner_id, entry) DO UPDATE" in sql
        self.rows[(owner, entry)] = self.rows.get((owner, entry), 0) + 1

    async def fetch(self, sql, days):
        agg: dict[str, int] = {}
        for (_o, e) in self.rows:
            agg[e] = agg.get(e, 0) + 1
        return [{"entry": e, "owners": n} for e, n in agg.items()]

    async def fetchval(self, sql, days):
        return len({o for o, _e in self.rows})


def test_the_report_puts_the_unopened_first_and_counts_owners_not_clicks():
    pool = _Pool()

    async def go():
        for _ in range(5):
            await fo.record(pool, 1, "openVault()")
        await fo.record(pool, 2, "openVault()")
        return await fo.report(pool, 200)

    rep = asyncio.run(go())
    assert rep["active"] == 2 and rep["days"] == fo.WINDOW_DAYS
    assert rep["total"] == len(fo.doors()) >= 80
    vault = next(r for r in rep["rarest"] if r["title"] == "Хранилище")
    assert vault["owners"] == 2, "пять открытий одного владельца — это один владелец"
    assert rep["rarest"][0]["owners"] == 0 and rep["rarest"][-1] is vault


def test_wiring():
    assert 'add_post("/api/miniapp/discovery/opened", feature_open)' in ADMIN_PY
    assert 'stats["feature_opens"] = await _fo.report(pool, limit=15)' in ADMIN_PY
    assert "_admRarestHtml(s.feature_opens)" in ADMIN_JS
    track = HTML.split("function trackUsage(", 1)[1].split("\nfunction ", 1)[0]
    assert "featureOpened(onclick)" in track
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text(encoding="utf-8")
    assert "POST /api/miniapp/discovery/opened\n" in snap


_RUN = r"""
const vm = require('vm');
const store = {}, sent = [], listeners = {};
const doc = {visibilityState: 'visible', addEventListener: (ev, fn) => { listeners[ev] = fn; }};
const ctx = {
  localStorage: {getItem: k => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); }},
  api: (p, o) => { sent.push([p, JSON.parse(o.body).entries]); return Promise.reject(new Error('сеть')); },
  document: doc, Date, JSON, Object, String, Promise,
};
vm.createContext(ctx);
vm.runInContext(process.argv[1], ctx);
vm.runInContext("featureOpened('openVault();'); featureOpened('openVault()'); featureOpened('openCrm()')", ctx);
const beforeHide = sent.length;
doc.visibilityState = 'hidden'; listeners.visibilitychange();
vm.runInContext("featureOpened('openCrm()'); featureOpensFlush()", ctx);
setTimeout(() => console.log(JSON.stringify({beforeHide, sent})), 10);
"""


@pytest.mark.skipif(not shutil.which("node"), reason="нужен node")
def test_a_tap_writes_nothing_and_the_day_goes_out_in_one_batch():
    res = subprocess.run(["node", "-e", _RUN, JS], capture_output=True, text=True, timeout=60, check=False)
    assert res.returncode == 0, res.stderr[-1500:]
    out = json.loads(res.stdout.strip().splitlines()[-1])
    assert out["beforeHide"] == 0, "нажатие плитки само ничего не отправляет"
    assert out["sent"] == [["/api/miniapp/discovery/opened", ["openVault()", "openCrm()"]]], \
        "одна пачка при сворачивании, повтор за день не уходит"
