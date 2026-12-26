"""Самые дорогие минуты: очередь идёт по деньгам, а не по времени (изобретение №19).

Диалог, который ждёт человека, стоит денег: чем дольше молчание, тем меньше
шанс, что клиент ещё купит. Очередь ставит первым тот диалог, где за следующую
минуту сгорит больше всего. Здесь стерегутся границы, без которых это стало бы
красивым, но лживым числом:

  * сумма берётся из живой заявки; нет заявки — из среднего заказа владельца,
    и строка честно говорит «оценка»; нет и его — «сумма неизвестна», и число
    не придумывается;
  * **суммы складываются по валютам**: диалоги в разных валютах не
    сравниваются и выводятся раздельно, общего «итого» нет;
  * в очереди только те, где последним говорил клиент: если человек уже
    ответил, деньги не горят;
  * чужой владелец в очереди не появляется;
  * экран ничего не пишет клиенту и ничего не меняет в базе.
"""
from __future__ import annotations

import asyncio
import os
import pathlib
from datetime import datetime, timedelta, timezone

import pytest

from services import money_queue as mq

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 7_913_777
OTHER = 7_913_778
BOT_ID = 7_913_900
CLIENT_A = 7_913_001
CLIENT_B = 7_913_002
CLIENT_C = 7_913_003
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def test_шанс_падает_с_ожиданием_и_не_уходит_в_ноль():
    assert mq.chance_left(0) == 1.0
    assert mq.chance_left(5) > mq.chance_left(30) > mq.chance_left(60)
    assert mq.chance_left(60) > mq.chance_left(24 * 60)
    assert mq.chance_left(30 * 24 * 60) >= mq.CHANCE_FLOOR, (
        "клиент может вернуться сам — ноль был бы враньём")
    for m in (0, 1, 7, 42, 500, 5000):
        assert 0.0 < mq.chance_left(m) <= 1.0


def test_первая_минута_дороже_часовой():
    val = 100_000
    assert mq.burn_cents(val, 1) > mq.burn_cents(val, 120), (
        "очередь обязана ставить свежий диалог выше залежавшегося при равной сумме")
    assert mq.burn_cents(0, 5) == 0, "без суммы сгорать нечему"
    assert mq.burn_cents(val, 5) >= 0


def test_в_очереди_только_те_кого_не_ответили():
    assert mq.client_spoke_last([{"role": "user", "content": "почём?"}])
    assert not mq.client_spoke_last([{"role": "user", "content": "почём?"},
                                     {"role": "assistant", "content": "200"}])
    assert not mq.client_spoke_last([]), "пустая история — не повод будить человека"
    assert not mq.client_spoke_last(None)
    assert mq.client_spoke_last('[{"role": "user", "content": "?"}]'), (
        "asyncpg отдаёт jsonb строкой — её тоже надо понимать")


def test_текст_не_врёт_про_оценку_и_про_валюты():
    rows = [
        {"chat_id": CLIENT_A, "minutes": 12.0, "value_cents": 250000, "currency": "UAH",
         "source": "order", "burn_cents": 4000, "chance": 0.7, "stage": "offer",
         "summary": "<b>хлеб</b>", "assigned_user_id": None},
        {"chat_id": CLIENT_B, "minutes": 40.0, "value_cents": 90000, "currency": "USD",
         "source": "average", "burn_cents": 900, "chance": 0.4, "stage": "consult",
         "summary": "", "assigned_user_id": None},
        {"chat_id": CLIENT_C, "minutes": 80.0, "value_cents": 0, "currency": "USD",
         "source": "unknown", "burn_cents": 0, "chance": 0.3, "stage": "consult",
         "summary": "", "assigned_user_id": None},
    ]
    text = mq.queue_text(rows)
    assert "UAH" in text and "USD" in text, "валюты показываются раздельно"
    assert "итого" not in text.lower(), "общего итога по разным валютам быть не может"
    assert "оценка" in text.lower()
    assert "сумма неизвестна" in text, "непонятную сумму нельзя выдавать за посчитанную"
    assert "<b>хлеб</b>" not in text, "сводка обязана экранироваться"
    assert "Никто не ждёт" in mq.queue_text([])


def test_напоминание_молчит_когда_сумма_неизвестна():
    unknown = [{"chat_id": CLIENT_C, "minutes": 90.0, "value_cents": 0, "currency": "",
                "source": "unknown", "burn_cents": 0, "chance": 0.3, "stage": "",
                "summary": "", "assigned_user_id": None}]
    assert mq.ping_text(unknown) == "", "будить владельца выдуманным числом нельзя"
    assert mq.ping_text([]) == ""
    known = [{"chat_id": CLIENT_A, "minutes": 20.0, "value_cents": 250000, "currency": "UAH",
              "source": "order", "burn_cents": 5000, "chance": 0.5, "stage": "",
              "summary": "", "assigned_user_id": None}]
    assert "/queue" in mq.ping_text(known)


def test_дверь_заведена_в_проде():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "money_queue_handler.router" in main, "экрана очереди нет в боте"
    assert '_resilient("money_queue"' in main, "обход очереди не запускается"
    handler = (ROOT / "bot" / "handlers" / "money_queue.py").read_text(encoding="utf-8")
    assert 'Command("queue")' in handler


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
    for owner in (OWNER, OTHER):
        await p.execute("DELETE FROM bot_sales_dialogs WHERE owner_id=$1", owner)
        await p.execute("DELETE FROM bot_sales_orders WHERE owner_id=$1", owner)
        await p.execute("DELETE FROM bot_sales_products WHERE owner_id=$1", owner)
        await p.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", owner)
    await p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID)


