"""Три списка SEO листаются — на живой базе. ДАННЫЕ СИНТЕТИЧЕСКИЕ.

РАЗРЫВ. Экран SEO научился честно писать «показаны 20 из 80», но листать было
нечем: остальные шестьдесят строк существовали только в базе. Ручка
`/api/miniapp/seo/list` отдаёт страницу любого из трёх списков теми же
запросами, что и сводка, плюс LIMIT/OFFSET.

Живая база нужна, а не заглушка: проверяем, что страницы не перекрываются, что
итог считается по всей выборке ВЛАДЕЛЬЦА и что чужие строки не попадают ни в
выдачу, ни в счёт.

Замыслы 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

OWNER = 995_961_1
STRANGER = 995_961_2
ROUTE = "/api/miniapp/seo/list"


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _clean(pool):
    owners = [OWNER, STRANGER]
    for table in ("seo_ai_suggestions", "bot_seo_suggestions", "search_memory"):
        await pool.execute(
            f"DELETE FROM {table} WHERE owner_id = ANY($1::bigint[])", owners)


async def _seed(pool):
    await _clean(pool)
    for i in range(7):
        await pool.execute(
            "INSERT INTO seo_ai_suggestions(owner_id, chan_id, title)"
            " VALUES($1,$2,$3)", OWNER, -100_700_000 - i, f"Синтет-канал {i}")
        await pool.execute(
            "INSERT INTO bot_seo_suggestions(owner_id, bot_id, name)"
            " VALUES($1,$2,$3)", OWNER, 880_700_000 + i, f"Синтет-бот {i}")
        await pool.execute(
            "INSERT INTO search_memory(owner_id, keyword, search_count)"
            " VALUES($1,$2,$3)", OWNER, f"синтет-слово-{i}", 100 - i)
    # Чужое: ни в выдачу, ни в счёт.
    await pool.execute(
        "INSERT INTO seo_ai_suggestions(owner_id, chan_id, title)"
        " VALUES($1,$2,'Чужой канал')", STRANGER, -100_800_001)
    await pool.execute(
        "INSERT INTO bot_seo_suggestions(owner_id, bot_id, name)"
        " VALUES($1,$2,'Чужой бот')", STRANGER, 880_800_001)
    await pool.execute(
        "INSERT INTO search_memory(owner_id, keyword, search_count)"
        " VALUES($1,'чужое-слово',999)", STRANGER)


def _ask(monkeypatch, query: str, uid: int = OWNER) -> dict:
    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request

    from services import mini_app_api, mini_app_growth

    monkeypatch.setattr(mini_app_api, "_get_uid", lambda r: uid)

    async def _go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _seed(pool)
            app = web.Application()
            mini_app_growth.setup_routes(app, pool)
            handler = next(
                r.handler for r in app.router.routes()
                if getattr(r.resource, "canonical", "") == ROUTE)
            resp = await handler(make_mocked_request("GET", ROUTE + query))
            return {"status": resp.status, **json.loads(resp.body)}
        finally:
            await _clean(pool)
            await pool.close()

    return _run(_go())


_KINDS = ("suggestions", "bots", "keywords")


@pytest.mark.parametrize("kind", _KINDS)
def test_stranica_nazyvaet_ves_itog(monkeypatch, kind):
    d = _ask(monkeypatch, f"?kind={kind}&limit=3&offset=0")
    assert len(d["items"]) == 3, d
    assert d["page"]["total"] == 7, "итог считается по всей выборке владельца"
    assert d["page"]["has_more"] is True


@pytest.mark.parametrize("kind", _KINDS)
def test_stranicy_vmeste_dayut_vse_po_odnomu_razu(monkeypatch, kind):
    seen = []
    for off in (0, 3, 6):
        d = _ask(monkeypatch, f"?kind={kind}&limit=3&offset={off}")
        seen += [json.dumps(i, sort_keys=True, default=str) for i in d["items"]]
    assert len(seen) == 7, seen
    assert len(set(seen)) == 7, "страницы перекрылись — часть строк видна дважды"
    assert _ask(monkeypatch, f"?kind={kind}&limit=3&offset=6")["page"]["has_more"] is False


@pytest.mark.parametrize("kind", _KINDS)
def test_chuzhoe_ne_pokazano_i_ne_poschitano(monkeypatch, kind):
    d = _ask(monkeypatch, f"?kind={kind}&limit=50")
    assert d["page"]["total"] == 7
    body = json.dumps(d["items"], ensure_ascii=False, default=str)
    assert "Чужой" not in body and "чужое" not in body, body


def test_neizvestnyi_spisok_otklonen_s_prichinoi(monkeypatch):
    d = _ask(monkeypatch, "?kind=vse_srazu&limit=3")
    assert d["status"] == 400
    assert "Неизвестный список" in json.dumps(d, ensure_ascii=False)


def test_vtoraya_stranica_ne_vidna_chuzhomu(monkeypatch):
    """Смещение не обходит владельца: у чужого своя выборка, а не наша."""
    d = _ask(monkeypatch, "?kind=suggestions&limit=50", uid=STRANGER)
    assert d["page"]["total"] == 1, d
    assert "Синтет-канал" not in json.dumps(d["items"], ensure_ascii=False)
