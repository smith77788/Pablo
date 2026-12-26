"""Продажа обратно в рекламу: без данных клиента (изобретение №43).

Границы, которые здесь стерегутся:

  * без адреса отчёта не уходит ничего;
  * в отправке нет персональных данных клиента;
  * засчитывается только подтверждённая продажа пришедшего по ссылке;
  * одна продажа засчитывается один раз;
  * не ушло — осталось неотправленным, а не потерялось;
  * адрес принимается только https и не достраивается.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import os
import pathlib

import pytest

from services import ad_conversions as ad

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 7_932_777
BOT_ID = 7_932_900
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


class _Resp:
    def __init__(self, status):
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _Http:
    def __init__(self, status=200):
        self.status = status
        self.sent: list[tuple[str, dict]] = []

    def post(self, url, json=None, timeout=None):
        self.sent.append((url, json or {}))
        return _Resp(self.status)

    async def close(self):
        return None


def test_в_отправке_нет_данных_клиента():
    body = ad.payload({"start_param": "olya", "order_id": 7, "total_cents": 60000,
                       "currency": "uah",
                       "created_at": dt.datetime(2026, 12, 20,
                                                 tzinfo=dt.timezone.utc)})
    assert body == {"event": "purchase", "label": "olya", "order_id": 7,
                    "amount_cents": 60000, "currency": "UAH",
                    "at": "2026-12-20T00:00:00+00:00"}
    assert "customer" not in body and "phone" not in body and "name" not in body


def test_адрес_принимается_только_https():
    assert ad.valid_url("https://ads.example.com/postback") == (
        "https://ads.example.com/postback")
    assert ad.valid_url("ads.example.com") == "", "схему не достраиваем"
    assert ad.valid_url("http://ads.example.com") == ""
    assert ad.valid_url("") == ""


def test_экран_говорит_что_без_адреса_ничего_не_уходит():
    text = ad.screen_text("", [])
    assert "никуда ничего не уходит" in text
    full = ad.screen_text("https://ads.example.com/p", [
        {"start_param": "olya", "order_id": 7, "total_cents": 60000,
         "currency": "UAH", "created_at": None}], {"sent": 1, "left": 0})
    assert "нет персональных данных клиента" in text and "ни переписки" in text
    assert "заказ 7" in full and "Последняя отправка" in full


def test_дверь_заведена_в_проде():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "ad_conversions_handler.router" in main
    assert '_resilient("ad_conversions"' in main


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
    await p.execute("DELETE FROM bot_deep_links WHERE bot_id=$1", BOT_ID)
    await p.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID)
    await p.execute("DELETE FROM platform_settings WHERE key=ANY($1::text[])",
                    [ad.URL_KEY % OWNER, ad.SENT_KEY % OWNER])


async def _seed(p):
    await _clean(p)
    await p.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, is_active)"
        " VALUES($1,$2,$3,'ad_bot',TRUE) ON CONFLICT (bot_id) DO NOTHING",
        BOT_ID, OWNER, f"1:ad-test-{BOT_ID}")
    persona = await p.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name, currency, is_active)"
        " VALUES($1,$2,'Пекарня','UAH',TRUE) RETURNING id", OWNER, BOT_ID)
    link = await p.fetchval(
        "INSERT INTO bot_deep_links(bot_id, name, start_param)"
        " VALUES($1,'Канал Оли','olya') RETURNING id", BOT_ID)
    await p.execute(
        "INSERT INTO deep_link_visits(link_id, user_id, visited_at)"
        " VALUES($1,$2, NOW() - INTERVAL '2 days')", link, 7_932_001)
    for status in ("done", "cancelled"):
        await p.execute(
            "INSERT INTO bot_sales_orders(owner_id, bot_id, persona_id,"
            " customer_chat_id, total_cents, currency, status, created_at)"
            " VALUES($1,$2,$3,$4,60000,'UAH',$5, NOW())",
            OWNER, BOT_ID, persona, 7_932_001, status)
    # Заказ человека, который по ссылке не приходил: рекламе он не её.
    await p.execute(
        "INSERT INTO bot_sales_orders(owner_id, bot_id, persona_id,"
        " customer_chat_id, total_cents, currency, status, created_at)"
        " VALUES($1,$2,$3,$4,90000,'UAH','done', NOW())",
        OWNER, BOT_ID, persona, 7_932_555)
    return int(link)


def test_без_адреса_ничего_не_уходит(pool):
    _run(_seed(pool))
    http = _Http()
    out = _run(ad.push(pool, OWNER, http))
    assert out == {"url": "", "sent": 0, "left": 1}
    assert http.sent == [], "адреса нет — отправок нет"


def test_засчитывается_только_своя_подтверждённая_продажа(pool):
    _run(_seed(pool))
    assert _run(ad.set_url(pool, OWNER, "https://ads.example.com/p")) is True
    rows = _run(ad.pending(pool, OWNER))
    assert len(rows) == 1, f"отменённый и чужой заказ рекламе не её: {rows}"
    assert rows[0]["start_param"] == "olya"
    http = _Http()
    out = _run(ad.push(pool, OWNER, http))
    assert out["sent"] == 1 and out["left"] == 0
    url, body = http.sent[0]
    assert url == "https://ads.example.com/p" and body["label"] == "olya"
    assert _run(ad.pending(pool, OWNER)) == [], "одна продажа — одна отправка"
    again = _Http()
    assert _run(ad.push(pool, OWNER, again))["sent"] == 0
    assert again.sent == [], "второй раз рекламе ту же продажу не отдаём"


def test_не_ушло_осталось_неотправленным(pool):
    _run(_seed(pool))
    _run(ad.set_url(pool, OWNER, "https://ads.example.com/p"))
    out = _run(ad.push(pool, OWNER, _Http(status=500)))
    assert out["sent"] == 0 and out["left"] == 1
    assert len(_run(ad.pending(pool, OWNER))) == 1, (
        "не принято отчётом — продажа осталась неотправленной")
    good = _Http()
    assert _run(ad.push(pool, OWNER, good))["sent"] == 1, "уйдёт в следующий раз"
