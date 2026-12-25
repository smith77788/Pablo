"""Поручение покупателя: сеть сама находит и пишет — один раз и только просившему.

Изобретение №4. Человек оставляет поручение («iPhone до 25000 до пятницы») и
уходит; обход сети ищет за него. Здесь стерегутся обещания, нарушение которых
превращает находку в спам или в молчание:

  * пишем ТОЛЬКО тому, кто поручение оставил, и только один раз: закрыли
    поручение — и лишь потом отправили;
  * чужое поручение снять нельзя;
  * товары видны только у продавцов, включивших показ в поиске, и только в
    рамках потолка цены;
  * у поручения есть срок: просроченное гаснет само и больше не ищет;
  * число живых поручений на человека ограничено.

Часть тестов живёт на настоящем Postgres (INFRAGRAM_TEST_DSN), часть — чистые.
"""
from __future__ import annotations

import asyncio
import os
import pathlib
from datetime import datetime, timedelta, timezone

import pytest

from services import buyer_errand as be

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
BUYER = 7_314_001
OTHER = 7_314_002
OWNER = 7_314_777
BOT_ID = 7_314_900
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


# --- чистые проверки разбора и текста -------------------------------------

def test_срок_из_слов_человека():
    now = datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc)  # пятница
    nxt = be.parse_deadline("iPhone до пятницы", now=now)
    assert nxt is not None and nxt > now and (nxt - now).days <= 7
    assert be.parse_deadline("коляска на неделю", now=now) == now + timedelta(days=7)
    assert be.parse_deadline("велосипед до 20.01", now=now).month == 1
    assert be.parse_deadline("просто пуховик", now=now) is None


def test_понимаем_товар_и_потолок_цены():
    got = be.understand("ищу пуховик до 5 000 Киев")
    assert got and got["max_price"] == 5000 and "пуховик" in got["words"]
    assert be.understand("") is None
    assert be.understand("  ") is None


def test_текст_находки_не_обещает_заказ_и_экранируется():
    errand = {"query_text": "<b>пуховик</b>", "max_price": 5000, "deadline": None,
              "buyer_chat_id": BUYER}
    item = {"id": 5, "name": "<script>Пуховик", "price_cents": 450000, "currency": "UAH",
            "shop": "Тёплый дом", "bot_username": "warm_bot", "city": "Киев"}
    text = be.offer_text(errand, item)
    assert "<script>" not in text and "<b>пуховик</b>" not in text
    assert "решение за вами" in text.lower(), "находку нельзя выдавать за оформленный заказ"
    assert be.offer_buttons(item)[0][0]["url"] == "https://t.me/warm_bot?start=net5"
    assert be.offer_buttons({"id": 5, "bot_username": ""}) == [], (
        "без бота продавца кнопка вела бы в никуда")


def test_состояния_говорят_по_русски():
    for code in (be.ACTIVE, be.DONE, be.EXPIRED, be.CANCELLED):
        assert be.status_ru(code) and be.status_ru(code).isascii() is False


def test_поручение_заведено_в_проде():
    """Сервис, обработчик и фоновый обход действительно подключены."""
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "buyer_errand_handler.router" in main, "команда /errand не включена в бота"
    assert '_resilient("buyer_errand"' in main, "обход поручений не запускается"
    schema = sorted(ROOT.glob("schema_v*_buyer_errands.sql"))
    assert schema, "таблицы поручений нет в схеме"
    assert "CREATE TABLE IF NOT EXISTS buyer_errands" in schema[0].read_text(encoding="utf-8")
    ns = (ROOT / "services" / "net_search.py").read_text(encoding="utf-8")
    assert "start=errand" in ns, "пустой поиск не предлагает оставить поручение"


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
    _run(_seed_seller(p))
    yield p
    _run(_clean(p))
    _run(p.close())


async def _clean(p):
    await p.execute("DELETE FROM buyer_errands WHERE buyer_chat_id = ANY($1::bigint[])",
                    [BUYER, OTHER])
    await p.execute("DELETE FROM bot_sales_products WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM seller_public WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID)


async def _seed_seller(p):
    await p.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, is_active) "
        "VALUES($1,$2,'1:errand-test','errand_shop_bot',TRUE) "
        "ON CONFLICT (bot_id) DO NOTHING", BOT_ID, OWNER)
    pid = await p.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name, city, currency) "
        "VALUES($1,$2,'Тёплый дом','Киев','uah') RETURNING id", OWNER, BOT_ID)
    await p.execute(
        "INSERT INTO bot_sales_products(persona_id, owner_id, name, price_cents, currency) "
        "VALUES($1,$2,'Пуховик зимний',450000,'UAH')", pid, OWNER)
    await p.execute(
        "INSERT INTO seller_public(owner_id, published, in_search) VALUES($1,TRUE,FALSE) "
        "ON CONFLICT (owner_id) DO UPDATE SET in_search=FALSE", OWNER)


class _Http:
    """Вместо сети: помнит, кому и что ушло."""

    def __init__(self):
        self.sent: list[tuple[int, str]] = []


@pytest.fixture
def sent(monkeypatch):
    box: list[dict] = []

    async def _fake(session, token, chat_id, text, buttons=None, reply_markup=None,
                    disable_notification=False, **kw):
        box.append({"chat_id": int(chat_id), "text": text, "token": token,
                    "reply_markup": reply_markup})
        return True, None

    from services import bot_api
    monkeypatch.setattr(bot_api, "send_message", _fake)
    return box