async def _dialog(p, owner, chat_id, *, minutes, history, persona):
    await p.execute(
        "INSERT INTO bot_sales_dialogs(bot_id, customer_chat_id, owner_id, persona_id,"
        " stage, history, handed_off, handed_off_at, last_at, summary)"
        " VALUES($1,$2,$3,$4,'consult',$5::jsonb,TRUE,now(),$6,'')",
        BOT_ID, chat_id, owner, persona, history,
        datetime.now(timezone.utc) - timedelta(minutes=minutes))


async def _seed(p):
    await _clean(p)
    await p.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, is_active) "
        "VALUES($1,$2,$3,'mq_bot',TRUE) ON CONFLICT (bot_id) DO UPDATE SET is_active=TRUE",
        BOT_ID, OWNER, f"1:mq-test-{BOT_ID}")
    persona = await p.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name, currency) "
        "VALUES($1,$2,'Пекарня','UAH') RETURNING id", OWNER, BOT_ID)
    waiting = '[{"role": "user", "content": "беру?"}]'
    answered = ('[{"role": "user", "content": "беру?"},'
                ' {"role": "assistant", "content": "да"}]')
    await _dialog(p, OWNER, CLIENT_A, minutes=10, history=waiting, persona=persona)
    await _dialog(p, OWNER, CLIENT_B, minutes=10, history=waiting, persona=persona)
    await _dialog(p, OWNER, CLIENT_C, minutes=90, history=answered, persona=persona)
    # У A — живая заявка на крупную сумму, у B заявки нет.
    await p.execute(
        "INSERT INTO bot_sales_orders(owner_id, bot_id, persona_id, customer_chat_id,"
        " total_cents, currency, status) VALUES($1,$2,$3,$4,500000,'UAH','new')",
        OWNER, BOT_ID, persona, CLIENT_A)
    await p.execute(
        "INSERT INTO bot_sales_orders(owner_id, bot_id, persona_id, customer_chat_id,"
        " total_cents, currency, status) VALUES($1,$2,$3,$4,20000,'UAH','done')",
        OWNER, BOT_ID, persona, CLIENT_C)
    return int(persona)


def test_очередь_ставит_первым_того_у_кого_дороже_минута(pool):
    _run(_seed(pool))
    rows = _run(mq.queue(pool, OWNER))
    ids = [r["chat_id"] for r in rows]
    assert ids[:2] == [CLIENT_A, CLIENT_B], (
        f"первым должен стоять крупный заказ, а не ранний: {ids}")
    assert CLIENT_C not in ids, "на отвеченный диалог очередь не жалуется"
    a = rows[0]
    assert a["source"] == "order" and a["value_cents"] == 500000
    assert rows[1]["source"] == "average" and rows[1]["value_cents"] == 20000, (
        "без заявки берём средний заказ владельца и говорим об этом")
    assert a["burn_cents"] > rows[1]["burn_cents"]
    assert _run(mq.queue(pool, OTHER)) == [], "чужая очередь пуста"


def test_очередь_не_трогает_базу(pool):
    _run(_seed(pool))
    before = _run(pool.fetchval(
        "SELECT count(*) FROM bot_sales_dialogs WHERE owner_id=$1", OWNER))
    stages = _run(pool.fetch(
        "SELECT customer_chat_id, stage, handed_off FROM bot_sales_dialogs"
        " WHERE owner_id=$1 ORDER BY customer_chat_id", OWNER))
    _run(mq.queue(pool, OWNER))
    assert _run(pool.fetchval(
        "SELECT count(*) FROM bot_sales_dialogs WHERE owner_id=$1", OWNER)) == before
    after = _run(pool.fetch(
        "SELECT customer_chat_id, stage, handed_off FROM bot_sales_dialogs"
        " WHERE owner_id=$1 ORDER BY customer_chat_id", OWNER))
    assert [dict(r) for r in stages] == [dict(r) for r in after], (
        "экран очереди обязан только читать")


def test_напоминание_не_чаще_раза_в_час(pool):
    """Троттл помнит база, а не процесс: перезапуск не шлёт лишнего."""
    _run(pool.execute("DELETE FROM platform_settings WHERE key=$1",
                      mq.PING_KEY % OWNER))
    assert _run(mq.may_ping(pool, OWNER, now=1000.0))
    _run(mq.mark_pinged(pool, OWNER, now=1000.0))
    assert not _run(mq.may_ping(pool, OWNER, now=1000.0 + mq.PING_EVERY_S - 1))
    assert _run(mq.may_ping(pool, OWNER, now=1000.0 + mq.PING_EVERY_S))
    _run(pool.execute("DELETE FROM platform_settings WHERE key=$1",
                      mq.PING_KEY % OWNER))


def test_обход_будит_владельца_один_раз(pool):
    _run(_seed(pool))
    _run(pool.execute("DELETE FROM platform_settings WHERE key=$1",
                      mq.PING_KEY % OWNER))
    box: list = []

    class _Bot:
        """Телеграм-бот в обходе: только собираем, что ушло бы владельцу."""

        sent = box

        async def send_message(self, chat_id, text, **kw):
            box.append({"chat_id": int(chat_id), "text": text})

    sent = _run(mq.sweep(pool, _Bot()))
    assert sent == 1 and box and box[0]["chat_id"] == OWNER
    assert str(CLIENT_A) in box[0]["text"], "будим ради самой дорогой минуты"
    assert _run(mq.sweep(pool, _Bot())) == 0, "второй раз за час владельца не трогаем"
    _run(pool.execute("DELETE FROM platform_settings WHERE key=$1",
                      mq.PING_KEY % OWNER))
