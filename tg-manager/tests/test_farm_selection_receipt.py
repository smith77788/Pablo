"""Bounded reporting only: all pools and Telegram interactions are synthetic."""
import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest

from services import op_screen, resource_farm_ops as ops


@pytest.mark.parametrize(("due", "expected"), [
    ([], "В выборку на этот запуск не попали ресурсы для публикаций или проверок ботов."),
    ([{"id": 9, "creator_acc_id": 7, "backup_acc_id": None, "next_post_at": None, "tg_id": 101, "kind": "channel"}],
     "В выборке к публикации или проверке бота: 1."),
])
def test_worker_records_existing_selection_without_another_read_or_rpc(monkeypatch, due, expected):
    class Pool:
        def __init__(self):
            self.steps = []

        async def fetch(self, sql, *args):
            assert "farm_resources" in sql and args[0] == 5
            if "kind IN ('channel','group')" in sql:
                self.steps.append("channels")
                return due
            assert "b.kind='bot'" in sql
            self.steps.append("bots")
            return []

        async def execute(self, sql, *args):
            assert "next_post_at" in sql and "last_error" in sql
            assert args == (88, 5, "fixture-worker", claim, 9, 7, None, 101, "channel")
            self.steps.append("existing_defer")

    pool = Pool()
    claim = datetime(2026, 12, 10, tzinfo=timezone.utc)
    def deny(*args, **kwargs):
        pytest.fail("new Telegram effect or post attempt")
    monkeypatch.setattr(ops, "_accounts", AsyncMock(return_value=[]))
    monkeypatch.setattr(ops, "_maintain", AsyncMock())
    monkeypatch.setattr(ops, "_post_one", deny)
    monkeypatch.setattr(ops.tg, "bot_alive", deny)
    result = asyncio.run(ops.exec_tend(pool, None, 88, 5, {}, dispatch_claim=("fixture-worker", claim)))
    assert result["status"] == "done" and result["ok"] == 0
    assert pool.steps == (["channels", "existing_defer", "bots"] if due else ["channels", "bots"])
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
