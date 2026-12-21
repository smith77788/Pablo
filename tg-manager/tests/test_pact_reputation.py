"""Слово как репутация (services/pact_reputation).

Сверяется: цифра появляется только с MIN_CLOSED закрытых договорённостей,
считаются лишь подтверждённые обеими сторонами, отмена — это нарушение,
строка доходит до второй стороны экранированной, а обещание из
договорённости связывается с ней.
"""
import asyncio
from datetime import timezone

from services import deal_pacts as dp
from services import pact_reputation as rep


def test_no_number_on_too_few_deals():
    s = rep.score(3, 1, 2)
    assert s["closed"] == 4 and not s["shown"] and s["line"] is None
    assert rep.client_line(s) is None and rep.client_line(None) is None


def test_line_once_enough_closed():
    s = rep.score(12, 1, 4)
    assert s["shown"] and s["line"] == "Слово держит: 12 из 13 договорённостей выполнены вовремя"
    assert "12 из 13" in rep.client_line(s)


def test_only_both_side_confirmed_and_cancel_is_broken():
    q = rep._SQL
    assert "dp.status = 'agreed'" in q
    assert "pr.id = dp.us_promise_id AND pr.owner_id = dp.owner_id" in q
    broken = q[q.index("AS kept"):q.index("AS broken")]
    assert "pr.status = 'cancelled'" in broken


def test_word_reaches_client_escaped():
    p = {"qty": 1, "unit_cents": 100, "currency": "USD", "quote": "беру"}
    t = dp.client_text(p, "У продавца <5> из 5")
    assert "&lt;5&gt;" in t and t.rstrip().endswith("Всё верно?")
    assert "продавца" not in dp.client_text(p)


def test_promise_is_linked_to_its_pact(monkeypatch):
    from services import crm_promises
    ids = iter([41, 42])

    async def add(pool, owner_id, contact_id, who, text, due_at, quote=None):
        return next(ids)

    async def tz(pool, owner_id):
        return timezone.utc

    class Pool:
        def __init__(self):
            self.calls = []

        async def execute(self, q, *a):
            self.calls.append((q, a))

    monkeypatch.setattr(crm_promises, "add", add)
    monkeypatch.setattr(crm_promises, "owner_tz", tz)
    pool = Pool()
    asyncio.run(dp._make_promises(pool, {"id": 7, "owner_id": 9, "contact_id": "c", "qty": 1,
                                         "unit_cents": 100, "total_cents": 100, "currency": "USD"}))
    (q, a), = pool.calls
    assert "us_promise_id" in q and a == (7, 41)


def test_reputation_failure_does_not_block_message():
    class Broken:
        async def fetchrow(self, *a):
            raise RuntimeError("db down")

    assert asyncio.run(rep.safe_for_owner(Broken(), 1)) is None
