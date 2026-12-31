"""Actual disposable PostgreSQL errors must not echo private rows into logs."""
import asyncio
import logging

import asyncpg
import pytest

from services import ai_gateway, owner_reason, semantic_memory as sm
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401

BOT, USER, OWNER = 7102331, 7102332, 7102333
PRIVATE = "synthetic-private-fact-marker"
TURN = "synthetic-private-turn-marker"
OTHER = "synthetic-private-foreign-record"


class HostileError(Exception):
    def __str__(self):
        raise AssertionError("do not stringify private exceptions")


class FaultPool:
    """Inject a controlled DB fault; delegate all other operations to actual PG."""
    def __init__(self, pool, *, fail, exc):
        self.pool, self.fail, self.exc = pool, fail, exc

    def __getattr__(self, key):
        return getattr(self.pool, key)

    async def fetchrow(self, query, *args):
        if self.fail == "turn" and "INSERT INTO bot_user_memory" in query:
            raise self.exc
        return await self.pool.fetchrow(query, *args)

    async def execute(self, query, *args):
        if self.fail == "fact" and "INSERT INTO bot_user_facts" in query:
            raise self.exc
        return await self.pool.execute(query, *args)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "fact_partial", "user_insert", "bot_insert", "fact_hostile", "turn_hostile",
    "classifier_failure", "fact_db_timeout", "turn_db_timeout",
    "fact_cancel", "turn_cancel", "control",
])
async def test_memory_db_errors_keep_state_and_safe_logs(migrated_local_dsn, monkeypatch, caplog, case):
    caplog.set_level(logging.DEBUG, logger=sm.log.name)
    monkeypatch.setattr(ai_gateway, "DIALOG_AI_EXTERNAL", False)
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: False)
    async def no_model(*args, **kw):
        raise AssertionError("no provider calls in DB-log fixture")
    monkeypatch.setattr(ai_gateway, "chat", no_model)

    if case == "classifier_failure":
        def broken(_exc):
            raise HostileError(PRIVATE)
        monkeypatch.setattr(owner_reason, "classify", broken)

    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        await sm.set_fact(pool, BOT, USER, "note", "synthetic-owner-note")
        await sm.set_fact(pool, BOT, USER, "name", "synthetic-owner-name")
        await sm.set_fact(pool, BOT + 1, USER, "note", OTHER)
        await sm.record_interaction(pool, BOT + 1, USER, "user", OTHER)
        foreign_facts = await pool.fetch("SELECT * FROM bot_user_facts WHERE bot_id=$1", BOT + 1)
        foreign_history = await pool.fetch("SELECT * FROM bot_user_memory WHERE bot_id=$1", BOT + 1)
        # Real server constraint failure, scoped only to disposable fixture DB.
        # asyncpg includes DETAIL with the failing row's value and identifiers.
        await pool.execute("ALTER TABLE bot_user_facts ADD CONSTRAINT test_private_fact "
                           "CHECK (fact_value <> 'synthetic-private-fact-marker')")
        await pool.execute("ALTER TABLE bot_user_memory ADD CONSTRAINT test_private_turn "
                           "CHECK (text <> 'synthetic-private-turn-marker')")
        state = {"name": ("synthetic-owner-name", sm.CONF_OWNER),
                 "note": ("synthetic-owner-note", sm.CONF_OWNER)}
        history = []
        reason = "error"
        expected_label = None
        if case == "fact_partial":
            # Actual shared writer, no model, first insert fails then valid fact
            # persists; owner confidence must not be overwritten.
            assert await sm._persist_extracted(pool, BOT, USER,
                {"interests": PRIVATE, "location": "Синтетика", "name": "new"}) == 1
            state["location"] = ("Синтетика", sm.CONF_EXTRACTED)
            expected_label = "semantic_memory: persist failed"
        elif case in ("user_insert", "bot_insert", "classifier_failure"):
            # Actual remember_turn path. On bot insert failure the user row has
            # already been written by the existing implementation (no retry).
            is_bot = case == "bot_insert"
            assert await sm.remember_turn(pool, BOT, USER,
                "synthetic-valid-user" if is_bot else TURN,
                TURN if is_bot else "synthetic-valid-reply", OWNER, wait=True) is False
            if is_bot:
                history = ["synthetic-valid-user"]
            expected_label = "semantic_memory.remember_turn failed"
        elif case == "control":
            assert await sm.remember_turn(pool, BOT, USER,
                "Я из Киева", "Хорошо", OWNER, wait=True) is True
            history = ["Я из Киева", "Хорошо"]
            state["location"] = ("Киева", sm.CONF_RULES)
        else:
            fail = "fact" if case.startswith("fact_") else "turn"
            cancel = case.endswith("_cancel")
            timeout = case.endswith("_timeout")
            exc = asyncio.CancelledError() if cancel else (
                asyncpg.ConnectionDoesNotExistError(PRIVATE) if timeout else HostileError(PRIVATE))
            wrapped = FaultPool(pool, fail=fail, exc=exc)
            if fail == "fact":
                coro = sm._persist_extracted(wrapped, BOT, USER, {"location": PRIVATE})
            else:
                coro = sm.remember_turn(wrapped, BOT, USER, TURN, "reply", OWNER, wait=True)
            if cancel:
                with pytest.raises(asyncio.CancelledError):
                    await coro
            else:
                assert await coro == (0 if fail == "fact" else False)
                expected_label = ("semantic_memory: persist failed" if fail == "fact"
                                  else "semantic_memory.remember_turn failed")
                if timeout:
                    reason = "db_unavailable"

        rows = await pool.fetch("SELECT fact_key,fact_value,confidence FROM bot_user_facts WHERE bot_id=$1", BOT)
        assert {r["fact_key"]: (r["fact_value"], r["confidence"]) for r in rows} == state
        assert [r["text"] for r in await pool.fetch(
            "SELECT text FROM bot_user_memory WHERE bot_id=$1 ORDER BY id", BOT)] == history
        assert await pool.fetch("SELECT * FROM bot_user_facts WHERE bot_id=$1", BOT + 1) == foreign_facts
        assert await pool.fetch("SELECT * FROM bot_user_memory WHERE bot_id=$1", BOT + 1) == foreign_history

    records = [r for r in caplog.records if r.name == sm.log.name]
    # Inspect log record arguments separately; a formatter is not a boundary.
    assert all(r.exc_info is None and r.stack_info is None for r in records)
    assert all(not isinstance(arg, BaseException) for r in records for arg in r.args)
    rendered = caplog.text
    assert all(mark not in rendered for mark in (PRIVATE, TURN, OTHER, str(BOT), str(USER), str(OWNER)))
    warnings = [r.getMessage() for r in records if r.levelno >= logging.WARNING]
    if expected_label:
        assert warnings == [f"{expected_label} reason={reason}"]
    else:
        assert warnings == []
