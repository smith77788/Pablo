"""QC/replay mixed private records: exact gateway local fence and truthful result."""
import asyncio
import json
import os
from unittest.mock import AsyncMock, Mock

import pytest

from services import ai_gateway, sales_qc as qc, sales_replay as sr
from services import bot_sales_persona as bsp

SECRET = "SYNTHETIC_PRIVATE_QC_FIELD"
OWNER = 42


def history(projected):
    turn = {"role": "user", "content": f"дорого {SECRET}"}
    if projected:
        turn["model_content"] = "Клиент недоволен"
    return [turn, {"role": "assistant", "content": "Уточню"}]


@pytest.mark.parametrize("projected", [False, True])
@pytest.mark.parametrize("ready", [False, "true", 1, True])
def test_actual_gateway_never_discovers_external_provider_for_qc(monkeypatch, projected, ready):
    monkeypatch.setattr(ai_gateway, "DIALOG_AI_EXTERNAL", True)
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: ready)
    # Exercise the actual gateway, not merely a local_only argument assertion.
    chat = AsyncMock(wraps=ai_gateway.chat)
    monkeypatch.setattr(ai_gateway, "chat", chat)
    for name in ("check_limit", "_record", "_try_claude", "_try_openai_compatible"):
        monkeypatch.setattr(ai_gateway, name, AsyncMock(side_effect=AssertionError("external route")))
    transcript = Mock(wraps=qc.transcript)
    monkeypatch.setattr(qc, "transcript", transcript)
    h = history(projected)
    original = [turn.copy() for turn in h]
    result = asyncio.run(qc.review(None, OWNER, {"history": h, "signals": ["недовольство"]}))
    assert result["kind"] == "unhappy" and result["source"] == "rules"
    assert h == original
    if ready is True:
        chat.assert_awaited_once()
        assert chat.await_args.kwargs["local_only"] is True
    else:
        chat.assert_not_awaited()
        transcript.assert_not_called()
    for name in ("check_limit", "_record", "_try_claude", "_try_openai_compatible"):
        getattr(ai_gateway, name).assert_not_awaited()
    assert "По правилам на сервере: 1" in qc.summary_text([result], 1, 0)


@pytest.mark.parametrize("reply_kind", ["valid", "blocked", "malformed", "exception"])
def test_qc_verified_local_receipt_is_honest(monkeypatch, reply_kind, caplog):
    monkeypatch.setattr(ai_gateway, "DIALOG_AI_EXTERNAL", True)
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: True)
    valid = '{"verdict":"wrong","reason":"fixture","question":"q","answer":"a"}'
    result = {"valid": ai_gateway.AiReply(text=valid),
              "blocked": ai_gateway.AiReply(text=valid, privacy_blocked=True),
              "malformed": ai_gateway.AiReply(text="not JSON")}
    chat = AsyncMock(side_effect=RuntimeError(SECRET)) if reply_kind == "exception" else AsyncMock(return_value=result[reply_kind])
    monkeypatch.setattr(ai_gateway, "chat", chat)
    v = asyncio.run(qc.review(None, OWNER, {"history": history(True), "signals": ["недовольство"]}))
    chat.assert_awaited_once()
    assert chat.await_args.kwargs["local_only"] is True
    assert SECRET not in caplog.text
    if reply_kind == "valid":
        assert v["kind"] == "wrong" and v["source"] == "local_model"
        assert "Локальной моделью: 1" in qc.summary_text([v], 1, 0)
    elif reply_kind == "malformed":
        assert v is None
    else:
        assert v["kind"] == "unhappy" and v["source"] == "rules"


def test_replay_unavailable_does_not_construct_prompt_or_update_candidate(monkeypatch):
    monkeypatch.setattr(ai_gateway, "DIALOG_AI_EXTERNAL", True)
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: False)
    for obj, name in ((bsp, "get_persona"), (bsp, "sandbox_reply"), (sr, "replay"), (ai_gateway, "chat")):
        monkeypatch.setattr(obj, name, AsyncMock(side_effect=AssertionError("unavailable private path")))
    pool = Mock(execute=AsyncMock(side_effect=AssertionError("candidate not replayed")))
    assert asyncio.run(sr.check(pool, OWNER, 1, history(True), 2, "q", "a")) is None
    for obj, name in ((bsp, "get_persona"), (bsp, "sandbox_reply"), (sr, "replay"), (ai_gateway, "chat")):
        getattr(obj, name).assert_not_awaited()
    pool.execute.assert_not_awaited()


@pytest.mark.parametrize("case", ["valid", "leave", "manager_unavailable", "customer_blocked", "continue_empty", "continue_limit"])
def test_verified_replay_both_roles_local_and_only_valid_result_persisted(monkeypatch, case):
    monkeypatch.setattr(ai_gateway, "DIALOG_AI_EXTERNAL", True)
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: True)
    monkeypatch.setattr(bsp, "get_persona", AsyncMock(return_value={"id": 1, "owner_id": OWNER}))
    async def manager(*args, **kwargs):
        assert kwargs["force_local"] is True
        return "" if case == "manager_unavailable" else "synthetic local answer"
    mock_manager = AsyncMock(side_effect=manager)
    monkeypatch.setattr(bsp, "sandbox_reply", mock_manager)
    outcome = "continue" if case.startswith("continue_") else ("leave" if case == "leave" else "buy")
    say = "" if case == "continue_empty" else "ок"
    response = ai_gateway.AiReply(text=json.dumps({"say": say, "outcome": outcome}),
                                  privacy_blocked=case == "customer_blocked")
    chat = AsyncMock(return_value=response)
    monkeypatch.setattr(ai_gateway, "chat", chat)
    pool = Mock(fetchval=AsyncMock(side_effect=[2, 2]), execute=AsyncMock())
    v = asyncio.run(sr.check(pool, OWNER, 1, history(True), 2, "дорого", "a"))
    assert mock_manager.await_count == (sr.ROUNDS if case == "continue_limit" else 1)
    if case == "manager_unavailable":
        chat.assert_not_awaited()
    else:
        assert chat.await_count == (sr.ROUNDS if case == "continue_limit" else 1)
        assert all(call.kwargs["local_only"] is True for call in chat.await_args_list)
    if case == "valid":
        assert v == "win"
        assert pool.fetchval.await_count == 2
        assert "replay='win'" in pool.fetchval.await_args.args[0]
    elif case == "leave":
        assert v == "fail"
        assert pool.fetchval.await_count == 2
        assert "status='rejected'" in pool.fetchval.await_args.args[0]
    else:
        assert v is None and pool.fetchval.await_count == 1
    pool.execute.assert_not_awaited()


