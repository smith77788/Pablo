"""Изобретение №36: утренний голос владельца отвечает цифрами, а не бодростью.

Границы, ради которых изобретение и делалось:

  * вопрос, который не разобран, не получает ответа наугад;
  * цифры настоящие, суммы складываются по валютам;
  * просьба РОВНО ОДНА, и нечего просить — так и сказано;
  * пока владелец не включил, ни одно голосовое не разбирается;
  * озвучки нет — тот же ответ текстом, а не тишина.
"""
from __future__ import annotations

import asyncio
import json
import os
import pathlib

import pytest

from services import owner_voice as ov

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 36_360_001
BOT_ID = 36_369_000
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def test_непонятый_вопрос_не_получает_ответа_наугад():
    assert ov.topic_of("а вот расскажи как там вообще дела у вселенной") == ov.UNKNOWN
    answer = ov.answer_text(ov.UNKNOWN, {"people": 9, "orders": 3})
    assert "Не разобрал вопрос" in answer
    assert "9" not in answer and "3" not in answer, "цифры к непонятому вопросу не клеим"


def test_знакомые_вопросы_узнаются():
    assert ov.topic_of("что вчера было") == ov.YESTERDAY
    assert ov.topic_of("сколько денег за сегодня") == ov.MONEY
    assert ov.topic_of("кто ждет ответа") == ov.WAITING
    assert ov.topic_of("что сегодня") == ov.TODAY


def test_суммы_не_смешиваются_в_одну_кучу():
    said = ov.money_text({"UAH": 150000, "USD": 20000})
    assert "1500 UAH" in said and "200 USD" in said
    assert ov.money_text({}) == "ноль"


def test_просьба_ровно_одна():
    many = ov.one_ask({"waiting": 4, "people": 30, "orders": 0})
    assert many.count("Просьба одна") == 1
    assert "4" in many, "просим про тех, кто ждёт: это дороже всего"
    assert ov.one_ask({"waiting": 0, "people": 0, "orders": 0}) == "Просьб нет: всё отвечено."


def test_занятость_не_выдумывается():
    quiet = ov.answer_text(ov.YESTERDAY, {"people": 0, "orders": 0, "money": {}, "waiting": 0})
    assert "Просьб нет" in quiet
    for invented in ("отличн", "молодец", "так держать", "продуктивн"):
        assert invented not in quiet.lower(), f"выдумана бодрость: {invented}"


def test_граница_дня_вчера_и_сегодня():
    import datetime as dt

    now = dt.datetime(2026, 12, 26, 9, 30, tzinfo=dt.timezone.utc)
    y_from, y_to = ov.day_bounds(ov.YESTERDAY, now)
    t_from, t_to = ov.day_bounds(ov.TODAY, now)
    assert y_to == t_from == dt.datetime(2026, 12, 26, tzinfo=dt.timezone.utc)
    assert y_from == dt.datetime(2026, 12, 25, tzinfo=dt.timezone.utc)
    assert t_to == dt.datetime(2026, 12, 27, tzinfo=dt.timezone.utc)


def test_выключенный_голос_виден_на_экране():
    off = ov.screen_text(False)
    assert "Выключено" in off and "/morning on" in off
    assert "наугад" in off, "честность про непонятый вопрос сказана сразу"


def test_дверь_утреннего_голоса_на_месте():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "owner_voice_handler.router" in main
    handler = (ROOT / "bot" / "handlers" / "owner_voice.py").read_text(encoding="utf-8")
    assert "raise SkipHandler" in handler, "выключено — апдейт идёт дальше, а не пропадает"


def test_пока_не_включено_голосовое_не_разбирается(pool):
    _run(_clean(pool))
    assert _run(ov.enabled(pool, OWNER)) is False
    _run(ov.switch(pool, OWNER, True))
    assert _run(ov.enabled(pool, OWNER)) is True
    _run(ov.switch(pool, OWNER, False))
    assert _run(ov.enabled(pool, OWNER)) is False


def test_цифры_берутся_из_своего_дня_и_по_валютам(pool):
    import datetime as dt

    _run(_clean(pool))
    now = dt.datetime.now(dt.timezone.utc)
    today = dt.datetime(now.year, now.month, now.day, tzinfo=dt.timezone.utc)
    yesterday = today - dt.timedelta(hours=10)
    client = OWNER + 11
    for when, cents, cur in ((yesterday, 150000, "UAH"), (yesterday, 20000, "USD"),
                             (today + dt.timedelta(minutes=1), 999900, "UAH")):
        _run(pool.execute(
            "INSERT INTO bot_sales_orders (owner_id, bot_id, customer_chat_id, total_cents,"
            " currency, status, created_at) VALUES ($1, $2, $3, $4, $5, 'confirmed', $6)",
            OWNER, BOT_ID, client, cents, cur, when))
    hist = json.dumps([{"role": "user", "content": "а рассрочка бывает"}])
    _run(pool.execute(
        "INSERT INTO bot_sales_dialogs (owner_id, bot_id, customer_chat_id, history, last_at)"
        " VALUES ($1, $2, $3, $4::jsonb, $5)", OWNER, BOT_ID, client, hist, yesterday))
    data = _run(ov.numbers(pool, OWNER, ov.YESTERDAY, now))
    assert data["orders"] == 2, "сегодняшний заказ во вчерашний день не попадает"
    assert data["money"] == {"UAH": 150000, "USD": 20000}
    assert data["waiting"] == 1, "клиент написал последним и ждёт"
    answer = ov.answer_text(ov.YESTERDAY, data)
    assert "1500 UAH" in answer and "200 USD" in answer
    assert answer.count("Просьба одна") == 1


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
    yield p
    _run(_clean(p))
    _run(p.close())


async def _clean(p):
    await p.execute("DELETE FROM bot_sales_orders WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM bot_sales_dialogs WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM platform_settings WHERE key=$1", ov.SETTING % OWNER)
