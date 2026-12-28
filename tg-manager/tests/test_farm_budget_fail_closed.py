# Synthetic native regression for Farm-only budget admission.
import pytest

from services import llm_share as share


class _FakePool:
    def __init__(self, data):
        self.data = data

    async def fetchrow(self, query, key):
        assert "FROM llm_usage" in query
        if self.data is None:
            raise RuntimeError("synthetic unavailable")
        return {"calls": self.data[key]} if key in self.data else None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("pool", "provider", "lane", "want_refusal", "env"),
    [
        (None, "groq", share.FARM, True, {}),
        (_FakePool(None), "groq", share.FARM, True, {}),
        (_FakePool({}), "unknown", share.FARM, True, {}),
        (_FakePool({}), "anthropic", share.FARM, True,
         {"LLM_BG_DAILY_ANTHROPIC": "2", "LLM_BG_FARM_DAILY_ANTHROPIC": "1"}),
        (_FakePool({"groq:bg": -1}), "groq", share.FARM, True, {}),
        (_FakePool({"groq:bg": None}), "groq", share.FARM, True, {}),
        (_FakePool({"groq:bg": True}), "groq", share.FARM, True, {}),
        (_FakePool({"groq:bg": "1"}), "groq", share.FARM, True, {}),
        (_FakePool({"groq:bg": 1.5}), "groq", share.FARM, True, {}),
        (_FakePool({"groq:bg:farm": None}), "groq", share.FARM, True, {}),
        (_FakePool({}), "groq", share.FARM, False, {}),
        (_FakePool({"groq:bg": 150}), "groq", share.FARM, True, {}),
        (_FakePool({"groq:bg:farm": 50}), "groq", share.FARM, True, {}),
        (_FakePool({}), "groq", share.FARM, True, {"LLM_BG_FARM_DAILY_GROQ": "0"}),
        (None, "groq", "", False, {}),
        (_FakePool(None), "groq", "", False, {}),
        (_FakePool({}), "anthropic", "", False, {"LLM_BG_DAILY_ANTHROPIC": "2"}),
        (_FakePool({"groq:bg": 150}), "groq", "", True, {}),
    ],
)
async def test_farm_refusal_is_fail_closed_without_changing_other_lanes(
    monkeypatch, pool, provider, lane, want_refusal, env
):
    monkeypatch.setattr(share, "_pool", lambda: pool)
    monkeypatch.setattr(share, "_env", lambda key, default="": env.get(key, default))
    assert (await share.refusal(provider, lane) is not None) == want_refusal


@pytest.mark.asyncio
async def test_farm_refusal_with_isolated_postgres(monkeypatch):
    import os
    import uuid
    import asyncpg

    dsn = os.getenv("INFRAGRAM_TEST_DSN", "")
    if not dsn:
        pytest.skip("requires isolated PostgreSQL")
    schema = "farm_budget_test_" + uuid.uuid4().hex
    conn = await asyncpg.connect(dsn)
    await conn.execute(f'CREATE SCHEMA "{schema}"')
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=2,
                                    server_settings={"search_path": schema})
    monkeypatch.setattr(share, "_pool", lambda: pool)
    monkeypatch.setattr(share, "_env", lambda key, default="": default)
    try:
        await pool.execute("CREATE TABLE llm_usage(day DATE NOT NULL, provider TEXT NOT NULL, "
                           "calls INTEGER NOT NULL DEFAULT 0, ok INTEGER NOT NULL DEFAULT 0, "
                           "limited INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(day,provider))")
        assert await share.refusal("groq", share.FARM) is None
        await pool.execute("INSERT INTO llm_usage(day,provider,calls) VALUES "
                           "(CURRENT_DATE,'groq:bg',80),(CURRENT_DATE,'groq:bg:farm',50)")
        assert await share.refusal("groq", share.FARM) == share.REFUSED_LANE[share.FARM]
        assert await share.refusal("groq") is None
        await pool.execute("UPDATE llm_usage SET calls=150 WHERE provider='groq:bg'")
        assert await share.refusal("groq", share.FARM) == share.REFUSED
        await pool.execute("UPDATE llm_usage SET calls=-1 WHERE provider='groq:bg'")
        assert await share.refusal("groq", share.FARM) == share.REFUSED_FARM_ACCOUNTING
        # Confirm refusal with an actual SQL read failure, without touching any shared table.
        await pool.execute("DROP TABLE llm_usage")
        assert await share.refusal("groq", share.FARM) == share.REFUSED_FARM_ACCOUNTING
        assert await share.refusal("groq") is None
    finally:
        await pool.close()
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
        await conn.close()


@pytest.mark.asyncio
async def test_farm_refusal_receipts_are_truthful_and_throttled(monkeypatch, caplog):
    from services import ai_gateway
    monkeypatch.setattr(share, "_env", lambda key, default="": default)
    monkeypatch.setattr(share, "_pool", lambda: None)
    assert await share.refusal("groq", share.FARM) == share.REFUSED_FARM_ACCOUNTING
    assert await share.refusal("openai", share.FARM) == share.REFUSED_FARM_UNMETERED
    assert await share.refusal("anthropic", share.FARM) == share.REFUSED_FARM_PAID
    def unavailable():
        raise RuntimeError("synthetic pool lookup failure")
    monkeypatch.setattr(share, "_pool", unavailable)
    assert await share.refusal("groq", share.FARM) == share.REFUSED_FARM_ACCOUNTING
    monkeypatch.setattr(share, "_pool", lambda: _FakePool({"groq:bg": 150}))
    assert await share.refusal("groq", share.FARM) == share.REFUSED
    monkeypatch.setattr(share, "_pool", lambda: _FakePool({"groq:bg:farm": 50}))
    assert await share.refusal("groq", share.FARM) == share.REFUSED_LANE[share.FARM]
    monkeypatch.setattr(share, "_pool", lambda: _FakePool(None))
    monkeypatch.setattr(ai_gateway, "_RATIONED_LOG", {})
    caplog.set_level("WARNING")
    for i in range(25):
        reason = await share.refusal("groq", share.FARM)
        assert reason == share.REFUSED_FARM_ACCOUNTING
        r = ai_gateway.AiReply(errors=["groq: " + reason])
        assert r.rationed
        ai_gateway._warn_no_answer("background", r, now=1000.0+i)
    assert len([r for r in caplog.records if "нет ответа" in r.getMessage()]) == 1
    assert not [r for r in caplog.records if r.name == "services.llm_share"]
