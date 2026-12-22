"""automation_rules на живой базе принимает каждый тип, который предлагает бот.

Список типов берётся из обработчиков бота (test_bot_automation_rule_types._offered).
«Вебхук» таблица отклоняет (schema_v504).
"""
from __future__ import annotations

import os
from urllib.parse import urlsplit

import pytest

from tests.test_bot_automation_rule_types import _offered


@pytest.fixture()
def dsn():
    value = os.getenv("INFRAGRAM_TEST_DSN", "")
    if not value:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    assert urlsplit(value).hostname in {"127.0.0.1", "::1", "localhost"}
    return value


@pytest.mark.asyncio
async def test_the_live_table_takes_every_offered_type(dsn):
    import asyncpg

    bot_id, owner = 880771090, 2050071090
    triggers, actions = _offered()
    conn = await asyncpg.connect(dsn)
    try:
        tx = conn.transaction()
        await tx.start()
        try:
            await conn.execute(
                "INSERT INTO managed_bots(token,bot_id,added_by,username) VALUES($1,$2,$3,'fixture')",
                f"{bot_id}:synthetic-rule-types", bot_id, owner)
            for trigger in sorted(triggers):
                for action in sorted(actions):
                    await conn.execute(
                        "INSERT INTO automation_rules(bot_id,name,trigger_type,trigger_value,"
                        "action_type,action_value) VALUES($1,'t',$2,'7',$3,'x')",
                        bot_id, trigger, action)
            with pytest.raises(asyncpg.CheckViolationError):
                async with conn.transaction():
                    await conn.execute(
                        "INSERT INTO automation_rules(bot_id,name,trigger_type,action_type,"
                        "action_value) VALUES($1,'t','user_joined','webhook','http://x')", bot_id)
        finally:
            await tx.rollback()
    finally:
        await conn.close()
