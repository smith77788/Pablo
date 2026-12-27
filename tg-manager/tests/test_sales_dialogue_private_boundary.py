"""Private customer examples, history and diagnostics must not reach providers.

A legacy flag cannot bypass these boundaries. Test both flag values with
synthetic data and only mocked, explicitly local model success.
"""
import asyncio

import pytest

from services import ai_gateway, bot_sales_persona as bsp, semantic_memory as sm

@pytest.fixture(autouse=True, params=[False, True])
def _private_contour(monkeypatch, request):
    monkeypatch.setattr(ai_gateway, "DIALOG_AI_EXTERNAL", request.param)


SECRET = "Синтетика: имя Тестовое, ул. Примерная 17, закрытый заказ 42"
PERSONA = {"name": "Fixture", "owner_id": 42, "fallback": "Уточню у менеджера"}


def test_sales_generation_and_diagnostics_refuse_before_prompt(monkeypatch):
    def forbidden(*args, **kw):
        raise AssertionError("private prompt/provider must not be visited")

    monkeypatch.setattr(bsp, "build_system_prompt", forbidden)
    monkeypatch.setattr(ai_gateway, "chat", forbidden)
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: False)
    dialog = {"history": [{"role": "user", "content": SECRET}],
              "_ai_actions": {"заказ": [{"товар": "old"}]}}
    assert asyncio.run(bsp.generate_reply(PERSONA, [], dialog, SECRET,
        examples=[{"user_msg": SECRET, "assistant_msg": SECRET}])) == PERSONA["fallback"]
    assert dialog["_ai_meta"]["ai_down"] == "privacy"
    assert dialog["_ai_meta"]["privacy_blocked"] is True
    assert dialog["_ai_actions"] == {}
    r = asyncio.run(bsp.diagnose_generation(PERSONA, [{"name": SECRET}]))
    assert r["ok"] is False and r["providers"] == [] and "Локальная модель" in r["error"]
    assert asyncio.run(bsp.extract_prefs_summary(PERSONA, {
        "history": [{"role": "user", "content": SECRET},
                    {"role": "assistant", "content": SECRET}]})) is None


def test_memory_keeps_local_rule_facts_without_model(monkeypatch):
    def forbidden(*args, **kw):
        raise AssertionError("private memory may not reach gateway")

    monkeypatch.setattr(ai_gateway, "chat", forbidden)
    monkeypatch.setattr(ai_gateway, "complete", forbidden)
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: False)
    wrote = {}

    class Pool:
        async def fetch(self, *_):
            return [{"role": "assistant", "text": "Меня зовут Бот"},
                    {"role": "user", "text": "Меня зовут Аня, я из Киева"}]

        async def execute(self, _q, _b, _u, key, value, conf):
            wrote[key] = (value, conf)
            return "INSERT 0 1"

    assert asyncio.run(sm.extract_facts(Pool(), 1, 2, SECRET, None)) == {}
    assert asyncio.run(sm.extract_facts_via_gateway(Pool(), 1, 2, 42)) == 2
    assert wrote == {"name": ("Аня", 0.8), "location": ("Киева", 0.8)}


def test_direct_completion_stays_local_even_if_called_outside_generate(monkeypatch):
    async def safe(_messages, **kwargs):
        assert kwargs["local_only"] is True
        return ai_gateway.AiReply(privacy_blocked=True, errors=["blocked"])

    monkeypatch.setattr(ai_gateway, "chat", safe)
    result, info = asyncio.run(bsp._run_completion(PERSONA, [{"role": "user", "content": SECRET}]))
    assert result is None and info["privacy_blocked"] is True

def test_qc_and_replay_do_not_construct_private_prompts(monkeypatch):
    from services import sales_qc, sales_replay
    def forbidden(*args, **kw):
        raise AssertionError("no model, prompt, replay or mutation without local capability")
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: False)
    monkeypatch.setattr(ai_gateway, "chat", forbidden)
    monkeypatch.setattr(sales_qc, "transcript", forbidden)
    monkeypatch.setattr(sales_replay, "replay", forbidden)
    monkeypatch.setattr(bsp, "get_persona", forbidden)
    class Pool:
        execute = forbidden
    hist = [{"role": "user", "content": SECRET}]
    assert asyncio.run(sales_qc.review(Pool(), 42, {"history": hist, "signals": ["test"]})) is None
    assert asyncio.run(sales_replay.check(Pool(), 42, 1, hist, 2, SECRET, SECRET)) is None

