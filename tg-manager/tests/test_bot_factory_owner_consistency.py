"""Isolated owner-only fixtures for the real manual Bot Factory handler."""
import ast
import asyncio
import logging
import os
import re
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import pytest

OWNER = 1001
BOT = 8001
ECO = 2001


def isolated_handler(monkeypatch, *, body=None, initial_eco=True, link=True,
                     add=None, after_identity=None, settings_failed=False,
                     connection=None):
    """Execute the actual endpoint with mocked network and locally scoped DB state."""
    from bot.utils import subscription
    from database import db
    from services import bot_api
    from services.security import validate_string

    src = Path(__file__).resolve().parents[1] / "services" / "mini_app_api.py"
    target = next(n for n in ast.walk(ast.parse(src.read_text(encoding="utf-8")))
                  if isinstance(n, ast.AsyncFunctionDef) and n.name == "bot_factory_create")
    calls = []

    class JsonResponse:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def json(self):
            calls.append("identity")
            if after_identity:
                await after_identity()
            return {"ok": True, "result": {"id": BOT, "username": "fixture_bot"}}

    class Client:
        async def __aenter__(self):
            if settings_failed and "add" in calls:
                raise OSError("fixture-only settings session failure")
            return self

        async def __aexit__(self, *exc):
            return None

        def get(self, *args, **kwargs):
            return JsonResponse()

    async def read_owner(pool, eco_id, owner):
        calls.append(("owner-check", eco_id, owner))
        if connection:
            return await connection.fetchval(
                "SELECT EXISTS(SELECT 1 FROM ecosystems WHERE id=$1 AND owner_id=$2)",
                eco_id, owner)
        return initial_eco

    async def register(*args):
        calls.append("add")
        return await add() if add else True

    async def settings(*args, **kwargs):
        calls.append("settings")
        return {"ok": True}

    async def count(*args):
        return 0

    async def limit(*args):
        return 10

    async def noop(*args, **kwargs):
        return None

    class Pool:
        async def fetchval(self, sql, *args):
            action = "link" if "ecosystem_bots" in sql else "binding-state"
            calls.append((action, args))
            if connection:
                return await connection.fetchval(sql, *args)
            return link if action == "link" else True

        async def execute(self, sql, *args):
            calls.append(("unconditional-write", args))

    # Input is not a token: validation and all Bot API transport are test stubs.
    async def payload():
        if body is not None:
            return body
        return {"token": "fixture-identity-marker", "name": "Fixture", "ecosystem_id": str(ECO)}

    monkeypatch.setattr(aiohttp, "ClientSession", Client)
    monkeypatch.setattr(db, "add_bot", register)
    monkeypatch.setattr(db, "record_manual_action", noop)
    monkeypatch.setattr(subscription, "get_bot_limit", limit)
    monkeypatch.setattr(subscription, "get_effective_bot_count", count)
    monkeypatch.setattr(bot_api, "_call", settings)
    env = {
        "web": SimpleNamespace(Request=object, Response=object),
        "_get_uid": lambda req: OWNER,
        "_err": lambda text, status=400: (status, text),
        "_json_resp": lambda data: (200, data),
        "_ecosystem_is_mine": read_owner, "_safe_count": count,
        "_INTERNAL_ERROR": "Операция завершилась ошибкой",
        "pool": Pool(), "log": logging.getLogger(__name__), "re": re,
        "validate_string": validate_string, "validate_bot_token": lambda _value: True,
    }
    exec(compile(ast.Module(body=[target], type_ignores=[]), str(src), "exec"), env)
    return env["bot_factory_create"](SimpleNamespace(json=payload)), calls


def test_unavailable_ecosystem_is_rejected_before_identity_or_registry(monkeypatch):
    task, calls = isolated_handler(monkeypatch, initial_eco=False)
    assert asyncio.run(task)[0] == 404
    assert calls == [("owner-check", ECO, OWNER)]


