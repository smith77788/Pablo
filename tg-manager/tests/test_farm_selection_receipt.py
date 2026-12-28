"""Bounded reporting only: all pools and Telegram interactions are synthetic."""
import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest

from services import op_screen, resource_farm_ops as ops


_NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
_POST_SNAPSHOT = dict(kind="channel", status="ready", tg_id=100,
                      next_post_at=_NOW, updated_at=_NOW, last_error=None)


@pytest.mark.parametrize(("due", "expected"), [
    ([], "В выборку на этот запуск не попали ресурсы для публикаций или проверок ботов."),
    ([{"id": 9, "creator_acc_id": 7, "backup_acc_id": None, **_POST_SNAPSHOT}],
     "В выборке к публикации или проверке бота: 1."),
])
def test_worker_records_existing_selection_without_another_read_or_rpc(monkeypatch, due, expected):
    class Pool:
        def __init__(self):
            self.steps = []

        async def fetch(self, sql, *args):
            if "FROM tg_accounts" in sql:
                # Только объяснение причины: аккаунта-создателя во флоте нет.
                assert args == (5, [7])
                self.steps.append("why")
                return []
            assert "farm_resources" in sql and args[0] == 5
            if "kind IN ('channel','group')" in sql:
                self.steps.append("channels")
                return due
            assert "b.kind='bot'" in sql
            self.steps.append("bots")
            return []

        async def execute(self, sql, *args):
            assert "next_post_at" in sql and "last_error" in sql and args[:2] == (9, 6 * 3600.0)
            assert "next_post_at <= now()" in sql and "удалён из флота" in args[2]
            self.steps.append("existing_defer")
            assert args[3] == 5 and args[12] == 88
            return "UPDATE 1"

    pool = Pool()
    def deny(*args, **kwargs):
        pytest.fail("new Telegram effect or post attempt")
    monkeypatch.setattr(ops, "_accounts", AsyncMock(return_value=[]))
    monkeypatch.setattr(ops, "_maintain", AsyncMock())
    monkeypatch.setattr(ops.lifecycle, "run_requests", AsyncMock(
        return_value={"verified": 0, "repaired": 0, "repair_failed": 0}))
    monkeypatch.setattr(ops, "_post_one", deny)
    monkeypatch.setattr(ops.tg, "bot_alive", deny)
    result = asyncio.run(ops.exec_tend(pool, None, 88, 5, {}))
    assert result["status"] == "done" and result["ok"] == 0
    assert pool.steps == (["channels", "why", "existing_defer", "bots"] if due else ["channels", "bots"])
    assert result["selection"] == {"channel_group": len(due), "bot": 0}
    projection = op_screen.outcome({"lifecycle": "done", "op_type": "farm_tend"}, executor_result=result)
    assert expected in projection["lines"]


def test_missing_or_malformed_selection_does_not_backfill_a_reason():
    base = dict(posts=0, bot_posts=0, joins=0, views=0, chat=0, post_fail=0, checked=0, lost=0)
    d = {"lifecycle": "done", "op_type": "farm_tend"}
    old = op_screen.outcome(d, executor_result=base)
    for bad in ({}, {"channel_group": 0}, {"channel_group": False, "bot": 0},
                {"channel_group": 0, "bot": -1}, {"channel_group": 0, "bot": "0"}):
        assert op_screen.outcome(d, executor_result={**base, "selection": bad}) == old
    assert "не попали ресурсы" not in " ".join(old["lines"])



def test_known_publication_failure_is_not_called_a_skip():
    result = dict(posts=0, bot_posts=0, joins=0, views=0, chat=0, post_fail=1,
                  checked=0, lost=0, selection={"channel_group": 1, "bot": 0})
    d = {"lifecycle": "done", "op_type": "farm_tend"}
    lines = op_screen.outcome(d, executor_result=result)["lines"]
    assert "Публикаций не выполнено: 1." in lines
    assert "В выборке к публикации или проверке бота: 1." in lines
    assert "пропуск" not in " ".join(lines).lower()


