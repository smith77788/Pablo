"""Карта спроса: незакрытый спрос идёт новым продавцам (изобретение №12).

Новому продавцу нечем зацепиться, а сеть каждый день слышит спрос, который не
закрыл никто. Этот спрос и отдаём новичкам. Здесь стерегутся границы, без
которых польза превратилась бы в торговлю людьми:

  * в карту пишется только сам запрос: ни chat_id, ни имени, ни контакта;
  * сводка уходит не чаще раза в сутки и только включившим показ в поиске;
  * сводка идёт НОВЫМ продавцам, у старых уже есть входящие;
  * счётчик честный: сколько раз искали, столько и написано;
  * спрос попадает в карту только когда товара не нашлось ни у кого.
"""
from __future__ import annotations

import asyncio
import os
import pathlib

import pytest

from services import demand_map as dm

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
NEW_OWNER = 7_712_001
OLD_OWNER = 7_712_002
NEW_BOT = 7_712_900
OLD_BOT = 7_712_901
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def test_в_карте_нет_людей():
    """Схема карты спроса не должна хранить ни одного признака человека."""
    sql = next(ROOT.glob("schema_v*_net_demand.sql")).read_text(encoding="utf-8")
    body = sql[sql.index("CREATE TABLE IF NOT EXISTS net_demand ("):]
    body = body[:body.index(");")].lower()
    for forbidden in ("chat_id", "user_id", "username", "phone", "buyer"):
        assert forbidden not in body, f"в карте спроса появился человек: {forbidden}"


def test_сводка_честно_считает_и_не_обещает_лидов():
    text = dm.digest_text([{"word": "пуховик", "asks": 12}, {"word": "коляска", "asks": 3}])
    assert "пуховик — 12 раз" in text and "коляска — 3 раз" in text
    assert "лид" not in text.lower(), "сводка не должна выдавать спрос за заявки"
    assert "контакт" in text.lower(), "продавцу надо честно сказать, что людей здесь нет"
    assert dm.digest_text([]) == "", "пустую сводку слать незачем"


def test_дверь_заведена_в_проде():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert '_resilient("demand_map"' in main, "рассылка сводки не запускается"
    ns = (ROOT / "bot" / "handlers" / "net_search.py").read_text(encoding="utf-8")
    assert "record_miss" in ns, "незакрытый запрос из чата не попадает в карту"
    be = (ROOT / "services" / "buyer_errand.py").read_text(encoding="utf-8")
    assert "record_miss" in be, "поручение без находки не попадает в карту"


# --- живой Postgres --------------------------------------------------------

@pytest.fixture(scope="module")
def pool():
    if not DSN:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    import asyncpg

    async def _mk():
        return await asyncpg.create_pool(DSN, min_size=1, max_size=2)

    try:
        p = _run(_mk())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    _run(_clean(p))
    yield p
    _run(_clean(p))
    _run(p.close())


async def _clean(p):
    await p.execute("DELETE FROM net_demand WHERE query_text LIKE 'ТЕСТ%'")
    await p.execute("DELETE FROM net_demand_digests WHERE owner_id = ANY($1::bigint[])",
                    [NEW_OWNER, OLD_OWNER])
    await p.execute("DELETE FROM bot_sales_personas WHERE owner_id = ANY($1::bigint[])",
                    [NEW_OWNER, OLD_OWNER])
    await p.execute("DELETE FROM seller_public WHERE owner_id = ANY($1::bigint[])",
                    [NEW_OWNER, OLD_OWNER])
    await p.execute("DELETE FROM managed_bots WHERE bot_id = ANY($1::bigint[])",
                    [NEW_BOT, OLD_BOT])


async def _seed_sellers(p):
    for owner, bot_id, age_days, in_search in (
            (NEW_OWNER, NEW_BOT, 2, True), (OLD_OWNER, OLD_BOT, 400, True)):
        await p.execute(
            "INSERT INTO managed_bots(bot_id, added_by, token, username, is_active) "
            "VALUES($1,$2,$4,$3,TRUE) ON CONFLICT (bot_id) DO UPDATE SET is_active=TRUE",
            bot_id, owner, f"dm_bot_{bot_id}", f"1:dm-test-{bot_id}")
        pid = await p.fetchval(
            "INSERT INTO bot_sales_personas(owner_id, bot_id, name, currency) "
            "VALUES($1,$2,'Магазин','uah') RETURNING id", owner, bot_id)
        await p.execute(
            "UPDATE bot_sales_personas SET created_at = now() - ($2 || ' days')::interval "
            "WHERE id=$1", pid, str(age_days))
        await p.execute(
            "INSERT INTO seller_public(owner_id, published, in_search) VALUES($1,TRUE,$2) "
            "ON CONFLICT (owner_id) DO UPDATE SET in_search=$2", owner, in_search)


def test_спрос_копится_и_считается(pool):
    _run(_clean(pool))
    for _ in range(3):
        assert _run(dm.record_miss(pool, ["пуховик"], "ТЕСТ пуховик")) is True
    assert _run(dm.record_miss(pool, [], "ТЕСТ пусто")) is False, "пустой запрос — не спрос"
    rows = _run(dm.top_demand(pool))
    got = {r["word"]: r["asks"] for r in rows}
    assert got.get("пуховик", 0) >= 3


def test_однократный_запрос_ещё_не_спрос(pool):
    _run(_clean(pool))
    _run(dm.record_miss(pool, ["единорог"], "ТЕСТ единорог"))
    words = [r["word"] for r in _run(dm.top_demand(pool))]
    assert "единорог" not in words, "о чём спросили однажды, сводкой не считается"


def test_сводка_уходит_новому_продавцу_и_раз_в_сутки(pool, monkeypatch):
    _run(_clean(pool))
    _run(_seed_sellers(pool))
    for _ in range(3):
        _run(dm.record_miss(pool, ["пуховик"], "ТЕСТ пуховик"))
    box: list = []

    async def _send(session, token, chat_id, text, buttons=None, reply_markup=None,
                    disable_notification=False, **kw):
        box.append({"chat_id": int(chat_id), "text": text})
        return True, None

    from services import bot_api
    monkeypatch.setattr(bot_api, "send_message", _send)
    out = _run(dm.sweep(pool, object(), "1:main"))
    assert out["sent"] == 1, f"сводка ушла не одному новому продавцу: {out}"
    assert [m["chat_id"] for m in box] == [NEW_OWNER], (
        "сводка ушла старому продавцу, у которого и так есть входящие")
    assert "пуховик" in box[0]["text"]
    again = _run(dm.sweep(pool, object(), "1:main"))
    assert again["sent"] == 0 and len(box) == 1, "вторая сводка за сутки"


def test_без_показа_в_поиске_сводки_нет(pool, monkeypatch):
    _run(_clean(pool))
    _run(_seed_sellers(pool))
    _run(pool.execute("UPDATE seller_public SET in_search=FALSE WHERE owner_id=$1", NEW_OWNER))
    for _ in range(3):
        _run(dm.record_miss(pool, ["пуховик"], "ТЕСТ пуховик"))
    box: list = []

    async def _send(session, token, chat_id, text, **kw):
        box.append(chat_id)
        return True, None

    from services import bot_api
    monkeypatch.setattr(bot_api, "send_message", _send)
    out = _run(dm.sweep(pool, object(), "1:main"))
    assert out["sent"] == 0 and box == [], (
        "продавцу, не включившему показ в поиске, сеть писать не должна")
