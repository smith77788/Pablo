"""Пульт продаж на НАСТОЯЩЕМ Postgres: передача человеку, возврат, CRM.

Нужен INFRAGRAM_TEST_DSN, как у остальных postgres-тестов.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_OWNER, _OTHER = 990_444_001, 990_444_002
_BOT, _OTHER_BOT = 990_444_101, 990_444_102


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    await pool.execute(
        "INSERT INTO managed_bots(token, bot_id, username, added_by) VALUES"
        "('t-sd-1', $1, 'shop_bot', $2), ('t-sd-2', $3, 'other_bot', $4)",
        _BOT, _OWNER, _OTHER_BOT, _OTHER)
    return pool


async def _clean(pool):
    for t in ("bot_sales_dialogs", "bot_sales_orders", "bot_sales_personas"):
        await pool.execute(f"DELETE FROM {t} WHERE owner_id = ANY($1::bigint[])",
                           [_OWNER, _OTHER])
    await pool.execute("DELETE FROM contact_crm WHERE owner_id = ANY($1::bigint[])",
                       [_OWNER, _OTHER])
    await pool.execute("DELETE FROM unified_contacts WHERE owner_id = ANY($1::bigint[])",
                       [_OWNER, _OTHER])
    await pool.execute("DELETE FROM managed_bots WHERE bot_id = ANY($1::bigint[])",
                       [_BOT, _OTHER_BOT])


def test_передача_сообщения_возврат_и_напоминание(monkeypatch):
    from services import bot_sales_persona as bsp
    from services import sales_desk as sd

    from tests.test_private_crm_egress import no_providers
    external_calls = no_providers(monkeypatch)
    actual_completion = bsp._run_completion
    completions = []
    async def _fake(persona, messages):
        completions.append("synthetic_local")
        return "Конечно, расскажу", {"providers": ["x"], "provider": "x", "model": "m",
                                     "errors": [], "latency_ms": 1}
    monkeypatch.setattr(bsp, "_run_completion", _fake)

    async def body():
        pool = await _pool()
        try:
            p = await bsp.create_persona(pool, _OWNER, "Ника")   # без оператора
            await bsp.assign_to_bot(pool, p["id"], _OWNER, _BOT)
            r = await bsp.handle_incoming(pool, _BOT, _OWNER, 501, "соедините с человеком, пожалуйста")
            assert r["handoff"], "человек есть всегда — владелец"
            d = await bsp.get_or_create_dialog(pool, _BOT, 501, _OWNER, p["id"])
            assert d["handed_off"] and d["handed_off_at"] is not None

            # Человек ЕЩЁ НЕ ВЗЯЛ диалог (assigned_user_id пуст): менеджер
            # отвечает сам, а сообщение уходит и человеку (правило 25.12.2026).
            # Молчать, пока никто не взял, значило бы оставить клиента без
            # ответа вовсе.
            r2 = await bsp.handle_incoming(pool, _BOT, _OWNER, 501, "я жду, ответьте")
            # Ожидание без назначенного человека: локальный ответ и
            # пересылка в пульт, а не ложное молчание после передачи.
            assert not r2["silent"] and r2["forward_to_staff"] and r2["reply"]
            d = await bsp.get_or_create_dialog(pool, _BOT, 501, _OWNER, p["id"])
            hist = d["history"] if isinstance(d["history"], list) else json.loads(d["history"])
            assert d["handed_off"] and d["assigned_user_id"] is None
            assert hist[-2:] == [{"role": "user", "content": "я жду, ответьте"},
                                 {"role": "assistant", "content": r2["reply"]}]
            assert completions == ["synthetic_local"]

            # Без локальной модели сообщение всё равно сохраняется и
            # передаётся человеку; ни одного обращения к провайдеру.
            monkeypatch.setattr(bsp, "_run_completion", actual_completion)
            unavailable = await bsp.handle_incoming(pool, _BOT, _OWNER, 501, "у меня ещё один вопрос")
            assert unavailable["silent"] and unavailable["forward_to_staff"]
            assert not unavailable["reply"] and not external_calls
            d = await bsp.get_or_create_dialog(pool, _BOT, 501, _OWNER, p["id"])
            hist = d["history"] if isinstance(d["history"], list) else json.loads(d["history"])
            assert hist[-1] == {"role": "user", "content": "у меня ещё один вопрос"}
            monkeypatch.setattr(bsp, "_run_completion", _fake)
            # А как только человек ВЗЯЛ диалог, бот молчит: говорить поверх
            # живого оператора нельзя, но сообщение ему всё равно уходит.
            await pool.execute("UPDATE bot_sales_dialogs SET assigned_user_id=$2 WHERE id=$1",
                               d["id"], _OWNER)
            taken = await bsp.handle_incoming(pool, _BOT, _OWNER, 501, "и ещё вопрос")
            assert taken["silent"] and taken["forward_to_staff"]
            d = await bsp.get_or_create_dialog(pool, _BOT, 501, _OWNER, p["id"])
            hist = d["history"] if isinstance(d["history"], list) else json.loads(d["history"])
            assert hist[-1] == {"role": "user", "content": "и ещё вопрос"}, \
                "сообщение при передаче не пропадает"
            assert completions == ["synthetic_local"] and not external_calls

            # 10 минут без ответа → напоминание, один раз
            await pool.execute("UPDATE bot_sales_dialogs SET handed_off_at=now() - "
                               "interval '11 minutes' WHERE id=$1", d["id"])
            due = await sd.due_reminders(pool)
            assert [x["id"] for x in due if x["owner_id"] == _OWNER] == [d["id"]]
            await sd.mark_reminded(pool, d["id"])
            assert not [x for x in await sd.due_reminders(pool) if x["owner_id"] == _OWNER]

            # Ответ человека: в историю, и диалог остаётся у человека
            await sd.on_staff_reply(pool, _BOT, 501, "Здравствуйте, я Анна", _OWNER)
            d = await bsp.get_or_create_dialog(pool, _BOT, 501, _OWNER, p["id"])
            hist = d["history"] if isinstance(d["history"], list) else json.loads(d["history"])
            assert hist[-1]["role"] == "assistant" and d["handed_off"]
            assert d["assigned_user_id"] == _OWNER
            r_assigned = await bsp.handle_incoming(pool, _BOT, _OWNER, 501, "вопрос оператору")
            assert r_assigned["silent"] and r_assigned["forward_to_staff"]
            assert completions == ["synthetic_local"] and not external_calls
            d = await bsp.get_or_create_dialog(pool, _BOT, 501, _OWNER, p["id"])
            hist = d["history"] if isinstance(d["history"], list) else json.loads(d["history"])
            assert hist[-1] == {"role": "user", "content": "вопрос оператору"}

            # Чужой владелец вернуть не может, свой — может
            assert not await sd.return_to_bot(pool, _OTHER, _BOT, 501)
            assert await sd.return_to_bot(pool, _OWNER, _BOT, 501)
            r3 = await bsp.handle_incoming(pool, _BOT, _OWNER, 501, "а что по цене?")
            assert not r3.get("silent") and r3["reply"], "после возврата бот отвечает сам"

            # Взять диалог и тишина 2 часа → боту
            assert not await sd.take_dialog(pool, _OTHER, _BOT, 501)
            assert await sd.take_dialog(pool, _OWNER, _BOT, 501)
            await pool.execute("UPDATE bot_sales_dialogs SET last_at=now() - "
                               "interval '3 hours' WHERE id=$1", d["id"])
            assert await sd.auto_return_stale(pool) >= 1
            d = await bsp.get_or_create_dialog(pool, _BOT, 501, _OWNER, p["id"])
            assert not d["handed_off"]
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_заказ_в_crm_и_оплата():
    from services import bot_sales_persona as bsp
    from services import sales_desk as sd

    async def body():
        pool = await _pool()
        try:
            o = await bsp.create_order(pool, _OWNER, _BOT, None, 777,
                                       customer_username="ivan", customer_name="Иван",
                                       items=[{"name": "Пицца", "qty": 2, "price_cents": 1250}],
                                       total_cents=2500, currency="usd")
            assert await sd.order_to_crm(pool, _OWNER, o["id"])
            row = await pool.fetchrow(
                "SELECT c.stage, c.deal_value, c.currency FROM contact_crm c "
                "JOIN unified_contacts u ON u.id = c.contact_id "
                "WHERE c.owner_id=$1 AND u.telegram_user_id=777", _OWNER)
            assert row["stage"] == "proposal" and float(row["deal_value"]) == 25.0
            assert row["currency"] == "USD"
            assert not await sd.order_to_crm(pool, _OTHER, o["id"]), "чужой заказ не трогаем"
            assert await sd.order_to_crm(pool, _OWNER, o["id"], paid=True)
            st = await pool.fetchval(
                "SELECT c.stage FROM contact_crm c JOIN unified_contacts u ON u.id=c.contact_id "
                "WHERE c.owner_id=$1 AND u.telegram_user_id=777", _OWNER)
            assert st == "won"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_ответ_через_релей_не_уходит_чужому_клиенту():
    from database import db

    async def body():
        pool = await _pool()
        try:
            s1 = await db.get_or_create_relay_session(pool, _BOT, 601, "a", "A")
            s2 = await db.get_or_create_relay_session(pool, _OTHER_BOT, 602, "b", "B")
            # У обоих владельцев в чате с главным ботом сообщение №5
            await db.save_relay_message(pool, s1, "in", "x", 5)
            await db.save_relay_message(pool, s2, "in", "y", 5)
            mine = await db.find_session_by_forwarded_msg(pool, 5, _OWNER)
            theirs = await db.find_session_by_forwarded_msg(pool, 5, _OTHER)
            assert mine["user_id"] == 601 and theirs["user_id"] == 602
            assert await db.find_session_by_forwarded_msg(pool, 5, 1) is None
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
