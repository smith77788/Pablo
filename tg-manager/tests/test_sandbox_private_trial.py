"""Historical Sandbox and shared Sales completion privacy boundaries."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from services import ai_gateway as ai, bot_sales_persona as bsp, sandbox as sb

OWNER, OTHER, PERSONA = 41, 42, 7
PRIVATE = "SYNTHETIC_PRIVATE_CLIENT_QUESTION"
OLD = "SYNTHETIC_PRIVATE_OLD_ANSWER"
PERSON = {"id": PERSONA, "owner_id": OWNER, "name": "Fixture",
          "ai_provider": "remote-fixture", "model": "remote-model"}


def _forbidden(*_a, **_kw):
    pytest.fail("unapproved model, KB, or provider path reached")


def _stub_kb(monkeypatch):
    for name in ("list_products", "list_faq", "list_examples", "list_delivery", "list_promos"):
        monkeypatch.setattr(bsp, name, AsyncMock(return_value=[]))
    monkeypatch.setattr(bsp, "load_posts_knowledge", AsyncMock(return_value=""))


def test_unavailable_local_proof_blocks_before_prompt_kb_or_gateway(monkeypatch):
    monkeypatch.setattr(ai, "DIALOG_AI_EXTERNAL", True)
    monkeypatch.setattr(ai, "local_model_available", lambda: False)
    monkeypatch.setattr(ai, "chat", _forbidden)
    monkeypatch.setattr(bsp, "build_system_prompt", _forbidden)
    monkeypatch.setattr(bsp, "list_products", _forbidden)

    async def run():
        pair = {"dialog_id": 1, "owner_id": OWNER, "question": PRIVATE, "was": OLD}
        trial = await sb.run_trial(PERSON, [pair], owner_id=OWNER)
        assert trial == {"pairs": [], "error": sb.LOCAL_UNAVAILABLE}
        assert await bsp.sandbox_reply(None, PERSON, PRIVATE, force_local=True) == ""
        assert await bsp.generate_reply(PERSON, [], {}, PRIVATE, force_local=True) == ""
        text, info = await bsp._run_completion(PERSON, [], force_local=True)
        assert text is None and info["privacy_blocked"] is True and not info["providers"]

    asyncio.run(run())


def test_exact_owner_pairs_preserve_raw_local_comparison_and_use_only_local_gateway(monkeypatch):
    monkeypatch.setattr(ai, "DIALOG_AI_EXTERNAL", True)
    monkeypatch.setattr(ai, "local_model_available", lambda: True)
    gateway = AsyncMock(return_value=ai.AiReply(text="Local fixture response",
                                               providers=["local-fixture"]))
    monkeypatch.setattr(ai, "chat", gateway)
    history = [{"role": "user", "content": PRIVATE, "model_content": "safe fixture"},
               {"role": "assistant", "content": OLD, "model_content": "receipt"}]
    pool = SimpleNamespace(fetch=AsyncMock(return_value=[{"id": 1, "owner_id": OWNER,
                                                          "history": history}]))

    async def run():
        pairs = await sb.trial_pairs(pool, OWNER)
        assert pairs == [{"dialog_id": 1, "owner_id": OWNER, "question": PRIVATE, "was": OLD}]
        assert pool.fetch.await_args.args[1:] == (OWNER,)
        assert "WHERE owner_id=$1" in pool.fetch.await_args.args[0]
        assert (await sb.run_trial(PERSON, pairs, owner_id=OTHER))["error"] == sb.TRIAL_SCOPE_UNAVAILABLE
        assert (await sb.run_trial(PERSON, [{**pairs[0], "owner_id": OTHER}], owner_id=OWNER))["error"] == sb.TRIAL_SCOPE_UNAVAILABLE
        assert gateway.await_count == 0
        result = await sb.run_trial(PERSON, pairs, owner_id=OWNER)
        assert result == {"pairs": [{"question": PRIVATE, "was": OLD, "now": "Local fixture response"}],
                          "error": ""}
        call = gateway.await_args
        assert call.kwargs["local_only"] is True and call.kwargs["owner_id"] == OWNER
        assert call.kwargs["prefer_provider"] == call.kwargs["prefer_model"] == ""
        assert call.args[0][-1]["content"] == PRIVATE and OLD not in repr(call.args[0])

    asyncio.run(run())
    assert gateway.await_count == 1


def test_manual_generic_pair_has_no_public_provenance(monkeypatch):
    monkeypatch.setattr(ai, "DIALOG_AI_EXTERNAL", True)
    monkeypatch.setattr(ai, "local_model_available", lambda: True)
    gateway = AsyncMock(return_value=ai.AiReply(text="Local"))
    monkeypatch.setattr(ai, "chat", gateway)
    result = asyncio.run(sb.run_trial(PERSON, [{"question": "Generic fixture", "was": "old"}]))
    assert result["pairs"][0]["now"] == "Local"
    assert gateway.await_args.kwargs["local_only"] is True


def test_foreign_query_receipt_and_exact_persona_lookup(monkeypatch):
    pool = SimpleNamespace(fetch=AsyncMock(return_value=[{"id": 3, "owner_id": OTHER, "history": []}]))
    get = AsyncMock(return_value={**PERSON, "id": PERSONA+1})
    monkeypatch.setattr(bsp, "get_persona", get)
    with pytest.raises(ValueError, match="не подтверждены"):
        asyncio.run(sb.trial_pairs(pool, OWNER))
    assert asyncio.run(sb.trial_persona(pool, OWNER, PERSONA)) is None
    get.assert_awaited_once_with(pool, PERSONA)
    get.return_value = {**PERSON, "owner_id": OTHER}
    assert asyncio.run(sb.trial_persona(pool, OWNER, PERSONA)) is None
    get.return_value = PERSON
    assert asyncio.run(sb.trial_persona(pool, OWNER, PERSONA)) == PERSON


def test_real_gateway_local_only_does_not_discover_attempt_or_bill(monkeypatch):
    # Even a claimed available local model must not bypass the gateway's actual
    # local-only boundary: canonical gateway has no verified runtime yet.
    monkeypatch.setattr(ai, "DIALOG_AI_EXTERNAL", True)
    monkeypatch.setattr(ai, "local_model_available", lambda: True)
    for name in ("check_limit", "_try_claude", "_try_openai_compatible", "_record"):
        monkeypatch.setattr(ai, name, _forbidden)
    _stub_kb(monkeypatch)

    async def run():
        result = await sb.run_trial(PERSON, [{"question": PRIVATE, "was": OLD}])
        assert result == {"pairs": [], "error": sb.LOCAL_UNAVAILABLE}
        assert await bsp.sandbox_reply(None, PERSON, PRIVATE, force_local=True) == ""
        text, info = await bsp._run_completion(PERSON, [], force_local=True)
        assert text is None and info["privacy_blocked"] is True

    asyncio.run(run())


def test_verified_local_shared_chain_and_default_model_compatibility(monkeypatch):
    monkeypatch.setattr(ai, "DIALOG_AI_EXTERNAL", True)
    monkeypatch.setattr(ai, "local_model_available", lambda: True)
    gateway = AsyncMock(return_value=ai.AiReply(text="Fixture answer"))
    monkeypatch.setattr(ai, "chat", gateway)
    _stub_kb(monkeypatch)

    async def run():
        assert await bsp.sandbox_reply(None, PERSON, PRIVATE, force_local=True) == "Fixture answer"
        assert gateway.await_args.kwargs["local_only"] is True
        assert gateway.await_args.kwargs["owner_id"] == OWNER
        text, _ = await bsp._run_completion(PERSON, [{"role": "user", "content": "Fixture"}])
        assert text == "Fixture answer"
        assert gateway.await_args.kwargs["local_only"] is False
        assert gateway.await_args.kwargs["prefer_provider"] == "remote-fixture"
        # Existing explicitly entered generic sandbox text retains its old route.
        assert await bsp.sandbox_reply(None, PERSON, "Generic manual fixture") == "Fixture answer"
        assert gateway.await_args.kwargs["local_only"] is False
        assert gateway.await_args.kwargs["prefer_provider"] == "remote-fixture"

    asyncio.run(run())


@pytest.mark.parametrize("text,info", [
    (None, {"privacy_blocked": True}),
    ("not a valid receipt", {"privacy_blocked": True}),
    ("not a valid receipt", {"limited": True}),
    (42, {}),
])
def test_local_failure_never_becomes_fallback_success(monkeypatch, text, info):
    monkeypatch.setattr(ai, "local_model_available", lambda: True)
    monkeypatch.setattr(bsp, "_run_completion", AsyncMock(return_value=(text, info)))
    _stub_kb(monkeypatch)
    assert asyncio.run(bsp.sandbox_reply(None, {**PERSON, "fallback": "fake success"},
                                         PRIVATE, force_local=True)) == ""


def test_local_guard_failure_not_a_success_or_raw_log(monkeypatch, caplog):
    from services import sales_guard
    monkeypatch.setattr(ai, "local_model_available", lambda: True)
    completion = AsyncMock(return_value=("Fixture answer", {}))
    monkeypatch.setattr(bsp, "_run_completion", completion)
    monkeypatch.setattr(sales_guard, "check_prices", lambda *_a, **_kw: [123456789])
    _stub_kb(monkeypatch)
    assert asyncio.run(bsp.sandbox_reply(None, PERSON, PRIVATE, force_local=True)) == ""
    assert completion.await_count == 2
    assert all(call.kwargs["force_local"] is True for call in completion.await_args_list)
    assert "123456789" not in caplog.text and PRIVATE not in caplog.text


def test_trial_callback_keeps_exact_owner_draft_and_private_chat(monkeypatch):
    from bot.handlers import sandbox as handler
    draft = {"persona_id": PERSONA, "said": "fixture edit"}
    load = AsyncMock(return_value=draft)
    persona = AsyncMock(return_value=PERSON)
    pairs = [{"dialog_id": 1, "owner_id": OWNER, "question": PRIVATE, "was": OLD}]
    read = AsyncMock(return_value=pairs)
    trial = AsyncMock(return_value={"pairs": [], "error": sb.LOCAL_UNAVAILABLE})
    monkeypatch.setattr(sb, "load", load)
    monkeypatch.setattr(sb, "trial_persona", persona)
    monkeypatch.setattr(sb, "persona_of", _forbidden)
    monkeypatch.setattr(sb, "trial_pairs", read)
    monkeypatch.setattr(sb, "run_trial", trial)
    monkeypatch.setattr(handler, "_kb", lambda *_a, **_kw: None)
    monkeypatch.setattr(handler, "terminal_kb", lambda: None)
    pool = object()

    def call(chat_owner):
        return SimpleNamespace(data=f"sb:try:{PERSONA}", from_user=SimpleNamespace(id=OWNER),
                               answer=AsyncMock(), message=SimpleNamespace(
                                   answer=AsyncMock(), chat=SimpleNamespace(type="private", id=chat_owner)))

    foreign = call(OTHER)
    asyncio.run(handler.cb_sandbox(foreign, pool=pool))
    assert persona.await_count == read.await_count == trial.await_count == 0
    own = call(OWNER)
    asyncio.run(handler.cb_sandbox(own, pool=pool))
    persona.assert_awaited_once_with(pool, OWNER, PERSONA)
    read.assert_awaited_once_with(pool, OWNER)
    assert trial.await_args.kwargs["owner_id"] == OWNER
    assert trial.await_args.args[0]["id"] == PERSONA
    assert sb.LOCAL_UNAVAILABLE in own.message.answer.await_args.args[0]

    trial.reset_mock()
    load.side_effect = [draft, {"persona_id": PERSONA, "said": "different"}]
    stale = call(OWNER)
    asyncio.run(handler.cb_sandbox(stale, pool=pool))
    assert trial.await_count == 0 and "Правка изменилась" in stale.message.answer.await_args.args[0]

    # A local result must not be displayed as evidence for an edited draft.
    trial.reset_mock()
    trial.return_value = {"pairs": [{"question": PRIVATE, "was": OLD, "now": "local fixture"}], "error": ""}
    load.side_effect = [draft, draft, {"persona_id": PERSONA, "said": "changed during trial"}]
    late = call(OWNER)
    asyncio.run(handler.cb_sandbox(late, pool=pool))
    assert trial.await_count == 1
    shown = late.message.answer.await_args.args[0]
    assert "Правка изменилась" in shown and PRIVATE not in shown
