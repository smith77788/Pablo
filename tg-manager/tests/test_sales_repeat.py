"""Менеджер повторных продаж: шаблон владельца, «стоп» выключает сразу."""
import asyncio
import os

import pytest

from services import sales_repeat as sr

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")


def test_стоп():
    assert sr.is_stop("стоп") and sr.is_stop("Отпишите меня") and sr.is_stop("не пишите мне")
    assert not sr.is_stop("Стоп, а можно ещё колу добавить к заказу?")
    assert not sr.is_stop("остановка у дома")


def test_шаблон():
    assert sr.render("Здравствуйте, {имя}! Повторим?", "Ира") == \
        "Здравствуйте, Ира! Повторим?\n\n" + sr.STOP_HINT
    assert sr.render("Здравствуйте, {имя}! Повторим?", "") == \
        "Здравствуйте! Повторим?\n\n" + sr.STOP_HINT


def test_по_умолчанию_выключено_и_проводка():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    mig = open(os.path.join(root, "schema_v448_sales_repeat.sql"), encoding="utf-8").read()
    assert "repeat_enabled BOOLEAN NOT NULL DEFAULT FALSE" in mig
    desk = open(os.path.join(root, "services", "sales_desk.py"), encoding="utf-8").read()
    assert "sales_repeat.sweep(" in desk
    bsp = open(os.path.join(root, "services", "bot_sales_persona.py"), encoding="utf-8").read()
    assert "sales_repeat.is_stop(text)" in bsp


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
def test_напоминание_один_раз_и_стоп(monkeypatch):
    import asyncpg
    from services import auto_responder
    from services import bot_sales_persona as bsp
    sent = []

    async def _deliver(http, token, chat_id, text, reply_markup=None):
        sent.append((token, chat_id, text))
        return True
    monkeypatch.setattr(auto_responder, "_deliver_sales_reply", _deliver)
    OWN, BOT = 991_111_001, 991_111_101

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)

        async def _cl():
            for t in ("bot_sales_orders", "bot_sales_dialogs", "bot_sales_personas"):
                await pool.execute(f"DELETE FROM {t} WHERE owner_id=$1", OWN)
            await pool.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT)
        try:
            await _cl()
            await pool.execute("INSERT INTO managed_bots(token, bot_id, username, added_by) "
                               "VALUES('t-rp-1', $1, 'rep_bot', $2)", BOT, OWN)
            p = await bsp.create_persona(pool, OWN, "Ника", repeat_after_days=7,
                                         repeat_message="Здравствуйте, {имя}! Повторим?")
            await bsp.assign_to_bot(pool, p["id"], OWN, BOT)
            for chat in (71, 72):
                await pool.execute(
                    "INSERT INTO bot_sales_dialogs(bot_id, customer_chat_id, owner_id, persona_id, "
                    "history, msg_count, last_at) VALUES($1,$2,$3,$4,'[]'::jsonb,3, "
                    "now() - interval '10 days')", BOT, chat, OWN, p["id"])
                o = await bsp.create_order(pool, OWN, BOT, p["id"], chat, customer_name="Ира")
                await pool.execute("UPDATE bot_sales_orders SET status='done', "
                                   "updated_at=now() - interval '9 days' WHERE id=$1", o["id"])
            assert await sr.due(pool) == [] or all(
                r["bot_id"] != BOT for r in await sr.due(pool)), "выключено — молчим"
            await bsp.update_persona(pool, p["id"], OWN, repeat_enabled=True)
            r = await bsp.handle_incoming(pool, BOT, OWN, 72, "стоп")
            assert "больше не буду" in r["reply"]
            await pool.execute("UPDATE bot_sales_dialogs SET last_at=now() - interval '10 days' "
                               "WHERE bot_id=$1", BOT)
            assert await sr.sweep(pool, None) >= 1
            mine = [x for x in sent if x[0] == "t-rp-1"]
            assert [x[1] for x in mine] == [71], "«стоп» выключил напоминания для 72"
            assert mine[0][2].startswith("Здравствуйте, Ира! Повторим?")
            await sr.sweep(pool, None)
            assert len([x for x in sent if x[0] == "t-rp-1"]) == 1, "один раз на заказ"
        finally:
            await _cl()
            await pool.close()
    asyncio.new_event_loop().run_until_complete(go())