@pytest.mark.parametrize("ecosystem_id", [True, 2001.5, 0, "1e3", "9223372036854775808"])
def test_ambiguous_or_invalid_destination_never_enters_registry(monkeypatch, ecosystem_id):
    task, calls = isolated_handler(monkeypatch, body={
        "token": "fixture-identity-marker", "name": "Fixture", "ecosystem_id": ecosystem_id})
    assert asyncio.run(task)[0] == 400
    assert calls == []


def test_nonobject_json_is_a_validation_error(monkeypatch):
    task, calls = isolated_handler(monkeypatch, body=[])
    assert asyncio.run(task)[0] == 400
    assert calls == []


def test_missing_destination_after_registration_reports_success_with_warning(monkeypatch):
    task, calls = isolated_handler(monkeypatch, link=False)
    status, body = asyncio.run(task)
    assert status == 200 and body["ok"] and body["bot_id"] == BOT
    assert "ecosystem" not in body["applied_settings"]
    assert any("не привязан" in text for text in body["settings_warnings"])
    assert ("link", (ECO, BOT, OWNER)) in calls
    assert all(not isinstance(call, tuple) or call[0] != "unconditional-write" for call in calls)


def test_profile_session_failure_does_not_erase_confirmed_registration(monkeypatch):
    task, calls = isolated_handler(monkeypatch, settings_failed=True)
    status, body = asyncio.run(task)
    assert status == 200 and body["ok"]
    assert body["applied_settings"] == ["ecosystem"]
    assert body["settings_warnings"]
    assert "add" in calls and ("link", (ECO, BOT, OWNER)) in calls


def test_committed_own_registry_row_is_reported_after_followup_failure(monkeypatch):
    async def late_error():
        raise RuntimeError("fixture-only post-insert failure")

    task, calls = isolated_handler(monkeypatch, add=late_error)
    status, body = asyncio.run(task)
    assert status == 200 and body["ok"] and body["bot_id"] == BOT
    assert body["applied_settings"] == [] and body["settings_warnings"]
    assert ("binding-state", (BOT, OWNER)) in calls
    assert "settings" not in calls and ("link", (ECO, BOT, OWNER)) not in calls


def test_link_ownership_checked_in_real_postgres_with_no_external_calls(monkeypatch):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL fixture required")
    import asyncpg

    async def scenario():
        conn = await asyncpg.connect(dsn)
        try:
            await conn.execute("""
                CREATE TEMP TABLE ecosystems(id bigint PRIMARY KEY,owner_id bigint);
                CREATE TEMP TABLE managed_bots(bot_id bigint PRIMARY KEY,added_by bigint,is_active bool);
                CREATE TEMP TABLE ecosystem_bots(
                    ecosystem_id bigint,bot_id bigint,PRIMARY KEY(ecosystem_id,bot_id));
            """)
            for change in ("none", "deleted", "transfer_destination", "transfer_bot"):
                await conn.execute("TRUNCATE ecosystems,managed_bots,ecosystem_bots")
                await conn.execute("INSERT INTO ecosystems VALUES ($1,$2)", ECO, OWNER)

                async def register():
                    await conn.execute("INSERT INTO managed_bots VALUES ($1,$2,true)", BOT, OWNER)
                    if change == "deleted":
                        await conn.execute("DELETE FROM ecosystems WHERE id=$1", ECO)
                    elif change == "transfer_destination":
                        await conn.execute("UPDATE ecosystems SET owner_id=$2 WHERE id=$1", ECO, OWNER + 1)
                    elif change == "transfer_bot":
                        await conn.execute("UPDATE managed_bots SET added_by=$2 WHERE bot_id=$1", BOT, OWNER + 1)
                    return True

                task, _ = isolated_handler(monkeypatch, add=register, connection=conn)
                status, body = await task
                assert status == 200 and body["ok"]
                actual = await conn.fetchval("SELECT count(*) FROM ecosystem_bots")
                assert actual == (1 if change == "none" else 0), change
                assert ("ecosystem" in body["applied_settings"]) is (change == "none"), change
        finally:
            await conn.close()

    asyncio.run(scenario())
