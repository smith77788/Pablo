"""Поиск по «Разделам» учится словам, которыми люди ищут функции.

РАЗРЫВ (26.12.2026). Синонимы поиска пишут разработчики (MODULE_KEYWORDS).
Человек набирает своё слово, поиск молчит, человек листает каталог и сам
находит плитку — и связь «его слово → эта плитка» пропадает. Следующий с тем
же словом снова уходит ни с чем.

Теперь пара «слово → плитка» уходит на сервер (services/discovery_words.py,
таблица v641), работает у самого человека сразу, а у всех — когда ту же пару
прислали несколько владельцев. Здесь проверяется цепочка: что слово
проверяется и личное не хранится, что чужое слово не попадает к другим, пока
его не подтвердили, и что мини-апп связывает неудачный поиск с открытой
плиткой и потом находит её по этому слову.
"""
from __future__ import annotations

import asyncio
import json
import os
import pathlib
import shutil
import subprocess

import pytest
from services import discovery_words as dw

ROOT = pathlib.Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "discovery_words.js").read_text(encoding="utf-8")
SHELL = (ROOT / "mini_app" / "screens" / "app_shell.js").read_text(encoding="utf-8")
HTML = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")
ADMIN_PY = (ROOT / "services" / "mini_app_admin.py").read_text(encoding="utf-8")


def test_words_are_checked_and_personal_data_is_not_kept():
    assert dw.normalize_word("  Архив   Диалогов ") == "архив диалогов"
    for bad in ("a", "", "123", "+7 999 123 45 67", "ivan@mail.ru", "@ivanov",
                "https://t.me/x", "x" * 41, None, 5):
        assert dw.normalize_word(bad) is None, bad
    assert dw.validate("архив", "openVault();") == ("архив", "openVault()")
    assert dw.validate("архив", "deleteEverything()") == "Такой плитки в каталоге нет"
    assert dw.validate("@x", "openVault()") == "Это слово поиск не запоминает"


class _Pool:
    """Та же семантика, что в Postgres: ключ (владелец, слово, плитка)."""

    def __init__(self):
        self.rows: set[tuple] = set()

    async def fetchrow(self, sql, owner, word, entry):
        assert "ON CONFLICT DO NOTHING" in sql
        if (owner, word, entry) in self.rows:
            return None
        self.rows.add((owner, word, entry))
        return {"owner_id": owner}

    async def fetch(self, sql, *args):
        agg: dict[tuple, set] = {}
        for o, w, e in self.rows:
            agg.setdefault((e, w), set()).add(o)
        if "HAVING" in sql:
            me, need = args
            return [{"entry": e, "word": w} for (e, w), os_ in sorted(agg.items())
                    if len(os_) >= need or me in os_]
        rows = sorted(agg.items(), key=lambda kv: -len(kv[1]))
        return [{"word": w, "entry": e, "owners": len(os_), "total": len(rows)}
                for (e, w), os_ in rows][:args[0]]


def test_a_word_works_for_its_author_at_once_and_for_others_only_when_confirmed():
    pool = _Pool()
    vault = "openVault()"

    async def go():
        assert await dw.record(pool, 1, "архив", vault) is True
        assert await dw.record(pool, 1, "архив", vault) is False, "повтор не множит"
        mine = await dw.words_for(pool, 1)
        stranger_before = await dw.words_for(pool, 9)
        await dw.record(pool, 2, "архив", vault)
        await dw.record(pool, 3, "архив", vault)
        stranger_after = await dw.words_for(pool, 9)
        rep = await dw.report(pool, 20)
        return mine, stranger_before, stranger_after, rep

    mine, before, after, rep = asyncio.run(go())
    assert mine == {vault: ["архив"]}
    assert before == {}, "слово одного человека к другим не попадает"
    assert after == {vault: ["архив"]}, f"после {dw.WORD_MIN_OWNERS} владельцев слово общее"
    assert rep == {"top": [{"word": "архив", "title": "Хранилище", "owners": 3, "shared": True}],
                   "total": 1}


def test_routes_and_wiring():
    assert 'add_post("/api/miniapp/discovery/word", discovery_word)' in ADMIN_PY
    assert 'add_get("/api/miniapp/discovery/words", discovery_words)' in ADMIN_PY
    body = ADMIN_PY.split("async def discovery_word(", 1)[1].split("async def ", 1)[0]
    assert body.index("_dw.validate(") < body.index("_dw.record("), "проверка до записи"
    assert 'stats["discovery_words"] = await _dw.report(pool, limit=20)' in ADMIN_PY
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text(encoding="utf-8")
    assert "POST /api/miniapp/discovery/word\n" in snap and "GET /api/miniapp/discovery/words\n" in snap
    assert '<script src="screens/discovery_words.js"></script>' in HTML
    assert "discoveryWordsFor(tile)" in SHELL and "discoveryNoteSearch(query, anyVisible)" in SHELL
    track = HTML.split("function trackUsage(", 1)[1].split("\nfunction ", 1)[0]
    assert "discoveryResolve(onclick)" in track


