"""Сторож от увода клиентов: показывает, но не блокирует (изобретение №32).

Границы, которые здесь стерегутся:

  * свои контакты бизнеса уводом не считаются;
  * короткое число и обычный текст в сигнал не превращаются;
  * сторож ничего не блокирует: ответ клиенту уходит, а запись только
    показывает;
  * сотрудник предупреждён о правиле, и ровно один раз;
  * сводка прямо называет это поводом спросить, а не доказательством.
"""
from __future__ import annotations

import asyncio
import os
import pathlib

import pytest

from services import leak_guard as lg

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 7_926_777
OLYA = 7_926_101
BOT_ID = 7_926_900
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def test_чужой_контакт_виден_а_свой_нет():
    found = lg.findings("Наберите меня напрямую: +380 67 123-45-67", set())
    assert [f["kind"] for f in found] == ["phone"]
    assert lg.findings("Звоните в магазин +380671234567",
                       {"380671234567"}) == [], "свой номер уводом не считается"
    assert lg.findings("Пишите @shop_bot", {"shop_bot"}) == []
    assert [f["value"] for f in lg.findings("Я тут: @olya_sells", set())] == [
        "@olya_sells"]
    assert lg.findings("t.me/olya_private", set())[0]["kind"] == "link"


def test_обычный_текст_не_становится_сигналом():
    assert lg.findings("Заказ 12345 будет завтра", set()) == [], (
        "номер заказа — не телефон"
    )
    assert lg.findings("Цена 2500 грн, доставка 150", set()) == []
    assert lg.pushy("наберите меня напрямую") is True
    assert lg.pushy("доставка завтра") is False


def test_сводка_называет_это_поводом_спросить():
    rows = [{"kind": "phone", "actor": OLYA, "client": "7926001",
             "found": [{"kind": "phone", "value": "380671234567"}],
             "pushy": True, "at": None}]
    text = lg.digest_text(rows, {OLYA: "Оля"})
    assert "Оля" in text and "380671234567" in text
    assert "звал писать напрямую" in text
    assert "повод спросить человека, а не доказательство" in text
    assert "ничего не блокировалось" in text
    assert "чужих контактов не было" in lg.digest_text([], {})


def test_сторож_встроен_в_путь_ответа_и_не_блокирует():
    desk = (ROOT / "services" / "sales_desk.py").read_text(encoding="utf-8")
    assert "leak_guard" in desk, "проверку ставит сам путь ответа"
    hook = desk[desk.index("leak_guard.scan") - 600:desk.index("leak_guard.scan")]
    assert "уже ушёл" in hook, "сторож работает после отправки, а не вместо неё"
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "leak_guard_handler.router" in main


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
    await p.execute("DELETE FROM activity_log WHERE owner_id=$1 AND event_type=$2",
                    OWNER, lg.EVENT)
    await p.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID)
    await p.execute("DELETE FROM platform_settings WHERE key=$1", lg.TOLD_KEY % OLYA)


async def _seed(p):
    await _clean(p)
    await p.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, is_active)"
        " VALUES($1,$2,$3,'shop_bot',TRUE) ON CONFLICT (bot_id) DO UPDATE"
        " SET username='shop_bot'", BOT_ID, OWNER, f"1:lg-test-{BOT_ID}")
    await p.execute(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name, currency, is_active,"
        " operator_username, payment_details) VALUES($1,$2,'Пекарня','UAH',TRUE,"
        "'shop_oper','Карта 1234, вопросы +380991112233')", OWNER, BOT_ID)


def test_свои_контакты_бизнеса_в_сводку_не_идут(pool):
    _run(_seed(pool))
    known = _run(lg.known_contacts(pool, OWNER))
    assert "shop_bot" in known and "shop_oper" in known
    assert "380991112233" in known, "номер из реквизитов — свой"
    out = _run(lg.scan(pool, owner_id=OWNER, actor_id=OLYA, client=7_926_001,
                       text="Вопросы по оплате: +380991112233, бот @shop_bot"))
    assert out == [], f"свои контакты уводом не считаются: {out}"
    assert _run(lg.digest(pool, OWNER)) == []


def test_чужой_контакт_ложится_в_сводку(pool):
    _run(_seed(pool))
    out = _run(lg.scan(pool, owner_id=OWNER, actor_id=OLYA, client=7_926_001,
                       text="Наберите меня напрямую: +380671234567"))
    assert len(out) == 1 and out[0]["kind"] == "phone"
    rows = _run(lg.digest(pool, OWNER))
    assert len(rows) == 1 and rows[0]["actor"] == OLYA and rows[0]["pushy"] is True
    assert rows[0]["found"][0]["value"].endswith("380671234567")
    assert "спросить человека" in lg.digest_text(rows, {OLYA: "Оля"})


def test_о_правиле_говорят_один_раз(pool):
    _run(_seed(pool))
    first = _run(lg.notice_once(pool, OLYA))
    assert first and "не блокирует" in first
    assert _run(lg.notice_once(pool, OLYA)) is None
