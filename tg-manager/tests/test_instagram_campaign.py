"""Рассылка Instagram не считает выбор доставкой и не повторяет неопределённое."""
from __future__ import annotations

import asyncio

import pytest
from services import instagram, op_worker, operation_bus
from services import instagram_campaign as campaign


def run(coro):
    return asyncio.run(coro)


class Pool:
    def __init__(self):
        self.logs = []
        self.progress = []

    async def fetch(self, sql, op_id):
        assert "operation_log" in sql
        return list(self.logs)

    async def execute(self, sql, *args):
        if "INSERT INTO operation_log" in sql:
            # Последним идёт код итога (R3).
            _, _, target, status, message, _outcome = args
            if not any(row["target"] == target for row in self.logs):
                self.logs.append({"target": target, "status": status, "message": message})
        elif "SET done_items" in sql:
            self.progress.append(args)
        return "INSERT 0 1"


@pytest.fixture
def environment(monkeypatch):
    monkeypatch.setenv("INSTAGRAM_CAMPAIGN_MAX_RECIPIENTS", "100")
    calls = {"sent": [], "paused": [], "read": []}

    async def get_thread(pool, owner_id, thread_id):
        calls["read"].append((owner_id, thread_id))
        if thread_id == 9:
            raise instagram.InstagramError("Нет диалога", 404)
        return {"can_reply": thread_id != 2, "peer_username": f"user{thread_id}",
                "reply_reason": "Окно ответа закрыто"}

    async def send_reply(pool, owner_id, thread_id, text, request_id):
        calls["sent"].append((owner_id, thread_id, text, request_id))
        if thread_id == 2:
            raise instagram.InstagramError("Окно ответа закрыто", 409)
        return {"status": "sent"}

    async def cancelled(pool, op_id):
        return False

    async def pause(pool, op_id, seconds):
        calls["paused"].append(seconds)

    monkeypatch.setattr(instagram, "get_thread", get_thread)
    monkeypatch.setattr(instagram, "send_reply", send_reply)
    monkeypatch.setattr(op_worker, "_is_cancelled", cancelled)
    monkeypatch.setattr(op_worker, "_pause_watching_for_cancel", pause)
    return calls


def test_default_limit_requires_small_canary(monkeypatch):
    monkeypatch.delenv("INSTAGRAM_CAMPAIGN_MAX_RECIPIENTS", raising=False)
    assert campaign.campaign_recipient_limit() == 3
    with pytest.raises(instagram.InstagramError, match="от 1 до 3"):
        run(campaign.preview_campaign(None, 77, [1, 2, 3, 4], "Текст"))


@pytest.mark.parametrize("value", ["", "0", "-1", "101", "1000", "oops", " 100", "3.0"])
def test_invalid_limit_cannot_enable_bulk(monkeypatch, value):
    monkeypatch.setenv("INSTAGRAM_CAMPAIGN_MAX_RECIPIENTS", value)
    assert campaign.campaign_recipient_limit() == 3


def test_explicit_limit_is_enforced_at_execution(monkeypatch):
    monkeypatch.setenv("INSTAGRAM_CAMPAIGN_MAX_RECIPIENTS", "1")
    with pytest.raises(instagram.InstagramError, match="от 1 до 1"):
        run(campaign.execute_campaign(None, None, 42, 77, PARAMS))


def test_preview_scopes_every_contact_and_never_sends(environment):
    result = run(campaign.preview_campaign(Pool(), 77, [9, 2, 1, 1], "Здравствуйте"))
    assert result["total"] == 3
    assert result["max_recipients"] == 100
    assert [row["thread_id"] for row in result["eligible"]] == [1]
    assert [row["thread_id"] for row in result["skipped"]] == [2, 9]
    assert environment["read"] == [(77, 1), (77, 2), (77, 9)]
    assert environment["sent"] == []


@pytest.mark.parametrize("ids,text", [([], "Текст"), ([True], "Текст"),
                                      (["1"], "Текст"), ([0], "Текст"),
                                      ([1] * 101, "Текст"), ([1], " "),
                                      ([1], "я" * 1001), ([1], {"text": "Текст"})])
def test_bad_campaign_is_rejected_before_queries(ids, text):
    with pytest.raises(instagram.InstagramError):
        run(campaign.preview_campaign(None, 77, ids, text))


def test_submit_goes_through_operation_bus_with_exact_selection(environment, monkeypatch):
    submitted = []

    async def submit(*args, **kwargs):
        submitted.append((args, kwargs))
        return 42

    monkeypatch.setattr(operation_bus, "submit", submit)
    assert run(campaign.submit_campaign(Pool(), 77, [2, 1, 1], " Текст ", "request_123")) == 42
    args, kwargs = submitted[0]
    assert args[1:] == (77, "instagram_campaign", {
        "thread_ids": [1, 2], "text": "Текст", "request_id": "request_123",
        "frozen_skips": {"2": "Окно ответа закрыто"}})
    assert kwargs == {"total_items": 2, "max_retries": 0}


