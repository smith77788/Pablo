"""Raw CRM next-step context is local-only under either global CRM AI flag."""
import asyncio
import hashlib
import time
from datetime import datetime, timezone

import pytest

from services import ai_gateway, crm_next_step as ns, crm_step_templates as templates

NOW = datetime(2026, 12, 30, tzinfo=timezone.utc)
MARKER = "SYNTHETIC_PRIVATE_CONTEXT_1530"
CID = "00000000-0000-0000-0000-000000001530"


def context(marker=MARKER):
    return {
        "name": marker + "_NAME", "company": marker + "_COMPANY",
        "notes": marker + "_NOTE", "transcript": "Клиент: Сколько стоит? " + marker,
        "crm": {"stage": "contact", "deal_value": 1234, "currency": "UAH"},
    }


@pytest.mark.parametrize("external", [False, True])
def test_unavailable_local_model_never_reaches_real_gateway_provider_boundary(monkeypatch, external):
    monkeypatch.setattr(ai_gateway, "DIALOG_AI_EXTERNAL", external)
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: False)
    monkeypatch.setattr(ns, "_cache", {})
    built, effects = [], []
    orig = ns.build_prompt

    def build(ctx, now):
        built.append(True)
        return orig(ctx, now)

    async def no_template(*a):
        return None

    async def provider(*args, **kwargs):
        effects.append(("provider", args, kwargs))
        return False

    async def limits(*a, **k):
        effects.append(("limit",))
        return True, {}

    async def record(*a, **k):
        effects.append(("record",))

    monkeypatch.setattr(templates, "find", no_template)
    monkeypatch.setattr(ns, "build_prompt", build)
    monkeypatch.setattr(ai_gateway, "check_limit", limits)
    monkeypatch.setattr(ai_gateway, "_try_claude", provider)
    monkeypatch.setattr(ai_gateway, "_try_openai_compatible", provider)
    monkeypatch.setattr(ai_gateway, "_record", record)
    ctx = context()
    out = asyncio.run(ns._suggest(None, 12, CID, ctx, NOW, True))
    if effects:  # baseline evidence, synthetic marker only
        assert any(MARKER in str(e) for e in effects if e[0] == "provider")
    assert not built and not effects
    assert out["by"] == "rules" and out["privacy_blocked"] is True
    assert out["action"] == ns.rule_step(ctx, NOW)["action"]
    assert out["brief"] == ns.rule_brief(ctx, NOW)
    assert "Локальная модель" in out["note"] and "внешняя передача запрещена" in out["note"]


@pytest.mark.parametrize("external", [False, True])
def test_verified_local_cache_is_route_owner_contact_context_and_readiness_bound(monkeypatch, external):
    monkeypatch.setattr(ai_gateway, "DIALOG_AI_EXTERNAL", external)
    ready = [True]
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: ready[0])
    monkeypatch.setattr(ns, "_cache", {})
    calls = []

    async def no_template(*a):
        return None

    async def chat(messages, **kwargs):
        assert kwargs["local_only"] is True
        calls.append(kwargs["owner_id"])
        return ai_gateway.AiReply(
            text='{"action":"Локальная подсказка","message":"","brief":[]}', provider="local",
        )

    monkeypatch.setattr(templates, "find", no_template)
    monkeypatch.setattr(ai_gateway, "chat", chat)
    ctx = context()
    system, user = ns.build_prompt(ctx, NOW)
    fp = hashlib.sha256((system + user).encode()).hexdigest()
    ns._cache[(12, CID)] = (fp, time.monotonic(), {"by": "model", "action": "OLD_REMOTE"})

    def ask(owner=12, cid=CID, value=ctx, fresh=False):
        return asyncio.run(ns._suggest(None, owner, cid, value, NOW, fresh))

    assert ask()["action"] == "Локальная подсказка"
    assert (12, CID) not in ns._cache and calls == [12]
    assert ask()["by"] == "model" and calls == [12]  # same local context, cache
    assert ask(owner=13)["by"] == "model" and calls == [12, 13]
    assert ask(cid="other-contact")["by"] == "model" and calls == [12, 13, 12]
    assert ask(value=context("CHANGED_CONTEXT"))["by"] == "model" and calls == [12, 13, 12, 12]
    assert ask(fresh=True)["by"] == "model" and calls == [12, 13, 12, 12, 12]
    ready[0] = False
    assert ask()["privacy_blocked"] is True and len(calls) == 5
    ready[0] = True
    assert ask()["by"] == "model" and len(calls) == 6  # no old cache after readiness loss


def test_owner_template_and_certain_rule_still_work_without_model_probe(monkeypatch):
    def forbidden(*a, **k):
        raise AssertionError("this deterministic path must not probe any model")

    async def find(pool, owner, key):
        assert owner == 12 and key.startswith("contact|")
        return {"action": "Проверенный шаблон", "message": "{name}, добрый день", "uses": 1}

    monkeypatch.setattr(ai_gateway, "local_model_available", forbidden)
    monkeypatch.setattr(ai_gateway, "chat", forbidden)
    monkeypatch.setattr(templates, "find", find)
    out = asyncio.run(ns._suggest(None, 12, CID, context(), NOW, False))
    assert out["by"] == "template" and MARKER + "_NAME" in out["message"]
    sure = asyncio.run(ns._suggest(None, 12, CID, {"crm": None}, NOW, False))
    assert sure["by"] == "rules" and sure["action"] == "Добавить в воронку"
