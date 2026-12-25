"""«Спросить у своих»: друзья голосуют, итог доходит до продавца (изобретение №6).

Покупка часто решается вместе, и раньше это происходило вне Infragram: человек
уходил в чат друзей со скриншотами, а продавец не знал ничего. Теперь варианты
уходят в чат друзей анонимным опросом, а итог приходит и покупателю, и продавцу.

Здесь стерегутся обещания, нарушение которых делает эту дверь вредной:

  * в чужой чат бот пишет РОВНО ОДИН опрос и ничего больше;
  * итог уходит один раз: повторное закрытие опроса никого не трогает;
  * опрос анонимный, и продавцу уходит только итог — без имён голосовавших;
  * ничья — это не выбор: «победителя» по порядку вариантов не выдумываем;
  * в подборке 2–4 варианта; повторное нажатие снимает вариант;
  * опрос без фото лучше неотправленного: медиа в вариантах пробуется один раз.
"""
from __future__ import annotations

import asyncio
import os
import pathlib

import pytest

from services import ask_friends as af

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
BUYER = 7_412_001
OWNER = 7_412_777
BOT_ID = 7_412_900
FRIENDS_CHAT = -100_7412_555
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


P1 = {"id": 11, "name": "Коляска синяя", "price_cents": 1200_00, "currency": "UAH",
      "disclose_prices": True, "attributes": {"photo": "https://example.org/a.jpg"}}
P2 = {"id": 12, "name": "Коляска серая", "price_cents": 1400_00, "currency": "UAH",
      "disclose_prices": True, "attributes": {}}


def test_опрос_собирается_из_вариантов():
    payload = af.poll_payload([P1, P2])
    assert payload and len(payload["options"]) == 2
    assert payload["is_anonymous"] is True, "продавцу не нужны имена голосовавших"
    assert payload["options"][0]["media"]["media"] == "https://example.org/a.jpg"
    assert "media" not in payload["options"][1], "фото там нет — и не придумываем"
    assert "Коляска синяя" in payload["options"][0]["text"]
    assert af.poll_payload([P1]) is None, "один вариант — это не голосование"


def test_загруженное_фото_в_опрос_не_кладём():
    from services import sales_photos
    assert af.option_media({"attributes": {"photo": sales_photos.UPLOADED}}) == ""


def test_ничья_не_объявляется_выбором():
    assert af.winner_of([11, 12], [2, 2]) is None
    assert af.winner_of([11, 12], [0, 0]) is None
    assert af.winner_of([11, 12], [3, 1]) == (11, 3, 4)


def test_итог_продавцу_без_имён_и_с_честной_ничьёй():
    tie = af.seller_text([P1, P2], [2, 2])
    assert "разделились" in tie and "Коляска синяя" not in tie
    won = af.seller_text([P1, P2], [3, 1], buyer={"first_name": "Оля", "username": "olya"})
    assert "Коляска синяя" in won and "3 из 4" in won
    assert "Оля" in won and "@olya" in won


def test_итог_покупателю_показывает_все_голоса():
    text = af.buyer_text([P1, P2], [3, 1])
    assert "Коляска синяя" in text and "Коляска серая" in text and "✅" in text


def test_ссылка_зовёт_бота_в_чат_друзей():
    assert af.group_link("shop_bot", 7) == "https://t.me/shop_bot?startgroup=ask7"
    assert af.parse_group_param("ask7") == 7
    assert af.parse_group_param("askx") == 0 and af.parse_group_param("net7") == 0


def test_дверь_заведена_в_проде():
    ar = (ROOT / "services" / "auto_responder.py").read_text(encoding="utf-8")
    assert '"poll",' in ar, "Telegram не доставит итог опроса без типа poll"
    assert "ask_friends" in ar, "ссылка в чат друзей и итог опроса не подключены"
    sc = (ROOT / "services" / "sales_showcase.py").read_text(encoding="utf-8")
    assert "Спросить у своих" in sc, "кнопки на карточке товара нет"
    assert sorted(ROOT.glob("schema_v*_ask_friends.sql")), "таблицы голосований нет в схеме"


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
    await p.execute("DELETE FROM ask_friends_votes WHERE buyer_chat_id=$1", BUYER)
    await p.execute("DELETE FROM bot_sales_products WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID)


async def _seed(p):
    await _clean(p)
    await p.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, is_active) "
        "VALUES($1,$2,'1:ask-test','ask_shop_bot',TRUE) "
        "ON CONFLICT (bot_id) DO UPDATE SET is_active=TRUE", BOT_ID, OWNER)
    pid = await p.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name, currency, can_take_orders) "
        "VALUES($1,$2,'Детский мир','uah',TRUE) RETURNING id", OWNER, BOT_ID)
    ids = []
    for name, price in (("Коляска синяя", 120000), ("Коляска серая", 140000)):
        ids.append(await p.fetchval(
            "INSERT INTO bot_sales_products(persona_id, owner_id, name, price_cents, currency) "
            "VALUES($1,$2,$3,$4,'UAH') RETURNING id", pid, OWNER, name, price))
    return ids


