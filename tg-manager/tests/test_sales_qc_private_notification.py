"""Private QC notifications must never route client details to a group."""
import pytest

from services import bot_api, notify_topics, sales_desk, sales_qc


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["accepted", "failed", "partial", "no-recipient"])
async def test_qc_notification_is_private(monkeypatch, mode):
    owner = 42
    calls = []

    async def settings(pool, uid):
        assert uid == owner
        return {"mode": "group", "group_chat_id": -10001, "per_project": False}

    async def thread(*args):
        return 3

    async def call(http, token, method, **params):
        calls.append((method, params["chat_id"]))
        assert method == "sendMessage"
        if mode == "accepted":
            return {"ok": True, "result": {"message_id": 1}}
        if mode == "partial":
            return {"ok": False, "result": {"message_id": 1}}
        return {"ok": False, "description": "synthetic failure"}

    monkeypatch.setattr(sales_desk, "_main_token", lambda: "" if mode == "no-recipient" else "fixture")
    monkeypatch.setattr(notify_topics, "load_settings", settings)
    monkeypatch.setattr(notify_topics, "ensure_thread", thread)
    monkeypatch.setattr(bot_api, "_call", call)
    result = await sales_qc._notify(None, owner, [
        {"kind": "lost", "client": "Fixture", "reason": "Private synthetic note"}
    ], 1, pool=object())
    assert result is (mode == "accepted")
    assert calls == ([] if mode == "no-recipient" else [("sendMessage", owner)])
