import pytest
from services.auto_responder import _process_bot

@pytest.mark.asyncio
async def test_clicked_offer_callback_handled():
    # Проверяем обработку нажатия инлайн-кнопки clicked_offer в auto_responder
    class DummyPool:
        async def fetch(self, *a, **kw): return []
        async def fetchrow(self, *a, **kw): return {"bot_role": "sales", "swarm_enabled": False, "cluster": None, "added_by": 1, "username": "bot", "first_name": "Bot", "relay_enabled": False}
        async def execute(self, *a, **kw): pass

    class DummySession:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass

    calls = []
    import services.bot_api as bapi
    async def mock_call(http, token, method, **kwargs):
        calls.append((method, kwargs))
        return {"ok": True, "result": []}

    bapi._call = mock_call
    bapi.send_message = lambda http, token, chat_id, text, **kw: (True, None)

    updates = [{
        "update_id": 101,
        "callback_query": {
            "id": "cb1",
            "from": {"id": 555},
            "message": {"chat": {"id": 555}},
            "data": "clicked_offer:Пуховик зимний"
        }
    }]

    pool = DummyPool()
    session = DummySession()
    await _process_bot(pool, session, bot_id=1, token="tok", updates=updates)
    assert any(m == "answerCallbackQuery" for m, kw in calls)
