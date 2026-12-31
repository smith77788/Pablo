"""Private seller preview failure uses safe typed owner reason, never raw logs."""
import json
import logging

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import ai_gateway, bot_sales_persona as bsp, owner_reason
from services.mini_app_auth import make_token
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401

MARK = "synthetic-private-preview-log-marker"
OWNER, OTHER = 7100321, 7100322
TOKEN = "1:synthetic-test-private-preview-log"
QUESTION = "Какие цвета у образца?"


@pytest.mark.asyncio
async def test_signed_preview_reason_without_raw_exception_log(migrated_local_dsn, monkeypatch, caplog):
    from services import mini_app_sales
    monkeypatch.setenv("BOT_TOKEN", TOKEN)
    monkeypatch.setenv("MANAGER_BOT_TOKEN", TOKEN)
    monkeypatch.setattr(ai_gateway, "DIALOG_AI_EXTERNAL", True)
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: False)

    def forbidden(*args, **kwargs):
        raise AssertionError("preview must not invoke a provider")

    monkeypatch.setattr(ai_gateway, "chat", forbidden)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        persona = await pool.fetchval(
            "INSERT INTO bot_sales_personas(owner_id,name) VALUES($1,'Fixture') RETURNING id",
            OWNER)
        await pool.execute(
            "INSERT INTO bot_sales_faq(persona_id,owner_id,question,answer)"
            " VALUES($1,$2,$3,$4)", persona, OWNER, QUESTION, MARK)
        app = web.Application()
        mini_app_sales.setup_routes(app, pool)
        path = f"/api/miniapp/sales/persona/{persona}/chat"
        async with TestClient(TestServer(app)) as client:
            async def post(uid):
                headers = {"Authorization": "Bearer " + make_token(uid, TOKEN)} if uid else {}
                payload = {"text": QUESTION, "history": [{"role": "user", "content": MARK}]}
                async with client.post(path, headers=headers, json=payload) as res:
                    return res.status, await res.json()

            assert (await post(None))[0] == 401
            assert (await post(OTHER))[0] == 404
            status, normal = await post(OWNER)
            assert status == 200 and normal["ok"] is True and MARK in normal["reply"]

            failures = (
                (asyncpg.QueryCanceledError(MARK), 503, "db_unavailable",
                 "База данных не ответила вовремя"),
                (PermissionError(MARK), 403, "forbidden", "Нет доступа к этой записи"),
                (ValueError(MARK), 500, "error", owner_reason.GENERIC),
            )
            calls = []
            for failure, status, code, label in failures:
                async def fail(_pool, pid, **kwargs):
                    assert pid == persona and kwargs == {"active_only": True}
                    calls.append(pid)
                    raise failure
                monkeypatch.setattr(bsp, "list_faq", fail)
                caplog.clear()
                with caplog.at_level(logging.WARNING):
                    actual, result = await post(OWNER)
                assert actual == status and result["code"] == code and result["error"].startswith(label)
                assert MARK not in json.dumps(result)
                entries = [r for r in caplog.records if "sp_chat" in r.getMessage()]
                assert len(entries) == 1
                assert entries[0].exc_info is None
                assert MARK not in caplog.text
                assert str(OWNER) not in entries[0].getMessage()
                assert "uid=" not in entries[0].getMessage() and "pid=" not in entries[0].getMessage()
                assert code in entries[0].getMessage()

            assert len(calls) == len(failures)
            # The classifier is a secondary diagnostic boundary; even its own
            # failure must not cause the framework to emit a private traceback.
            def broken_classify(_exc):
                raise ValueError(MARK)

            monkeypatch.setattr(owner_reason, "classify", broken_classify)
            caplog.clear()
            with caplog.at_level(logging.WARNING):
                status, result = await post(OWNER)
            assert status == 500 and result == {"error": owner_reason.GENERIC, "code": "error"}
            assert MARK not in caplog.text and MARK not in json.dumps(result)
            entries = [r for r in caplog.records if "sp_chat" in r.getMessage()]
            assert len(entries) == 1 and entries[0].exc_info is None
        assert await pool.fetchval("SELECT answer FROM bot_sales_faq WHERE persona_id=$1", persona) == MARK
        assert await pool.fetchval("SELECT count(*) FROM bot_sales_dialogs WHERE persona_id=$1", persona) == 0