def test_submit_without_eligible_contacts_does_not_queue(environment, monkeypatch):
    async def submit(*args, **kwargs):
        pytest.fail("Операция без доступных получателей не должна вставать в очередь")

    monkeypatch.setattr(operation_bus, "submit", submit)
    with pytest.raises(instagram.InstagramError):
        run(campaign.submit_campaign(Pool(), 77, [2], "Текст", "request_123"))


PARAMS = {"thread_ids": [1, 2, 3], "text": "Здравствуйте", "request_id": "request_123"}


def test_delivery_counts_and_journal_survive_resume(environment):
    pool = Pool()
    first = run(campaign.execute_campaign(pool, None, 42, 77, PARAMS))
    assert first["ok"] == 2 and first["skipped"] == 1 and first["failed"] == 0
    assert len(pool.logs) == 3
    assert pool.progress[-1] == (42, 3, 77)
    calls = list(environment["sent"])
    assert len(environment["paused"]) == 2
    assert all(delay >= 1 for delay in environment["paused"])
    second = run(campaign.execute_campaign(pool, None, 42, 77, PARAMS))
    assert second == first
    assert environment["sent"] == calls
    assert len(pool.logs) == 3


def test_uncertain_delivery_stops_remaining_recipients(environment, monkeypatch):
    async def unknown(pool, owner_id, thread_id, text, request_id):
        environment["sent"].append(thread_id)
        raise instagram.InstagramError("Не подтверждено", 502, uncertain=True)

    monkeypatch.setattr(instagram, "send_reply", unknown)
    pool = Pool()
    result = run(campaign.execute_campaign(pool, None, 42, 77, PARAMS))
    assert result["ok"] == 0 and result["uncertain"] == 1
    assert result["failed"] == 1 and result["skipped"] == 2
    assert environment["sent"] == [1]
    assert len(pool.logs) == 3
    resumed = run(campaign.execute_campaign(pool, None, 42, 77, PARAMS))
    assert resumed["uncertain"] == 1
    assert environment["sent"] == [1]


@pytest.mark.parametrize("status", ["sending", "unknown"])
def test_existing_uncertain_claim_never_counts_as_sent(environment, monkeypatch, status):
    async def uncertain(*args):
        return {"status": status}

    monkeypatch.setattr(instagram, "send_reply", uncertain)
    result = run(campaign.execute_campaign(Pool(), None, 42, 77, PARAMS))
    assert result["ok"] == 0 and result["uncertain"] == 1 and result["skipped"] == 2


def test_restart_after_uncertain_journal_does_not_send_the_tail(environment):
    pool = Pool()
    pool.logs.append({"target": "instagram:1", "status": "error",
                      "message": campaign._UNCERTAIN + "проверьте Direct"})
    result = run(campaign.execute_campaign(pool, None, 42, 77, PARAMS))
    assert result["uncertain"] == 1 and result["skipped"] == 2
    assert environment["sent"] == []


def test_restart_after_auth_journal_does_not_send_the_tail(environment):
    pool = Pool()
    pool.logs.append({"target": "instagram:1", "status": "error",
                      "message": "Доступ Instagram истёк. Подключите аккаунт заново."})
    result = run(campaign.execute_campaign(pool, None, 42, 77, PARAMS))
    assert result["failed"] == 1 and result["skipped"] == 2
    assert environment["sent"] == []


@pytest.mark.parametrize("error_status", [401, 403, 429, 503])
def test_auth_or_rate_limit_halts_batch(environment, monkeypatch, error_status):
    async def refused(*args):
        environment["sent"].append(args[2])
        raise instagram.InstagramError("Instagram временно недоступен", error_status)

    monkeypatch.setattr(instagram, "send_reply", refused)
    result = run(campaign.execute_campaign(Pool(), None, 42, 77, PARAMS))
    assert result["ok"] == 0 and result["failed"] == 1 and result["skipped"] == 2
    assert environment["sent"] == [1]


def test_cancellation_during_pacing_prevents_next_send(environment, monkeypatch):
    checks = iter([False, False, True])

    async def cancelled(*args):
        return next(checks)

    monkeypatch.setattr(op_worker, "_is_cancelled", cancelled)
    pool = Pool()
    result = run(campaign.execute_campaign(pool, None, 42, 77, PARAMS))
    assert result["status"] == "cancelled" and result["ok"] == 1
    assert len(environment["sent"]) == 1
    assert pool.progress[-1] == (42, 1, 77)


def test_stable_delivery_key_survives_a_different_worker_operation():
    first = campaign._target_request(77, "request_123", 1)
    assert first == campaign._target_request(77, "request_123", 1)
    assert first != campaign._target_request(78, "request_123", 1)
    assert first != campaign._target_request(77, "request_123", 2)
    assert first != campaign._target_request(77, "request_456", 1)


def test_registry_has_no_automatic_retries_and_is_dispatched():
    assert operation_bus.OP_REGISTRY["instagram_campaign"]["max_retries"] == 0
    assert op_worker.handler_for("instagram_campaign") is not None
