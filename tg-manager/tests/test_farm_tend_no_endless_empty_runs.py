"""Отлёжка не плодит пустые операции по ресурсам, которые некому обслужить.

Жалоба владельца (13.12.2026, операция №1468 и предыдущие): «Ферма: отлёжка»
каждые 15–30 минут заводилась по расписанию и «завершалась» с нулём действий —
«Ресурсов без подходящего исполнителя: 5», «Проверено ресурсов: 6», без единого
названия и причины. Две первопричины:

1. Ресурс, у которого не годятся НИ создатель, НИ резервный админ, только
   считался в ``executor_unavailable``: срок ``next_post_at`` не сдвигался, и
   планировщик (``_has_tend_work``) видел «работу» на каждом такте.
2. Проверка живости, на которую Telegram не ответил (ошибка, флуд), не двигала
   курсор ``alive_checked_at`` — ресурс оставался «пора проверить» навсегда.

Всё синтетическое: пул и Telegram — заглушки.
"""
import asyncio
import random
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest

from services import op_screen, resource_farm_ops as ops


def _patch_worker(monkeypatch):
    from services import op_worker

    monkeypatch.setattr(op_worker, "try_claim_account", AsyncMock(return_value=True))
    monkeypatch.setattr(op_worker, "release_accounts", AsyncMock())
    monkeypatch.setattr(op_worker, "_is_cancelled", AsyncMock(return_value=False))
    monkeypatch.setattr(op_worker, "cancellable_pause", AsyncMock())


def test_resource_without_creator_and_backup_is_deferred_with_named_reason(monkeypatch):
    _patch_worker(monkeypatch)
    deferred = []

    class Pool:
        async def fetch(self, sql, *args):
            if "FROM tg_accounts" in sql:
                assert args[0] == 5 and sorted(args[1]) == [7, 8]
                return [
                    {"id": 7, "is_active": False, "acc_status": "active", "cooldown_until": None,
                     "cooldown_left": None},
                    {"id": 8, "is_active": True, "acc_status": "active", "cooldown_until": None,
                     "cooldown_left": 600.0},
                ]
            if "kind IN ('channel','group')" in sql:
                return [{"id": 9, "title": "Канал‮ про котов", "creator_acc_id": 7,
                         "backup_acc_id": 8, "profile_id": None, "kind": "channel", "status": "ready",
                         "tg_id": 100, "next_post_at": datetime(2026, 12, 1, tzinfo=timezone.utc),
                         "updated_at": datetime(2026, 12, 1, tzinfo=timezone.utc), "last_error": None}]
            assert "b.kind='bot'" in sql
            return []

        async def execute(self, sql, *args):
            assert "next_post_at = now() + make_interval" in sql and "next_post_at <= now()" in sql
            # Атомарная защита: перенос срока только пока операция ещё идёт.
            assert "status = 'running'" in sql
            deferred.append(args)
            assert args[3:] == (5, datetime(2026, 12, 1, tzinfo=timezone.utc),
                                datetime(2026, 12, 1, tzinfo=timezone.utc),
                                'channel', 'ready', 100, 7, 8, None, 88)
            return "UPDATE 1"

    monkeypatch.setattr(ops, "_accounts", AsyncMock(return_value=[]))
    monkeypatch.setattr(ops, "_maintain", AsyncMock())
    monkeypatch.setattr(ops.lifecycle, "run_requests", AsyncMock(
        return_value={"verified": 0, "repaired": 0, "repair_failed": 0}))
    monkeypatch.setattr(ops, "_post_one", lambda *a, **k: pytest.fail("публиковать некем"))

    result = asyncio.run(ops.exec_tend(Pool(), None, 88, 5, {}))

    # Срок сдвинут: следующий такт фермы не увидит этот ресурс «просроченным».
    assert len(deferred) == 1
    rid, delay, error = deferred[0][:3]
    assert rid == 9
    # Резервный админ на паузе ещё 10 минут — пробуем сразу после неё, а не через 6 часов.
    assert delay == 600.0 + 300
    assert "аккаунт #7 отключён" in error and "аккаунт #8 на паузе ещё 10 мин" in error
    assert result["tend_blockers"]["executor_unavailable"] == 1
    assert result["notify_owner"] is False

    lines = op_screen.outcome({"lifecycle": "done", "op_type": "farm_tend"},
                              executor_result=result)["lines"]
    text = "\n".join(lines)
    assert "«Канал про котов»: некем публиковать — создатель: аккаунт #7 отключён" in text
    assert "‮" not in text
    assert "пустые запуски по ним не повторяются" in text


