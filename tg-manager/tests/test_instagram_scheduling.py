"""Отложенная отправка хранит готовый текст, но не обещает будущее окно Meta."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from services import instagram, instagram_templates, op_worker, operation_bus
from services import instagram_campaign as campaigns


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def env(monkeypatch):
    async def thread(pool, owner_id, thread_id):
        return {"peer_username": f"customer{thread_id}", "peer_name": f"Имя {thread_id}", "can_reply": True}

    monkeypatch.setattr(instagram, "get_thread", thread)
    monkeypatch.setattr(op_worker, "_is_cancelled", AsyncMock(return_value=False))
    monkeypatch.setattr(op_worker, "_pause_watching_for_cancel", AsyncMock())
    monkeypatch.setenv("INSTAGRAM_CAMPAIGN_MAX_RECIPIENTS", "3")


@pytest.mark.parametrize("value", [True, 123, "tomorrow", "2026-01-01T12:00:00",
                                    datetime.now(), datetime.now(UTC) - timedelta(minutes=1),
                                    datetime.now(UTC) + timedelta(days=31)])
def test_invalid_schedule_rejected(value):
    with pytest.raises(instagram.InstagramError):
        campaigns._schedule(value)


def test_future_with_offset_passes_aware_datetime_to_bus(env, monkeypatch):
    submit = AsyncMock(return_value=8)
    monkeypatch.setattr(operation_bus, "submit", submit)
    schedule = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    assert run(campaigns.submit_campaign(None, 42, [1], "Текст", "request_123", scheduled_for=schedule)) == 8
    actual = submit.call_args.kwargs["scheduled_for"]
    assert isinstance(actual, datetime) and actual.tzinfo is not None
    assert actual == datetime.fromisoformat(schedule)


def test_schedule_preview_warns_window_can_close(env):
    schedule = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    result = run(campaigns.preview_campaign(None, 42, [1], "Текст", scheduled_for=schedule))
    assert result["scheduled_for"] == schedule
    assert "может закрыться" in result["scheduling_notice"]
    assert result["eligible"][0]["rendered_text"] == "Текст"


def test_template_snapshots_exact_recipient_texts(env, monkeypatch):
    template = {"id": 5, "text": "Здравствуйте, {name}! Ваш ник: {username}"}
    monkeypatch.setattr(instagram_templates, "get_template", AsyncMock(side_effect=lambda *args: dict(template)))
    submit = AsyncMock(return_value=8)
    monkeypatch.setattr(operation_bus, "submit", submit)
    run(campaigns.submit_campaign(None, 42, [2, 1], "", "request_123", template_id=5))
    params = submit.call_args.args[3]
    assert params["rendered_messages"] == {
        "1": "Здравствуйте, Имя 1! Ваш ник: customer1", "2": "Здравствуйте, Имя 2! Ваш ник: customer2"}
    assert params["template_id"] == 5
    template["text"] = "Другой текст"
    assert params["rendered_messages"]["1"].startswith("Здравствуйте")


class Pool:
    def __init__(self):
        self.logs = []

    async def fetch(self, *args):
        return []

    async def execute(self, sql, *args):
        if "INSERT INTO operation_log" in sql:
            self.logs.append(args)
        return "UPDATE 1"


def test_worker_uses_snapshot_even_when_template_is_deleted(env, monkeypatch):
    monkeypatch.setattr(instagram_templates, "get_template", AsyncMock(side_effect=AssertionError("Не читать шаблон в worker")))
    send = AsyncMock(return_value={"status": "sent"})
    monkeypatch.setattr(instagram, "send_reply", send)
    params = {"thread_ids": [1], "text": "Исходный {name}", "request_id": "request_123",
              "template_id": 5, "rendered_messages": {"1": "Исходный Иван"}}
    result = run(campaigns.execute_campaign(Pool(), None, 8, 42, params))
    assert result["ok"] == 1
    assert send.call_args.args[3] == "Исходный Иван"


def test_worker_rechecks_window_and_reports_skip(env, monkeypatch):
    send = AsyncMock(side_effect=instagram.InstagramError("Окно ответа закрыто", 409))
    monkeypatch.setattr(instagram, "send_reply", send)
    params = {"thread_ids": [1], "text": "Текст", "request_id": "request_123",
              "rendered_messages": {"1": "Здравствуйте, Иван"}}
    pool = Pool()
    result = run(campaigns.execute_campaign(pool, None, 8, 42, params))
    assert result["ok"] == 0 and result["skipped"] == 1
    # Последним идёт код итога (R3): статус и текст — перед ним.
    assert pool.logs[0][-3:] == ("skip", "Окно ответа закрыто", "skipped_dedup")


def test_missing_snapshot_is_never_replaced_by_unrendered_template(env, monkeypatch):
    send = AsyncMock()
    monkeypatch.setattr(instagram, "send_reply", send)
    params = {"thread_ids": [1], "text": "Исходный {name}", "request_id": "request_123",
              "rendered_messages": {}}
    result = run(campaigns.execute_campaign(Pool(), None, 8, 42, params))
    assert result["skipped"] == 1
    send.assert_not_called()


@pytest.mark.parametrize("snapshot", [["text"], {"1": ""}, {"9": "Другой контакт"}, {"1": "a" * 1001}])
def test_invalid_snapshot_fails_before_sending(env, monkeypatch, snapshot):
    send = AsyncMock()
    monkeypatch.setattr(instagram, "send_reply", send)
    with pytest.raises(instagram.InstagramError):
        run(campaigns.execute_campaign(Pool(), None, 8, 42, {
            "thread_ids": [1], "text": "Текст", "request_id": "request_123", "rendered_messages": snapshot}))
    send.assert_not_called()


def test_template_changed_after_preview_requires_new_confirmation(env, monkeypatch):
    template = {"id": 5, "text": "Здравствуйте, {name}"}
    get = AsyncMock(side_effect=lambda *args: dict(template))
    monkeypatch.setattr(instagram_templates, "get_template", get)
    submit = AsyncMock(return_value=8)
    monkeypatch.setattr(operation_bus, "submit", submit)
    preview = run(campaigns.preview_campaign(None, 42, [1], "", template_id=5))
    template["text"] = "Другой текст, {name}"
    with pytest.raises(instagram.InstagramError, match="изменился") as exc:
        run(campaigns.submit_campaign(None, 42, [1], "", "request_123", template_id=5,
                                       preview_hash=preview["preview_hash"]))
    assert exc.value.status == 409
    submit.assert_not_awaited()


def test_confirmation_hash_is_owner_scoped_and_text_sensitive(env, monkeypatch):
    submit = AsyncMock(return_value=8)
    monkeypatch.setattr(operation_bus, "submit", submit)
    preview = run(campaigns.preview_campaign(None, 42, [1], "Текст"))
    for owner, text in ((43, "Текст"), (42, "Другой текст")):
        with pytest.raises(instagram.InstagramError):
            run(campaigns.submit_campaign(None, owner, [1], text, "request_123", preview_hash=preview["preview_hash"]))
    assert run(campaigns.submit_campaign(None, 42, [1], "Текст", "request_123", preview_hash=preview["preview_hash"])) == 8


def test_template_is_read_once_and_exact_confirmed_text_is_queued(env, monkeypatch):
    get = AsyncMock(return_value={"id": 5, "text": "Привет, {name}"})
    monkeypatch.setattr(instagram_templates, "get_template", get)
    submit = AsyncMock(return_value=8)
    monkeypatch.setattr(operation_bus, "submit", submit)
    run(campaigns.submit_campaign(None, 42, [1], "", "request_123", template_id=5))
    get.assert_awaited_once()
    assert submit.call_args.args[3]["rendered_messages"] == {"1": "Привет, Имя 1"}


def test_skipped_at_confirmation_never_sends_when_it_later_becomes_eligible(env, monkeypatch):
    async def thread(pool, owner, thread_id):
        return {"peer_name": "Имя", "can_reply": thread_id == 1, "reply_reason": "Не писать"}

    monkeypatch.setattr(instagram, "get_thread", thread)
    submit = AsyncMock(return_value=8)
    monkeypatch.setattr(operation_bus, "submit", submit)
    run(campaigns.submit_campaign(None, 42, [1, 2], "Текст", "request_123"))
    params = submit.call_args.args[3]
    assert params["frozen_skips"] == {"2": "Не писать"}
    # Даже если сервис Direct теперь считает обоих доступными, второй
    # не входил в подтверждённый состав получателей и остаётся пропущенным.
    send = AsyncMock(return_value={"status": "sent"})
    monkeypatch.setattr(instagram, "send_reply", send)
    result = run(campaigns.execute_campaign(Pool(), None, 8, 42, params))
    assert result["ok"] == 1 and result["skipped"] == 1
    assert [call.args[2] for call in send.call_args_list] == [1]
