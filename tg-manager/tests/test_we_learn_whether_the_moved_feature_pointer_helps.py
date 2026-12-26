"""Помогает ли людям указатель «функция переехала» — видно по живым людям.

РАЗРЫВ (26.12.2026). Указатель (`mini_app/screens/door_moves.js`) тесты
проверяют до клика: кому показан, кому нет, куда ведёт. Но открыл ли человек
функцию новой дверью или снял указатель не читая — нигде не оставалось
следа. Без этого нельзя честно сказать, работает ли изобретение.

Теперь каждый исход (показали, открыли, сняли) уходит на сервер один раз на
владельца и переезд (`services/door_move_outcomes.py`, таблица v624), а
админ видит сводку на экране «Статистика». Здесь проверяется вся цепочка:
клиент отправляет исходы, ручка принимает только переезды генома и три
исхода, повтор не множит строки, сводка считает владельцев.
"""
from __future__ import annotations

import asyncio
import json
import os
import pathlib
import shutil
import subprocess

import pytest
from services import door_move_outcomes as dmo

ROOT = pathlib.Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "door_moves.js").read_text(encoding="utf-8")
ADMIN_JS = (ROOT / "mini_app" / "screens" / "app_settings.js").read_text(encoding="utf-8")
ADMIN_PY = (ROOT / "services" / "mini_app_admin.py").read_text(encoding="utf-8")
VAULT = "home:Хранилище>tile:Хранилище"


def test_only_genome_moves_and_three_outcomes_are_accepted():
    assert VAULT in dmo.known_moves(), "переезд Хранилища записан в геноме"
    assert dmo.validate(VAULT, "opened") is None
    assert dmo.validate(VAULT, "liked") == "Неизвестный исход указателя"
    assert dmo.validate("что угодно", "shown") == "Такого переезда нет"
    assert dmo.validate(None, "shown") == "Такого переезда нет"


class _Pool:
    """Ровно та семантика, что в Postgres: PRIMARY KEY + ON CONFLICT DO NOTHING."""

    def __init__(self):
        self.rows: set[tuple] = set()

    async def fetchrow(self, sql, owner, move, outcome):
        assert "ON CONFLICT DO NOTHING" in sql
        key = (owner, move, outcome)
        if key in self.rows:
            return None
        self.rows.add(key)
        return {"owner_id": owner}

    async def fetch(self, sql):
        agg: dict[tuple, int] = {}
        for _o, m, out in self.rows:
            agg[(m, out)] = agg.get((m, out), 0) + 1
        return [{"move_id": m, "outcome": o, "n": n} for (m, o), n in agg.items()]


def test_a_repeat_does_not_inflate_and_the_report_counts_owners():
    pool = _Pool()

    async def go():
        assert await dmo.record(pool, 1, VAULT, "shown") is True
        assert await dmo.record(pool, 1, VAULT, "shown") is False
        await dmo.record(pool, 2, VAULT, "shown")
        await dmo.record(pool, 1, VAULT, "opened")
        await dmo.record(pool, 2, VAULT, "dismissed")
        return await dmo.report(pool)

    rep = {r["id"]: r for r in asyncio.run(go())}
    assert rep[VAULT]["shown"] == 2 and rep[VAULT]["opened"] == 1 and rep[VAULT]["dismissed"] == 1
    assert rep[VAULT]["to"] == "Разделы → Продажи"
    other = [r for k, r in rep.items() if k != VAULT]
    assert all(r["shown"] == r["opened"] == r["dismissed"] == 0 for r in other)


def test_the_route_checks_input_and_admin_stats_carry_the_report():
    assert 'add_post("/api/miniapp/door_moves/outcome", door_move_outcome)' in ADMIN_PY
    body = ADMIN_PY.split("async def door_move_outcome", 1)[1].split("async def ", 1)[0]
    assert "_dmo.validate(" in body and "_dmo.record(" in body
    assert body.index("_dmo.validate(") < body.index("_dmo.record("), "проверка до записи"
    assert 'stats["door_moves"] = await _dmo.report(pool)' in ADMIN_PY
    assert "_admDoorMovesHtml(s.door_moves)" in ADMIN_JS
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text(encoding="utf-8")
    assert "POST /api/miniapp/door_moves/outcome\n" in snap