def test_future_local_quality_and_memory_still_require_local_only(monkeypatch):
    from services import sales_qc, sales_replay
    calls = []
    async def local(_messages, **kwargs):
        assert kwargs["local_only"] is True
        calls.append("chat")
        return ai_gateway.AiReply(privacy_blocked=True)
    async def local_complete(*args, **kwargs):
        assert kwargs["local_only"] is True
        calls.append("complete")
        return None
    async def persona(*args):
        return PERSONA
    async def replay(*args, **kwargs):
        assert await kwargs["customer"]([{"role": "user", "content": SECRET}]) == ""
        return None
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: True)
    monkeypatch.setattr(ai_gateway, "chat", local)
    monkeypatch.setattr(ai_gateway, "complete", local_complete)
    monkeypatch.setattr(bsp, "get_persona", persona)
    monkeypatch.setattr(sales_replay, "replay", replay)
    class Pool:
        async def execute(self, *_):
            raise AssertionError("unreviewed replay must not be persisted")
    hist = [{"role": "user", "content": SECRET}, {"role": "assistant", "content": SECRET}]
    assert asyncio.run(bsp.extract_prefs_summary(PERSONA, {"history": hist})) is None
    assert asyncio.run(sm.extract_facts(Pool(), 1, 2, SECRET, None)) == {}
    assert asyncio.run(sales_qc.review(Pool(), 42, {"history": hist, "signals": ["test"]})) is None
    assert asyncio.run(sales_replay.check(Pool(), 42, 1, hist, 2, SECRET, SECRET)) is None
    assert calls == ["chat", "complete", "chat", "chat"]


def test_quality_notification_only_to_owner_private_destination(monkeypatch):
    from services import notify_topics, sales_desk, sales_qc
    calls = []
    async def send(_pool, _http, _token, uid, pref, _text, **kwargs):
        calls.append((uid, pref, kwargs))
        return True
    monkeypatch.setattr(sales_desk, "_main_token", lambda: "synthetic")
    monkeypatch.setattr(notify_topics, "send_api", send)
    assert asyncio.run(sales_qc._notify(None, 42, [], 1, pool=object()))
    assert calls == [(42, "advice", {"reply_markup": None, "private_only": True})]


@pytest.mark.parametrize("available", [False, "yes", None, True])
def test_dialog_readiness_is_strict_and_legacy_flag_is_inert(monkeypatch, available):
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: available)
    assert ai_gateway.dialog_ai_allowed() is (available is True)


def test_dialog_readiness_error_is_fail_closed(monkeypatch, caplog):
    def fail():
        raise RuntimeError(SECRET)
    monkeypatch.setattr(ai_gateway, "local_model_available", fail)
    assert ai_gateway.dialog_ai_allowed() is False
    assert SECRET not in caplog.text


def test_inconsistent_blocked_reply_is_not_accepted_or_logged(monkeypatch, caplog):
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: True)
    async def blocked(_messages, **kwargs):
        assert kwargs["local_only"] is True
        return ai_gateway.AiReply(text=SECRET, privacy_blocked=True, errors=[SECRET])
    monkeypatch.setattr(ai_gateway, "chat", blocked)
    txt, info = asyncio.run(bsp._run_completion(PERSONA, [{"role":"user", "content": SECRET}]))
    assert txt is None and info["privacy_blocked"]
    result = asyncio.run(bsp.diagnose_generation(PERSONA, []))
    assert result["privacy_blocked"] is True and not result["reply"] and SECRET not in str(result)
    assert asyncio.run(bsp.extract_prefs_summary(PERSONA, {"history":[{"role":"user", "content":SECRET},{"role":"assistant", "content":SECRET}]})) is None
    assert SECRET not in caplog.text