class _Http:
    """Заглушка сессии: сюда не обращаются, запросы перехвачены monkeypatch."""

    name = "http-stub"


@pytest.fixture
def api(monkeypatch):
    """Телеграм в коробке: что ушло методом и кому."""
    box: dict = {"calls": [], "messages": []}

    async def _call(session, token, method, **params):
        box["calls"].append({"method": method, "params": params})
        if method == "sendPoll":
            return {"ok": True, "result": {"message_id": 501,
                                           "poll": {"id": "poll-xyz"}}}
        return {"ok": True, "result": {}}

    async def _send(session, token, chat_id, text, buttons=None, reply_markup=None,
                    disable_notification=False, **kw):
        box["messages"].append({"chat_id": int(chat_id), "text": text})
        return True, None

    from services import bot_api
    monkeypatch.setattr(bot_api, "_call", _call)
    monkeypatch.setattr(bot_api, "send_message", _send)
    return box


def test_подборка_набирается_и_снимается_той_же_кнопкой(pool):
    ids = _run(_seed(pool))
    v = _run(af.add_product(pool, BUYER, BOT_ID, ids[0]))
    assert [int(i) for i in v["product_ids"]] == [ids[0]]
    v = _run(af.add_product(pool, BUYER, BOT_ID, ids[1]))
    assert [int(i) for i in v["product_ids"]] == ids
    v = _run(af.add_product(pool, BUYER, BOT_ID, ids[0]))
    assert [int(i) for i in v["product_ids"]] == [ids[1]], "повтор не снял вариант"


def test_в_чат_друзей_уходит_ровно_один_опрос(pool, api):
    ids = _run(_seed(pool))
    for pid in ids:
        _run(af.add_product(pool, BUYER, BOT_ID, pid))
    vote = _run(af.draft(pool, BUYER, BOT_ID))
    full = _run(af.by_id(pool, int(vote["id"])))
    assert _run(af.post_to_chat(pool, _Http(), "1:t", full, FRIENDS_CHAT)) is True
    polls = [c for c in api["calls"] if c["method"] == "sendPoll"]
    assert len(polls) == 1 and int(polls[0]["params"]["chat_id"]) == FRIENDS_CHAT
    assert api["messages"] == [], "в чужом чате бот не говорит ничего, кроме опроса"
    again = _run(af.by_id(pool, int(vote["id"])))
    assert again["status"] == af.OPEN and again["poll_id"] == "poll-xyz"
    assert _run(af.post_to_chat(pool, _Http(), "1:t", again, FRIENDS_CHAT)) is False, (
        "второй опрос по той же подборке")


def test_итог_уходит_покупателю_и_продавцу_один_раз(pool, api):
    ids = _run(_seed(pool))
    for pid in ids:
        _run(af.add_product(pool, BUYER, BOT_ID, pid))
    vote = _run(af.draft(pool, BUYER, BOT_ID))
    _run(af.post_to_chat(pool, _Http(), "1:t", _run(af.by_id(pool, int(vote["id"]))),
                         FRIENDS_CHAT))
    poll = {"id": "poll-xyz", "is_closed": False,
            "options": [{"voter_count": 3}, {"voter_count": 1}]}
    assert _run(af.on_poll(pool, _Http(), "1:t", poll)) is True
    assert api["messages"] == [], "итог ушёл до закрытия опроса"
    poll["is_closed"] = True
    _run(af.on_poll(pool, _Http(), "1:t", poll))
    to = [m["chat_id"] for m in api["messages"]]
    assert to == [BUYER, OWNER], f"итог ушёл не тем: {to}"
    assert "Коляска синяя" in api["messages"][1]["text"]
    row = _run(af.by_id(pool, int(vote["id"])))
    assert row["status"] == af.CLOSED and int(row["winner_product"]) == ids[0]
    _run(af.on_poll(pool, _Http(), "1:t", poll))
    assert len(api["messages"]) == 2, "итог ушёл второй раз"


def test_чужой_опрос_не_наш(pool, api):
    assert _run(af.on_poll(pool, _Http(), "1:t", {"id": "someone-else"})) is False
    assert api["messages"] == []