_RUN = r"""
const vm = require('vm');
const store = {}, calls = [], sent = [];
const box = {innerHTML: ''};
const ctx = {
  localStorage: {getItem: k => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); }},
  document: {getElementById: id => (id === 'doorMoves' ? box : null)},
  esc: s => String(s), replayAction: c => calls.push(c), _freqLoad: () => usage,
  api: (path, opts) => { sent.push([path, opts.method, JSON.parse(opts.body)]); return Promise.reject(new Error('сеть')); },
  openVault() {}, Date, JSON, Number, Set, Object, String, Promise,
};
let usage = {'openVault()': {count: 3}};
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(process.argv[1] + '\nthis.DOOR_MOVES = DOOR_MOVES;', ctx);
ctx.DOOR_MOVES.length = 0;
const mv = {id: 'home:Хранилище>tile:Хранилище', opener: 'openVault', was: 'openVault()',
  title: 'Хранилище', from: 'Главная', to: 'Разделы → Продажи', entry: 'openVault()', since: '2026-12-26'};
ctx.DOOR_MOVES.push(mv);
const now = Date.parse('2026-12-27');
ctx.Date = {now: () => now, parse: Date.parse};
vm.runInContext('doorMovesHome()', ctx);
vm.runInContext('doorMoveOpen(0)', ctx);
ctx.DOOR_MOVES.push(Object.assign({}, mv, {id: 'b', was: 'openB()', entry: 'openB()'}));
usage = {'openB()': {count: 1}};
vm.runInContext('doorMovesHome()', ctx);
vm.runInContext('doorMoveDismiss(0)', ctx);
setTimeout(() => console.log(JSON.stringify({sent, calls})), 20);
"""


@pytest.mark.skipif(not shutil.which("node"), reason="нужен node")
def test_the_pointer_reports_what_the_person_did_and_a_network_error_is_silent():
    res = subprocess.run(["node", "-e", _RUN, JS], capture_output=True, text=True, timeout=60, check=False)
    assert res.returncode == 0, res.stderr[-1500:]
    out = json.loads(res.stdout.strip().splitlines()[-1])
    got = [(p, m, b["move_id"], b["outcome"]) for p, m, b in out["sent"]]
    url = "/api/miniapp/door_moves/outcome"
    assert got == [(url, "POST", VAULT, "shown"), (url, "POST", VAULT, "opened"),
                   (url, "POST", "b", "shown"), (url, "POST", "b", "dismissed")], got
    assert out["calls"] == ["openVault()"], "сбой учёта не мешает открыть функцию"


DSN = os.getenv("INFRAGRAM_TEST_DSN", "")


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
def test_on_real_postgres_one_row_per_owner_move_and_outcome():
    import asyncpg

    owner = 993623

    async def go():
        conn = await asyncpg.connect(DSN)
        try:
            await conn.execute("DELETE FROM door_move_outcomes WHERE owner_id=$1", owner)

            class P:  # одно соединение вместо пула: те же fetchrow/fetch
                fetchrow = staticmethod(conn.fetchrow)
                fetch = staticmethod(conn.fetch)

            p = P()
            first = await dmo.record(p, owner, VAULT, "shown")
            again = await dmo.record(p, owner, VAULT, "shown")
            await dmo.record(p, owner, VAULT, "opened")
            n = await conn.fetchval("SELECT COUNT(*) FROM door_move_outcomes WHERE owner_id=$1", owner)
            bad = None
            try:
                await conn.execute("INSERT INTO door_move_outcomes VALUES ($1, $2, 'liked')", owner, VAULT)
            except asyncpg.CheckViolationError as exc:
                bad = exc
            rep = {r["id"]: r for r in await dmo.report(p)}
            await conn.execute("DELETE FROM door_move_outcomes WHERE owner_id=$1", owner)
            return first, again, n, bad, rep
        finally:
            await conn.close()

    first, again, n, bad, rep = asyncio.run(go())
    assert (first, again, n) == (True, False, 2)
    assert bad is not None, "база сама не пускает чужой исход"
    assert rep[VAULT]["shown"] >= 1 and rep[VAULT]["opened"] >= 1