_RUN = r"""
const vm = require('vm');
const sent = [];
let words = {};
const tiles = [{onclick: 'openVault()', lbl: 'Хранилище', style: {}}, {onclick: 'openCrm()', lbl: 'CRM', style: {}}];
const mk = t => ({style: t.style, getAttribute: () => t.onclick,
  querySelector: () => ({textContent: t.lbl})});
const nodes = tiles.map(mk);
const more = {classList: {toggle() {}}, querySelectorAll: s => s === '.mgmt-tile' ? nodes : []};
const input = {value: ''};
const ctx = {
  document: {getElementById: id => id === 's-more' ? more : id === 'moreSearch' ? input : null,
             querySelectorAll: () => []},
  MODULE_DESCS: {}, MODULE_KEYWORDS: {},
  api: (path, opts) => {
    if (opts && opts.method === 'POST') { sent.push(JSON.parse(opts.body)); return Promise.resolve({ok: true}); }
    return Promise.resolve({learned: words});
  },
  Date, JSON, Object, String, Promise, Array, console,
};
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(process.argv[1] + '\n' + process.argv[2], ctx);
const visible = () => nodes.map((n, i) => n.style.display === 'none' ? null : tiles[i].lbl).filter(Boolean);
(async () => {
  const out = {};
  input.value = 'архив';
  vm.runInContext("filterMore('архив')", ctx);
  await new Promise(r => setTimeout(r, 5));
  out.before = visible();
  vm.runInContext("discoveryResolve('openVault();')", ctx);
  await new Promise(r => setTimeout(r, 5));
  out.sent = sent.slice();
  vm.runInContext("filterMore('архив')", ctx);
  out.after = visible();
  vm.runInContext("discoveryResolve('openCrm()')", ctx);
  out.noMissNoSend = sent.length;
  vm.runInContext("filterMore('хранилище')", ctx);
  vm.runInContext("discoveryResolve('openVault()')", ctx);
  out.foundNoSend = sent.length;
  console.log(JSON.stringify(out));
})();
"""


@pytest.mark.skipif(not shutil.which("node"), reason="нужен node")
def test_a_failed_search_followed_by_a_tile_teaches_the_search():
    filter_more = "function filterMore" + SHELL.split("function filterMore", 1)[1].split("\n// ──", 1)[0]
    res = subprocess.run(["node", "-e", _RUN, JS, filter_more], capture_output=True, text=True,
                         timeout=60, check=False)
    assert res.returncode == 0, res.stderr[-1500:]
    out = json.loads(res.stdout.strip().splitlines()[-1])
    assert out["before"] == [], "до обучения «архив» ничего не находит"
    assert out["sent"] == [{"q": "архив", "entry": "openVault()"}]
    assert out["after"] == ["Хранилище"], "после — находит Хранилище"
    assert out["noMissNoSend"] == 1, "без неудачного поиска ничего не уходит"
    assert out["foundNoSend"] == 1, "если поиск нашёл, учить нечему"


DSN = os.getenv("INFRAGRAM_TEST_DSN", "")


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
def test_on_real_postgres_the_threshold_holds():
    import asyncpg

    owners = (993641, 993642, 993643)
    word = "архивтест"

    async def go():
        conn = await asyncpg.connect(DSN)
        try:
            await conn.execute("DELETE FROM discovery_words WHERE word=$1", word)

            class P:  # одно соединение вместо пула: те же fetchrow/fetch
                fetchrow = staticmethod(conn.fetchrow)
                fetch = staticmethod(conn.fetch)

            p = P()
            await dw.record(p, owners[0], word, "openVault()")
            again = await dw.record(p, owners[0], word, "openVault()")
            stranger = await dw.words_for(p, 1)
            for o in owners[1:]:
                await dw.record(p, o, word, "openVault()")
            shared = await dw.words_for(p, 1)
            await conn.execute("DELETE FROM discovery_words WHERE word=$1", word)
            return again, stranger, shared
        finally:
            await conn.close()

    again, stranger, shared = asyncio.run(go())
    assert again is False
    assert word not in stranger.get("openVault()", [])
    assert word in shared.get("openVault()", [])