@pytest.mark.parametrize(("reason", "expected"), [
    ("creator_ineligible", "Ресурсов без подходящего исполнителя: 1."),
    ("backup_ineligible", "Ресурсов без подходящего исполнителя: 1."),
    ("lease_denied", "Ресурсов без резерва исполнителя: 1."),
    ("notext", "Слотов без текста для публикации: 1."),
    ("dup", "Слотов уже занято, повтор не запускался: 1."),
])
def test_tend_saves_observed_skip_without_pretending_to_send(monkeypatch, reason, expected):
    from services import op_worker

    events = []
    class Pool:
        async def fetch(self, sql, *args):
            assert args[0] == 5
            if "FROM tg_accounts" in sql or "FROM rl_revisions" in sql:
                return []
            if "kind IN ('channel','group')" in sql:
                return [{"id": 9, "creator_acc_id": 7, "profile_id": None,
                         "backup_acc_id": 8 if reason == "backup_ineligible" else None,
                         **_POST_SNAPSHOT}]
            assert "b.kind='bot'" in sql
            return []

        async def execute(self, sql, *args):
            if "FROM unnest($4::bigint[]" in sql:
                # lease_denied: аренда занята другой операцией. Сдвигаем срок
                # вперёд (без last_error, пачкой), иначе ресурс остаётся
                # просроченным и планировщик каждые 15 минут плодит пустую
                # операцию, пока аренда занята.
                assert "next_post_at" in sql and "last_error" not in sql
                assert 1200 <= args[0] <= 2400
                assert args[1:] == (5, 88, [9], [_NOW], [_NOW], ["channel"], ["ready"], [100], [7], [None])
                assert "q.owner_id = $2" in sql and "q.status = 'running'" in sql
                assert "q.pause_requested IS NOT TRUE" in sql and "q.requires_approval IS NOT TRUE" in sql
                assert "r.next_post_at = seen.slot" in sql and "r.updated_at = seen.version" in sql
                events.append("lease defer")
            else:
                assert "next_post_at" in sql and "last_error" in sql and args[0] == 9
                events.append("original defer")
                assert args[3] == 5 and args[12] == 88
                return "UPDATE 1"

    eligible = reason in {"lease_denied","notext","dup"}
    monkeypatch.setattr(ops, "_accounts", AsyncMock(return_value=[{"id":7}] if eligible else []))
    monkeypatch.setattr(op_worker, "try_claim_account", AsyncMock(return_value=reason in {"notext","dup"}))
    monkeypatch.setattr(op_worker, "release_accounts", AsyncMock())
    monkeypatch.setattr(op_worker, "_is_cancelled", AsyncMock(return_value=False))
    monkeypatch.setattr(op_worker, "cancellable_pause", AsyncMock())
    monkeypatch.setattr(ops, "_maintain", AsyncMock())
    monkeypatch.setattr(ops.lifecycle, "run_requests", AsyncMock(
        return_value={"verified": 0, "repaired": 0, "repair_failed": 0}))
    post = AsyncMock(return_value=reason)
    monkeypatch.setattr(ops, "_post_one", post)
    monkeypatch.setattr(ops.tg, "bot_alive", lambda *_: pytest.fail("no real bot action"))

    result = asyncio.run(ops.exec_tend(Pool(), None, 88, 5, {}))
    assert result["status"] == "done" and result["ok"] == 0
    assert result["post_fail"] == 0 and result["notify_owner"] is False
    # backup_ineligible: и создатель, и резерв не годятся — срок тоже сдвигается
    # (раньше нет: ресурс оставался просроченным, и каждый такт фермы заводил
    # новую пустую операцию).
    expected_events = {"creator_ineligible": ["original defer"],
                       "backup_ineligible": ["original defer"],
                       "lease_denied": ["lease defer"]}.get(reason, [])
    assert events == expected_events
    assert post.await_count == int(reason in {"notext","dup"})
    result = {**result, "tend_blockers": {**result.get("tend_blockers", {}),
              "synthetic_secret_additional_key": 1}}
    projection = op_screen.outcome({"lifecycle": "done", "op_type": "farm_tend"}, executor_result=result)
    assert expected in projection["lines"]
    assert "synthetic_secret" not in str(projection)


def test_malformed_or_old_blocker_receipt_exposes_no_inferred_reason():
    base = dict(posts=0, bot_posts=0, joins=0, views=0, chat=0, post_fail=0, checked=0, lost=0)
    d = {"lifecycle": "done", "op_type": "farm_tend"}
    old = op_screen.outcome(d, executor_result=base)
    for malformed in ({"notext": True}, {"notext": "1"}, {"notext": -1}, {"notext": 2**40}, []):
        assert op_screen.outcome(d,executor_result={**base,"tend_blockers":malformed}) == old
