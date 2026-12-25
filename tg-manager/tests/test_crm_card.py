"""Карточка клиента собирается одновременно и без потери блоков (services/crm_card)."""
import asyncio
import time

import pytest

from services import crm_card
from services.contacts_hub import crm_engine


class _Pool:
    async def fetchval(self, q, *a):
        return None


def _patch(monkeypatch, delay=0.05, broken=()):
    import services.crm_promises as crm_promises
    import services.deal_pacts as deal_pacts
    import services.pact_reputation as pact_reputation
    import services.crm_client_cost as crm_client_cost
    import services.crm_evidence as crm_evidence

    def slow(value, name):
        async def fn(*a, **k):
            await asyncio.sleep(delay)
            if name in broken:
                raise RuntimeError(name)
            return value
        return fn

    monkeypatch.setattr(crm_engine, "get_crm_data", slow({"stage": "lead"}, "crm"))
    monkeypatch.setattr(crm_engine, "get_crm_activity", slow([{"a": 1}], "activity"))
    monkeypatch.setattr(crm_engine, "get_stage_history", slow([{"h": 1}], "history"))
    monkeypatch.setattr(crm_promises, "list_for_contact", slow([{"p": 1}], "promises"))
    monkeypatch.setattr(crm_promises, "list_wishes", slow([], "wishes"))
    monkeypatch.setattr(deal_pacts, "for_contact", slow([{"x": 1}], "pacts"))
    monkeypatch.setattr(deal_pacts, "send_enabled", lambda: False)
    monkeypatch.setattr(pact_reputation, "for_owner", slow({"line": "слово"}, "word"))
    monkeypatch.setattr(crm_client_cost, "economics", slow({"losing": True}, "eco"))
    monkeypatch.setattr(crm_evidence, "for_contact", slow({"facts": [1]}, "evidence"))


def test_card_has_every_block_and_reads_in_parallel(monkeypatch):
    _patch(monkeypatch)
    t0 = time.monotonic()
    out = asyncio.run(crm_card.card(_Pool(), 1, "c1"))
    took = time.monotonic() - t0
    assert out["crm"] == {"stage": "lead"} and out["activity"] == [{"a": 1}]
    assert out["history"] == [{"h": 1}] and out["promises"] == [{"p": 1}]
    assert out["pacts"] == [{"x": 1}] and out["pact_word"] == "слово"
    assert out["economics"] == {"losing": True} and out["from_chat"] == {"facts": [1]}
    assert "currency_default" not in out and "shared_profile" in out
    # Сделка, затем всё остальное разом: два-три «шага», а не десяток.
    assert took < 0.05 * 5


def test_broken_block_does_not_hide_the_deal(monkeypatch):
    _patch(monkeypatch, delay=0, broken=("pacts", "evidence", "history"))
    out = asyncio.run(crm_card.card(_Pool(), 1, "c1"))
    assert out["crm"] == {"stage": "lead"}
    assert out["pacts"] == [] and out["history"] == [] and "from_chat" not in out


def test_handler_uses_the_card():
    from pathlib import Path
    s = (Path(__file__).resolve().parents[1] / "services/mini_app_uch.py").read_text(encoding="utf-8")
    body = s[s.index("async def uch_crm_get"):s.index("async def uch_crm_next_step")]
    assert "crm_card.card(pool, uid, cid)" in body


def test_private_optional_section_failure_never_logs_raw_exception(monkeypatch, caplog):
    from services import client_profile, crm_evidence, crm_promises, deal_pacts, crm_client_cost
    secret = "SYNTHETIC_PRIVATE_CRM_VALUE"

    async def fail(*args, **kwargs):
        raise ValueError(secret)

    _patch(monkeypatch, delay=0)
    monkeypatch.setattr(crm_engine, "get_stage_history", fail)
    monkeypatch.setattr(crm_promises, "list_for_contact", fail)
    monkeypatch.setattr(deal_pacts, "for_contact", fail)
    monkeypatch.setattr(crm_client_cost, "economics", fail)
    monkeypatch.setattr(crm_evidence, "for_contact", fail)
    monkeypatch.setattr(client_profile, "enabled", lambda: True)

    class Pool:
        async def fetchval(self, *args):
            raise ValueError(secret)

    out = asyncio.run(crm_card.card(Pool(), 1, "c1"))
    assert out["crm"] == {"stage": "lead"}
    assert out["promises"] == out["pacts"] == out["history"] == []
    assert secret not in caplog.text
    receipts = [r for r in caplog.records if r.name == crm_card.__name__]
    assert len(receipts) == 6
    assert all(not r.exc_info for r in receipts)


@pytest.mark.asyncio
async def test_signed_card_failure_response_and_logs_do_not_include_private_data(monkeypatch, caplog):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_api, mini_app_uch
    from services.mini_app_auth import make_token
    secret = "SYNTHETIC_PRIVATE_CARD_ERROR"
    calls = []
    async def fail(pool, uid, cid):
        calls.append((uid, cid))
        raise ConnectionError(secret)

    token = "1:synthetic-card"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: token)
    monkeypatch.setattr(crm_card, "card", fail)
    app = web.Application()
    mini_app_uch.setup_routes(app, None)
    cid = "11111111-2222-3333-4444-555555555555"
    path = f"/api/miniapp/uch/contacts/{cid}/crm"
    async with TestClient(TestServer(app)) as client:
        assert (await client.get(path)).status == 401
        response = await client.get(path, headers={"Authorization": "Bearer " + make_token(42, token)})
        assert response.status == 503
        assert secret not in await response.text()
    assert calls == [(42, cid)]
    assert "uch_crm_get: карточка недоступна" in caplog.text
    assert secret not in caplog.text


def test_partial_secondary_reads_preserve_real_rows_and_mark_unavailable(monkeypatch):
    _patch(monkeypatch, delay=0, broken=("wishes", "word", "history"))
    out = asyncio.run(crm_card.card(_Pool(), 1, "c1"))
    assert out["promises"] == [{"p": 1}]
    assert out["pacts"] == [{"x": 1}]
    assert set(out["unavailable_sections"]) == {"wishes", "pact_word", "history"}
    assert out["crm"] == {"stage": "lead"} and out["activity"] == [{"a": 1}]


def test_successful_empty_sections_have_confirmed_receipt(monkeypatch):
    _patch(monkeypatch, delay=0)
    out = asyncio.run(crm_card.card(_Pool(), 1, "c1"))
    assert out["unavailable_sections"] == []
    assert out["wishes"] == []


def test_reputation_read_failure_is_not_swallowed_by_safe_wrapper(monkeypatch, caplog):
    from services import pact_reputation
    real = pact_reputation.for_owner
    _patch(monkeypatch, delay=0)
    monkeypatch.setattr(pact_reputation, "for_owner", real)
    secret = "SYNTHETIC_PRIVATE_REPUTATION"
    class FailingPool(_Pool):
        async def fetchrow(self, sql, *args):
            assert args == (1,)
            raise RuntimeError(secret)
    out = asyncio.run(crm_card.card(FailingPool(), 1, "c1"))
    assert out["pacts"] == [{"x": 1}]
    assert out["unavailable_sections"] == ["pact_word"]
    assert secret not in caplog.text