def test_поручение_ждёт_продавца_вне_поиска(pool, sent):
    """Продавец не включил показ в поиске — находки нет и никто не потревожен."""
    _run(_clean(pool))
    _run(_seed_seller(pool))
    errand = _run(be.create(pool, BUYER, "ищу пуховик до 5000", bot_id=BOT_ID))
    assert errand and errand["status"] == be.ACTIVE
    out = _run(be.sweep(pool, _Http(), "1:main"))
    assert out["sent"] == 0 and sent == []
    row = _run(pool.fetchrow("SELECT status, checked_at FROM buyer_errands WHERE id=$1",
                             errand["id"]))
    assert row["status"] == be.ACTIVE and row["checked_at"] is not None


def test_находка_уходит_один_раз_и_только_просившему(pool, sent):
    _run(_clean(pool))
    _run(_seed_seller(pool))
    errand = _run(be.create(pool, BUYER, "ищу пуховик до 5000", bot_id=BOT_ID))
    _run(pool.execute("UPDATE seller_public SET in_search=TRUE WHERE owner_id=$1", OWNER))
    first = _run(be.sweep(pool, _Http(), "1:main"))
    assert first["sent"] == 1, "сеть нашла товар, но человеку не написала"
    assert [m["chat_id"] for m in sent] == [BUYER], "письмо ушло не тому, кто просил"
    assert "Пуховик зимний" in sent[0]["text"]
    assert sent[0]["token"] == "1:errand-test", (
        "писать должен тот бот, которому человек оставил поручение")
    row = _run(pool.fetchrow("SELECT status, found_product FROM buyer_errands WHERE id=$1",
                             errand["id"]))
    assert row["status"] == be.DONE and row["found_product"]
    second = _run(be.sweep(pool, _Http(), "1:main"))
    assert second["sent"] == 0 and len(sent) == 1, "второе письмо по одному поручению"


def test_потолок_цены_соблюдается(pool, sent):
    _run(_clean(pool))
    _run(_seed_seller(pool))
    _run(pool.execute("UPDATE seller_public SET in_search=TRUE WHERE owner_id=$1", OWNER))
    _run(be.create(pool, BUYER, "ищу пуховик до 1000", bot_id=BOT_ID))
    out = _run(be.sweep(pool, _Http(), "1:main"))
    assert out["sent"] == 0 and sent == [], "прислали дороже, чем человек согласился"


def test_просроченное_поручение_гаснет_и_молчит(pool, sent):
    _run(_clean(pool))
    _run(_seed_seller(pool))
    _run(pool.execute("UPDATE seller_public SET in_search=TRUE WHERE owner_id=$1", OWNER))
    errand = _run(be.create(pool, BUYER, "ищу пуховик до 5000", bot_id=BOT_ID))
    _run(pool.execute("UPDATE buyer_errands SET deadline=now() - interval '1 day' WHERE id=$1",
                      errand["id"]))
    out = _run(be.sweep(pool, _Http(), "1:main"))
    assert out["expired"] >= 1 and out["sent"] == 0 and sent == []
    status = _run(pool.fetchval("SELECT status FROM buyer_errands WHERE id=$1", errand["id"]))
    assert status == be.EXPIRED


def test_старое_поручение_без_срока_не_ищет_вечно(pool):
    _run(_clean(pool))
    errand = _run(be.create(pool, BUYER, "ищу пуховик", bot_id=BOT_ID))
    _run(pool.execute(
        "UPDATE buyer_errands SET created_at=now() - ($2 || ' days')::interval WHERE id=$1",
        errand["id"], str(be.DEFAULT_DAYS + 1)))
    assert _run(be.expire_due(pool)) >= 1
    assert _run(pool.fetchval("SELECT status FROM buyer_errands WHERE id=$1",
                              errand["id"])) == be.EXPIRED


def test_чужое_поручение_не_снять(pool):
    _run(_clean(pool))
    errand = _run(be.create(pool, BUYER, "ищу пуховик", bot_id=BOT_ID))
    assert _run(be.cancel(pool, int(errand["id"]), OTHER)) is False
    assert _run(pool.fetchval("SELECT status FROM buyer_errands WHERE id=$1",
                              errand["id"])) == be.ACTIVE
    assert _run(be.cancel(pool, int(errand["id"]), BUYER)) is True
    assert _run(pool.fetchval("SELECT status FROM buyer_errands WHERE id=$1",
                              errand["id"])) == be.CANCELLED


def test_снятое_поручение_больше_не_ищет(pool, sent):
    _run(_clean(pool))
    _run(_seed_seller(pool))
    _run(pool.execute("UPDATE seller_public SET in_search=TRUE WHERE owner_id=$1", OWNER))
    errand = _run(be.create(pool, BUYER, "ищу пуховик до 5000", bot_id=BOT_ID))
    assert _run(be.cancel(pool, int(errand["id"]), BUYER)) is True
    out = _run(be.sweep(pool, _Http(), "1:main"))
    assert out["sent"] == 0 and sent == []


def test_поручений_на_человека_не_больше_предела(pool):
    _run(_clean(pool))
    for i in range(be.MAX_PER_BUYER):
        assert _run(be.create(pool, BUYER, f"ищу пуховик номер {i}", bot_id=BOT_ID))
    assert _run(be.create(pool, BUYER, "ищу ещё один пуховик", bot_id=BOT_ID)) is None
    assert _run(be.create(pool, OTHER, "ищу пуховик", bot_id=BOT_ID)), (
        "предел одного человека не должен закрывать поручения другому"
    )
    mine = _run(be.mine(pool, BUYER))
    assert len(mine) == be.MAX_PER_BUYER


def test_закрытое_поручение_не_закрывается_дважды(pool):
    """Два обхода разом не должны прислать одно и то же дважды."""
    _run(_clean(pool))
    errand = _run(be.create(pool, BUYER, "ищу пуховик", bot_id=BOT_ID))
    assert _run(be.mark_found(pool, int(errand["id"]), 1)) is True
    assert _run(be.mark_found(pool, int(errand["id"]), 2)) is False
