"""Заявка на вступление в закрытый чат — не ошибка массового вступления.

Прод 24.12.2026, операция bulk_join: пять аккаунтов вступали по ссылке на чат,
который принимает по заявке. Telegram ответил InviteRequestSentError — заявка
подана и ждёт администратора, — а исполнитель счёл это сбоем: «Вступлено: 0,
ошибок: 5», операция «провалена», в журнале пять «Ошибок». Владелец видел
сломанную операцию там, где всё сработало как надо.

Теперь у такой цели свой итог (outcome_codes.JOIN_REQUESTED), а в сводке —
«заявок подано». Повтор прогона поданную заявку не повторяет: каждая попытка —
ещё одна заявка, и для чата это выглядит спамом.
"""
from __future__ import annotations

import pytest

from services import outcome_codes as oc
from tests.test_bulk_join_idempotent_retry import _no_pacing, _Pool

_REQUEST = {"error": "Заявка на вступление подана — ждём одобрения администратора чата.",
            "request_sent": True}


def _fake(monkeypatch, answer):
    from services import account_manager, op_worker

    attempted: list[tuple[int, str]] = []

    async def _join(session_str, link, _acc=None):
        attempted.append((int(_acc["id"]), link))
        return dict(answer)

    async def _not_quarantined(pool, acc_id):
        return False

    monkeypatch.setattr(account_manager, "join_channel", _join)
    monkeypatch.setattr(op_worker._infra_mem, "is_account_quarantined", _not_quarantined)
    _no_pacing(monkeypatch)
    return attempted


class _Journal(_Pool):
    def __init__(self, requested=()):
        super().__init__()
        self.requested = list(requested)
        self.rows: list[tuple] = []

    async def fetch(self, query, *args):
        if "FROM operation_log" in query and "outcome=$2" in query:
            return [{"acc_id": a, "target": t} for a, t in self.requested]
        return await super().fetch(query, *args)

    async def execute(self, query, *args):
        if "INSERT INTO operation_log" in query:
            self.rows.append(args)
        return await super().execute(query, *args)


@pytest.mark.asyncio
async def test_a_sent_join_request_is_counted_as_a_request_not_an_error(monkeypatch):
    from services import op_worker

    _fake(monkeypatch, _REQUEST)
    pool = _Journal()
    accounts = [{"id": i, "phone": f"+7000000000{i}", "session_str": f"s{i}"} for i in (1, 2)]
    res = await op_worker._exec_bulk_join_inner(
        pool, object(), 77, 555, {"links": ["https://t.me/+abc"], "delay_mode": "fast"}, accounts)
    assert res["failed"] == 0 and res["ok"] == 0 and res["requested"] == 2, res
    assert "заявок подано" in res["summary"] and "ошибок: 0" in res["summary"]
    outcomes = [r[-1] for r in pool.rows]
    assert outcomes == [oc.JOIN_REQUESTED, oc.JOIN_REQUESTED], pool.rows
    assert oc.label(oc.JOIN_REQUESTED) and not oc.is_retryable(oc.JOIN_REQUESTED)


@pytest.mark.asyncio
async def test_retry_does_not_send_the_same_request_again(monkeypatch):
    from services import op_worker

    attempted = _fake(monkeypatch, {"ok": True})
    pool = _Journal(requested=[(1, "https://t.me/+abc")])
    res = await op_worker._exec_bulk_join_inner(
        pool, object(), 77, 555, {"links": ["https://t.me/+abc", "t.me/beta"], "delay_mode": "fast"},
        [{"id": 1, "phone": "+70000000001", "session_str": "s1"}])
    assert attempted == [(1, "t.me/beta")], "поданная заявка подана снова"
    assert res["requested"] == 1 and res["ok"] == 1 and res["failed"] == 0


def test_telethon_invite_request_maps_to_its_own_outcome():
    class InviteRequestSentError(Exception):
        pass
    assert oc.classify_exception(InviteRequestSentError()) == oc.JOIN_REQUESTED