@pytest.mark.parametrize(("row", "reason", "delay"), [
    (None, "аккаунт #7 удалён из флота", 6 * 3600.0),
    ({"is_active": False, "acc_status": "active", "cooldown_left": None},
     "аккаунт #7 отключён", 6 * 3600.0),
    ({"is_active": True, "acc_status": "active", "cooldown_left": 90000.0},
     "аккаунт #7 на паузе ещё 1500 мин", 6 * 3600.0),
    ({"is_active": True, "acc_status": "spamblock", "cooldown_left": -5.0},
     "аккаунт #7 в состоянии «spamblock» — публиковать нельзя", 6 * 3600.0),
    ({"is_active": True, "acc_status": "active", "cooldown_left": None},
     "аккаунт #7 без сессии, под карантином риск-пульса или без прокси", 6 * 3600.0),
])
def test_unusable_account_reason(row, reason, delay):
    class Pool:
        async def fetch(self, sql, *args):
            assert "owner_id=$1" in sql and args == (5, [7])
            return [] if row is None else [{"id": 7, "cooldown_until": None, **row}]

    assert asyncio.run(ops._why_unusable(Pool(), 5, [7, 0])) == {7: (reason, delay)}


def test_reason_read_failure_still_defers():
    class Pool:
        async def fetch(self, sql, *args):
            raise ConnectionError("blip")

    why = asyncio.run(ops._why_unusable(Pool(), 5, [7]))
    assert why == {7: ("аккаунт сейчас не годится для публикаций", 6 * 3600.0)}


@pytest.mark.parametrize("outcome", ["error", "flood"])
def test_unanswered_alive_check_moves_cursor(monkeypatch, outcome):
    _patch_worker(monkeypatch)
    checked_at = datetime(2026, 12, 1, tzinfo=timezone.utc)
    writes = []

    class Pool:
        async def fetch(self, sql, *args):
            if "alive_checked_at IS NULL OR" in sql:
                return [{"id": 9, "title": "Группа", "creator_acc_id": 7, "tg_id": 100,
                         "access_hash": 1, "kind": "group", "status": "warming",
                         "alive_checked_at": checked_at}]
            return []

        async def execute(self, sql, *args):
            writes.append((sql, args))

    monkeypatch.setattr(ops, "_accounts", AsyncMock(return_value=[{"id": 7}]))
    monkeypatch.setattr(ops.tg, "check_alive", AsyncMock(return_value={"outcome": outcome}))
    monkeypatch.setattr(ops.asyncio, "sleep", AsyncMock())
    counters = {"checked": 0, "lost": 0}
    blockers, issues = {"check_unavailable": 0, "check_failed": 0}, []

    asyncio.run(ops._maintain(Pool(), 5, 88, counters, random.Random(1), blockers, issues))

    assert len(writes) == 1
    sql, args = writes[0]
    # Курсор сдвинут так, что следующая проверка — через ~6 часов; статус не тронут.
    assert "alive_checked_at = now() - make_interval(secs => $9)" in sql and "status=" not in sql.split("WHERE")[0]
    assert args[-1] == float(24 * 3600 - 6 * 3600)
    assert args[:8] == (9, 5, 7, 100, 1, "group", "warming", checked_at)
    assert counters == {"checked": 1, "lost": 0}
    assert blockers["check_failed"] == 1
    assert issues and issues[0]["title"] == "Группа" and "повтор через 6 ч" in issues[0]["reason"]


def test_screen_ignores_malformed_issues_and_caps_them():
    base = dict(posts=0, bot_posts=0, joins=0, views=0, chat=0, post_fail=0, checked=0, lost=0)
    d = {"lifecycle": "done", "op_type": "farm_tend"}
    plain = op_screen.outcome(d, executor_result=base)["lines"]
    for bad in (None, "x", [1, None, {"title": 1, "reason": "r"}, {"title": "t"}, {"title": "", "reason": "r"}]):
        assert op_screen.outcome(d, executor_result={**base, "tend_issues": bad})["lines"] == plain
    many = [{"title": f"r{i}", "reason": "проверка живости не удалась"} for i in range(40)]
    lines = op_screen.outcome(d, executor_result={**base, "tend_issues": many})["lines"]
    assert sum(line.startswith("• ") for line in lines) == 15
