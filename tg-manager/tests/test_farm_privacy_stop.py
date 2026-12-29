"""Farm inputs lack public provenance; no external attempt or accounting admission."""
import asyncio
import os
import uuid

import pytest

from services import ai_gateway, ai_providers, llm_gate, llm_share

PRIVATE = "SYNTHETIC_PRIVATE_FARM_CANARY"


@pytest.mark.asyncio
async def test_farm_private_calls_stop_before_provider_or_accounting(monkeypatch, caplog):
    attempted = []

    async def record(*args, **kwargs):
        attempted.append("accounting")
        return True, {}

    async def external(*args, **kwargs):
        attempted.append("external")
        return True

    def discovery(*args, **kwargs):
        attempted.append("discovery")
        return []

    monkeypatch.setattr(ai_gateway, "check_limit", record)
    monkeypatch.setattr(ai_gateway, "_try_openai_compatible", external)
    monkeypatch.setattr(ai_gateway, "_try_claude", external)
    monkeypatch.setattr(ai_providers, "configured_providers", discovery)
    monkeypatch.setattr(ai_providers, "refresh_openrouter_models", external)
    monkeypatch.setattr(llm_share, "note", record)
    result = await ai_gateway.chat([{"role": "user", "content": PRIVATE}],
                                   task=ai_gateway.TASK_BACKGROUND, share=llm_share.FARM)
    assert not result.ok and result.privacy_blocked
    assert result.errors == ["Автоматические обращения Фермы к ИИ отключены"]
    assert not result.rationed and not result.providers
    assert await ai_gateway.complete(PRIVATE, system=PRIVATE, share=llm_share.FARM) is None
    assert await ai_gateway.complete(PRIVATE, system=PRIVATE, share=llm_share.FARM,
                                     va_public_catalog=True) is None
    local = await ai_gateway.chat([{"role": "user", "content": PRIVATE}],
                                  local_only=True, share=llm_share.FARM)
    assert local.privacy_blocked and "внешняя передача запрещена" in local.errors[0]
    assert not local.ok
    assert await ai_gateway.complete(PRIVATE, local_only=True, share=llm_share.FARM) is None
    assert attempted == [] and PRIVATE not in caplog.text


@pytest.mark.asyncio
async def test_concurrent_farm_refusal_leaves_real_pg_budget_unchanged(monkeypatch):
    import asyncpg

    dsn = os.getenv("INFRAGRAM_TEST_DSN", "")
    if not dsn:
        pytest.skip("isolated PostgreSQL DSN required")
    schema = "farm_stop_" + uuid.uuid4().hex
    conn = await asyncpg.connect(dsn)
    await conn.execute(f'CREATE SCHEMA "{schema}"')
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=4,
                                    server_settings={"search_path": schema})
    try:
        await pool.execute("CREATE TABLE llm_usage(day DATE NOT NULL, provider TEXT NOT NULL, "
                           "calls INTEGER NOT NULL DEFAULT 0, ok INTEGER NOT NULL DEFAULT 0, "
                           "limited INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(day,provider))")
        await pool.execute("INSERT INTO llm_usage(day,provider,calls) VALUES "
                           "(CURRENT_DATE,'groq:bg',1),(CURRENT_DATE,'groq:bg:farm',1)")
        monkeypatch.setitem(llm_gate._STATE, "pool", pool)
        attempts = []

        async def external(*args, **kwargs):
            attempts.append("external")
            await llm_share.note("groq", llm_share.FARM)
            return False

        monkeypatch.setattr(ai_gateway, "_try_openai_compatible", external)
        monkeypatch.setattr(ai_gateway, "_try_claude", external)
        replies = await asyncio.gather(*(ai_gateway.chat(
            [{"role": "user", "content": PRIVATE}], task=ai_gateway.TASK_BACKGROUND,
            share=llm_share.FARM) for _ in range(16)))
        assert all(r.privacy_blocked and not r.ok for r in replies)
        assert attempts == []
        assert [(r["provider"], r["calls"]) for r in await pool.fetch(
            "SELECT provider,calls FROM llm_usage ORDER BY provider")] == [
                ("groq:bg", 1), ("groq:bg:farm", 1)]
    finally:
        await pool.close()
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
        await conn.close()


@pytest.mark.asyncio
async def test_unclassified_farm_naming_does_not_enter_gateway(monkeypatch, caplog):
    from services import resource_farm

    calls = []

    async def external(*args, **kwargs):
        calls.append("external")
        return "Synthetic title | description"

    monkeypatch.setattr(ai_gateway, "complete", external)
    rows = await resource_farm.gen_titles(PRIVATE, 1, owner_id=42)
    assert calls == []
    assert len(rows) == 1 and rows[0][1] == ""
    assert PRIVATE not in caplog.text
