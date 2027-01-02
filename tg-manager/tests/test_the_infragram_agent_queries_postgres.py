"""Запросы агента Infragram на НАСТОЯЩЕМ Postgres: дожим, отчёт, сторож.

Заглушка пула не покажет ни опечатку в колонке, ни ошибку связывания времени.
Здесь: диалог магазина в главном боте, замолчавший сутки назад, получает первое
сообщение дожима ровно один раз; отчёт и сторож собираются без ошибок.

КАК ЗАПУСТИТЬ — см. докстринг tests/test_invite_e2e_postgres.py (нужен
INFRAGRAM_TEST_DSN).
"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN"
)

_OWNER = 999_792_001
_CLIENT = 999_792_002
_STRANGER = 999_792_003


class _Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text, kw))



def _silent_since(now: datetime, *, hours: int) -> datetime:
    """Время последнего сообщения клиента, молчащего `hours` часов по ОБОИМ часам.

    followup_sweep отбирает диалоги по часам базы (`now()`), а шаг дожима
    считает по переданному `now` (здесь — 10:00 UTC сегодняшнего дня, чтобы
    окно дожима было открыто). Отсчёт от `now() - interval` делал тест
    зависимым от времени прогона: после ~16:00 UTC «30 часов по базе»
    становились меньше суток по переданному `now`, и дожим честно не уходил.
    Берём более раннюю из двух точек — молчание не меньше `hours` по обоим.
    """
    return min(datetime.now(timezone.utc), now) - timedelta(hours=hours)

def test_followup_report_and_watchdog_on_real_schema(monkeypatch):
    import asyncpg

    from services import platform_agent as pa
    monkeypatch.setenv("PLATFORM_AGENT", "on")
    monkeypatch.setenv("ADMIN_IDS", f"{_OWNER}")
    monkeypatch.setenv("BOT_USERNAME", "MainBot")
    # Полдень по Киеву сегодня: окно дожима открыто.
    now = datetime.now(timezone.utc).replace(hour=10, minute=0, second=0, microsecond=0)

    async def _go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
        bot = _Bot()
        try:
            await pool.execute("DELETE FROM bot_sales_dialogs WHERE owner_id=$1", _OWNER)
            await pool.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", _OWNER)
            await pool.execute("DELETE FROM platform_settings WHERE key = ANY($1)",
                               [pa.PERSONA_SETTING, pa.SHOP_SETTING])
            boot = await pa.bootstrap(pool)
            assert boot["persona"] and boot["shop"]
            again = await pa.bootstrap(pool)          # повтор ничего не плодит
            assert again["persona"] == boot["persona"]
            n = await pool.fetchval("SELECT count(*) FROM bot_sales_products WHERE persona_id=$1",
                                    boot["persona"])
            assert n == 3
            shop = await pa.main_shop(pool)
            await pool.execute(
                "INSERT INTO bot_sales_dialogs(bot_id, customer_chat_id, owner_id, persona_id, "
                "msg_count, last_at) VALUES($1,$2,$3,$4,3, $5)",
                shop["bot_id"], _CLIENT, _OWNER, boot["persona"], _silent_since(now, hours=50))
            # Покупатель чужого магазина в главном боте — не наш новичок.
            from services.sales_points import SHOP_BASE
            await pool.execute(
                "INSERT INTO bot_sales_dialogs(bot_id, customer_chat_id, owner_id, msg_count) "
                "VALUES($1,$2,$3,1)", SHOP_BASE + 999_792, _STRANGER, _OWNER)
            theirs = await pa.customer_of_another_shop(pool, _STRANGER, shop["bot_id"])
            ours = await pa.customer_of_another_shop(pool, _CLIENT, shop["bot_id"])
            await pool.execute("DELETE FROM bot_sales_dialogs WHERE customer_chat_id=$1", _STRANGER)
            first = await pa.followup_sweep(pool, bot, now=now)
            second = await pa.followup_sweep(pool, bot, now=now)
            report = await pa.collect_report(pool, datetime.now(timezone.utc))
            # Канал платформы ищется у любого из ADMIN_IDS, без @ и без учёта регистра.
            await pool.execute("DELETE FROM managed_channels WHERE owner_id=$1", _OWNER)
            await pool.execute(
                "INSERT INTO managed_channels(owner_id, acc_id, channel_id, title, username) "
                "VALUES($1, 0, -100999792, 'Инфо', '@Infragram_Info')", _OWNER)
            found = await pa._admin_channel(pool, _OWNER + 1, "infragram_info")
            await pool.execute("DELETE FROM managed_channels WHERE owner_id=$1", _OWNER)
            alerts = await pa.watchdog(pool, bot)
        finally:
            await pool.execute("DELETE FROM bot_sales_dialogs WHERE owner_id=$1", _OWNER)
            await pool.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", _OWNER)
            await pool.execute("DELETE FROM platform_settings WHERE key = ANY($1)",
                               [pa.PERSONA_SETTING, pa.SHOP_SETTING])
            await pool.close()
        return first, second, report, alerts, bot, found, theirs, ours

    first, second, report, alerts, bot, found, theirs, ours = asyncio.run(_go())
    assert theirs and not ours                  # чужого покупателя не трогаем
    assert found and int(found["owner_id"]) == _OWNER
    assert first == 1 and second == 0           # один раз, не два
    chat_id, text, kw = bot.sent[0]
    assert chat_id == _CLIENT and "стоп" in text and kw.get("reply_markup") is not None
    assert "funnel" in report and "posts" in report
    assert isinstance(alerts, int)


def test_waiting_dialogs_do_not_starve_new_ones(monkeypatch):
    """Прод-разбор 02.01.2027: диалоги, которым дожим уже не нужен или ещё рано
    (второй шаг отправлен, первый — меньше 72 ч назад), отсекались в питоне
    после LIMIT и, старейшие первыми, занимали всю выборку."""
    import asyncpg

    from services import platform_agent as pa
    monkeypatch.setenv("PLATFORM_AGENT", "on")
    monkeypatch.setenv("ADMIN_IDS", str(_OWNER))
    monkeypatch.setenv("BOT_USERNAME", "MainBot")
    monkeypatch.setattr(pa, "FOLLOWUP_BATCH", 1)
    now = datetime.now(timezone.utc).replace(hour=10, minute=0, second=0, microsecond=0)
    waiting, fresh = _CLIENT + 10, _CLIENT + 11

    async def _go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
        bot = _Bot()
        try:
            await pool.execute("DELETE FROM bot_sales_dialogs WHERE owner_id=$1", _OWNER)
            await pool.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", _OWNER)
            await pool.execute("DELETE FROM platform_settings WHERE key = ANY($1)",
                               [pa.PERSONA_SETTING, pa.SHOP_SETTING])
            boot = await pa.bootstrap(pool)
            shop = await pa.main_shop(pool)
            old_id = await pool.fetchval(
                "INSERT INTO bot_sales_dialogs(bot_id, customer_chat_id, owner_id, persona_id, "
                "msg_count, last_at) VALUES($1,$2,$3,$4,3, now() - interval '5 days') RETURNING id",
                shop["bot_id"], waiting, _OWNER, boot["persona"])
            await pool.execute(
                "INSERT INTO platform_followups(dialog_id, step, variant, customer_chat_id, sent_at) "
                "VALUES($1, 1, 'a', $2, now() - interval '2 hours')", old_id, waiting)
            await pool.execute(
                "INSERT INTO bot_sales_dialogs(bot_id, customer_chat_id, owner_id, persona_id, "
                "msg_count, last_at) VALUES($1,$2,$3,$4,3, $5)",
                shop["bot_id"], fresh, _OWNER, boot["persona"], _silent_since(now, hours=30))
            sent = await pa.followup_sweep(pool, bot, now=now)
        finally:
            await pool.execute("DELETE FROM bot_sales_dialogs WHERE owner_id=$1", _OWNER)
            await pool.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", _OWNER)
            await pool.execute("DELETE FROM platform_settings WHERE key = ANY($1)",
                               [pa.PERSONA_SETTING, pa.SHOP_SETTING])
            await pool.close()
        return sent, bot

    sent, bot = asyncio.run(_go())
    assert sent == 1 and bot.sent[0][0] == fresh