@pytest.mark.parametrize("persona,preflight,receipt,writes", [
    ({"id": 1, "owner_id": 99}, 2, 2, 0),
    ({"id": 9, "owner_id": OWNER}, 2, 2, 0),
    ({"id": 1, "owner_id": OWNER}, None, 2, 0),
    ({"id": 1, "owner_id": OWNER}, True, 2, 0),
    ({"id": 1, "owner_id": OWNER}, 2, None, 1),
    ({"id": 1, "owner_id": OWNER}, 2, 99, 1),
    ({"id": 1, "owner_id": OWNER}, 2, RuntimeError(SECRET), 1),
])
def test_replay_wrong_owner_stale_or_unknown_receipt_stays_pending(monkeypatch, persona, preflight, receipt, writes, caplog):
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: True)
    monkeypatch.setattr(bsp, "get_persona", AsyncMock(return_value=persona))
    manager = AsyncMock(return_value="local fixture")
    customer = AsyncMock(return_value=ai_gateway.AiReply(text='{"say":"","outcome":"buy"}'))
    monkeypatch.setattr(bsp, "sandbox_reply", manager)
    monkeypatch.setattr(ai_gateway, "chat", customer)
    pool = Mock(fetchval=AsyncMock(side_effect=[preflight, receipt]), execute=AsyncMock())
    assert asyncio.run(sr.check(pool, OWNER, 1, history(True), 2, "дорого", "a")) is None
    assert manager.await_count == customer.await_count == writes
    if writes:
        query, *args = pool.fetchval.await_args.args
        assert "owner_id=$4" in query and "persona_id=$5" in query
        assert "status='proposed'" in query and "replay IS NULL" in query and "RETURNING c.id" in query
        assert args[-2:] == [OWNER, 1]
    pool.execute.assert_not_awaited()
    assert SECRET not in caplog.text


@pytest.mark.skipif(not os.getenv("INFRAGRAM_TEST_DSN"), reason="isolated PostgreSQL required")
def test_real_candidate_owner_scope_and_concurrent_decision(monkeypatch):
    import asyncpg

    owner, other = 990_666_991, 990_666_992
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: True)
    customer = AsyncMock(return_value=ai_gateway.AiReply(text='{"say":"","outcome":"buy"}'))
    monkeypatch.setattr(ai_gateway, "chat", customer)

    async def go():
        pool = await asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1, max_size=2)

        async def clean():
            await pool.execute("DELETE FROM bot_sales_kb_candidates WHERE owner_id IN ($1,$2)", owner, other)
            await pool.execute("DELETE FROM bot_sales_personas WHERE owner_id IN ($1,$2)", owner, other)

        async def candidate(uid, pid, key):
            return await pool.fetchval(
                "INSERT INTO bot_sales_kb_candidates(owner_id,persona_id,kind,question,answer,source,dedup_key) "
                "VALUES($1,$2,'faq','fixture question','fixture answer','quality',$3) RETURNING id",
                uid, pid, key)

        try:
            await clean()
            own = await bsp.create_persona(pool, owner, "Fixture")
            foreign = await bsp.create_persona(pool, other, "Fixture other")
            stale = await candidate(owner, own["id"], "r3-stale")
            current = await candidate(owner, own["id"], "r3-current")
            not_ours = await candidate(other, foreign["id"], "r3-other")

            async def manager(*args, **kw):
                assert kw["force_local"] is True
                # Synthetic concurrent owner decision between preflight and replay receipt.
                await pool.execute("UPDATE bot_sales_kb_candidates SET status='approved' WHERE id=$1", stale)
                return "local fixture"

            m = AsyncMock(side_effect=manager)
            monkeypatch.setattr(bsp, "sandbox_reply", m)
            assert await sr.check(pool, owner, foreign["id"], history(True), not_ours, "q", "a") is None
            assert await sr.check(pool, owner, own["id"], history(True), not_ours, "q", "a") is None
            m.assert_not_awaited()
            customer.assert_not_awaited()

            assert await sr.check(pool, owner, own["id"], history(True), stale, "q", "a") is None
            status = await pool.fetchrow("SELECT status,replay FROM bot_sales_kb_candidates WHERE id=$1", stale)
            assert dict(status) == {"status": "approved", "replay": None}

            assert await sr.check(pool, owner, own["id"], history(True), current, "q", "a") == "win"
            row = await pool.fetchrow("SELECT status,replay FROM bot_sales_kb_candidates WHERE id=$1", current)
            assert dict(row) == {"status": "proposed", "replay": "win"}
            m.reset_mock()
            customer.reset_mock()
            assert await sr.check(pool, owner, own["id"], history(True), current, "q", "a") is None
            m.assert_not_awaited()
            customer.assert_not_awaited()
        finally:
            await clean()
            await pool.close()

    asyncio.run(go())
