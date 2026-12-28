"""Карточка клиента собирается одновременно и без потери блоков (services/crm_card)."""
import asyncio
import time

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
    monkeypatch.setattr(pact_reputation, "safe_for_owner", slow({"line": "слово"}, "word"))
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
