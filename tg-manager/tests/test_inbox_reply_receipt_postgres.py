"""Signed Inbox replies distinguish transport and journal outcomes; no real send."""
import logging

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import bot_api, mini_app_api, mini_app_crm
from services.mini_app_auth import make_token
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401

OWNER, PEER, BOT = 910001, 910002, 910003
SECRET = "100000:synthetic-miniapp"
TOKEN = "910003:synthetic-private-token"
TEXT = "<SYNTHETIC_PRIVATE_REPLY>"
ACK = {"ok": True, "result": {"message_id": 7, "chat": {"id": PEER}}}


@pytest.mark.asyncio
@pytest.mark.parametrize("case, status, code, journal, sends", [
    ("success", 200, None, 1, 1),
    ("journal_failed", 503, "delivery_record_unavailable", 0, 1),
    ("journal_zero", 503, "delivery_record_unavailable", 0, 1),
    ("unknown", 503, "delivery_unknown", 0, 1),
    ("malformed_ack", 503, "delivery_unknown", 0, 1),
    ("foreign_ack", 503, "delivery_unknown", 0, 1),
    ("transport_exception", 503, "delivery_unknown", 0, 1),
    ("rate_limited", 429, "telegram_rejected", 0, 1),
    ("blocked", 409, "telegram_rejected", 0, 1),
    ("foreign_owner", 404, None, 0, 0),
    ("wrong_bot", 404, None, 0, 0),
])
async def test_receipt(migrated_local_dsn, monkeypatch, caplog, case, status, code, journal, sends):
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: SECRET)
    calls = []

    async def transport(session, token, method, **params):
        calls.append((token, method, params))
        if case == "transport_exception":
            raise OSError(TOKEN + TEXT)
        return {
            "unknown": {"ok": False, "outcome_unknown": True},
            "malformed_ack": {"ok": True, "result": {}},
            "foreign_ack": {"ok": True, "result": {"message_id": 7, "chat": {"id": PEER + 1}}},
            "rate_limited": {"ok": False, "error_code": 429, "parameters": {"retry_after": 60}},
            "blocked": {"ok": False, "error_code": 403, "description": TEXT},
        }.get(case, ACK)

    monkeypatch.setattr(bot_api, "_call", transport)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        await pool.execute("INSERT INTO managed_bots(token,bot_id,added_by) VALUES($1,$2,$3)", TOKEN, BOT, OWNER)
        sid = await pool.fetchval("INSERT INTO relay_sessions(bot_id,user_id) VALUES($1,$2) RETURNING id", BOT, PEER)
        if case in {"journal_failed", "journal_zero"}:
            trigger_body = "RETURN NULL;" if case == "journal_zero" else "RAISE EXCEPTION 'SYNTHETIC_PRIVATE_REPLY';"
            await pool.execute(f"""
                CREATE FUNCTION synthetic_reply_failure() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN {trigger_body} END; $$;
                CREATE TRIGGER synthetic_reply_fail BEFORE INSERT ON relay_messages
                FOR EACH ROW EXECUTE FUNCTION synthetic_reply_failure();
            """)
        app = web.Application()
        mini_app_crm.setup_routes(app, pool)
        uid = OWNER + 1 if case == "foreign_owner" else OWNER
        headers = {"Authorization": "Bearer " + make_token(uid, SECRET, sid="synthetic-reply")}
        path = f"/api/miniapp/inbox/{PEER}/reply"
        async with TestClient(TestServer(app)) as client:
            assert (await client.post(path, json={"text": TEXT})).status == 401
            response = await client.post(path, headers=headers, json={
                "text": TEXT, "bot_id": BOT + 1 if case == "wrong_bot" else BOT,
            })
            body = await response.json()
        rows = await pool.fetch("SELECT text,direction FROM relay_messages WHERE session_id=$1", sid)
        assert len(rows) == journal
        if journal:
            assert rows[0]["text"] == TEXT and rows[0]["direction"] == "out"
    assert len(calls) == sends
    assert response.status == status
    assert body.get("code") == code
    assert (body.get("ok") is True) == (status == 200)
    if sends:
        assert calls == [(TOKEN, "sendMessage", {"chat_id": PEER, "text": "&lt;SYNTHETIC_PRIVATE_REPLY&gt;",
                                               "parse_mode": "HTML", "retry_ambiguous": False})]
    if code == "delivery_record_unavailable":
        assert body["delivery"] == "confirmed" and body["journal"] == "unconfirmed"
    elif code == "delivery_unknown":
        assert body["delivery"] == "unknown"
    if code == "telegram_rejected" and case == "rate_limited":
        assert body["retry_after"] == 60
    assert TOKEN not in str(body) + caplog.text
    assert "SYNTHETIC_PRIVATE_REPLY" not in str(body) + caplog.text
    assert not any(record.exc_info for record in caplog.records if record.name == mini_app_api.log.name and record.levelno >= logging.WARNING)
