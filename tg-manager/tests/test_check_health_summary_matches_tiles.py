"""Итог «Проверить все» обязан сходиться с плитками экрана «Аккаунты».

Жалоба со скриншотов: плитки «Все 52 · Активных 49 · Спамблок 2 · Мёртвые 1»,
а плашка итога проверки — «Проверено 52 · активен: 46 · сессия истекла: 1».
Пять аккаунтов пропали из виду. Причины:
  1. итог писался строкой на статус по алфавиту кода, а плашка показывает
     первые три строки — спам-блок и «ошибка проверки» уходили за обрез молча;
  2. ошибка связи статус в базе не меняет (так и надо), поэтому в плитках такой
     аккаунт оставался «Активным» — и итог об этом не говорил;
  3. при auth-ошибке аккаунт выключался, но вердикт в acc_status не писался —
     он выпадал из «Активных» и не попадал в «Мёртвые».
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

from services import op_worker

CLAIMED_AT = datetime(2026, 12, 6, tzinfo=UTC)


class _FakePool:
    def __init__(self, accounts):
        self._accounts = accounts
        self.verdicts: list[tuple[str, tuple]] = []

    async def fetch(self, query, *a):
        return self._accounts

    async def execute(self, query, *a, **kw):
        return "UPDATE 1"

    async def fetchrow(self, query, *a, **kw):
        if query == op_worker._HEALTH_PROBE_CURRENT:
            return {"status": "running", "current_attempt": True, "current_account": True}
        if query == op_worker._HEALTH_PROBE_ADMISSION:
            return {"attempt_intact": True, "eligible_ids": a[4]}
        assert "health_state_revision" in query
        assert kw["timeout"] > 0
        self.verdicts.append((query, a))
        return {"attempt_intact": True, "account_intact": True, "reactivated": False}

    async def fetchval(self, query, *a):
        return 0


def _acc(i):
    return {"id": i, "owner_id": 99, "health_state_revision": 7, "session_str": "s" * 20, "first_name": f"A{i}",
            "phone": "+1", "username": "u", "proxy_url": None}


def _check(results):
    pool = _FakePool([_acc(i) for i in range(1, len(results) + 1)])
    with patch("services.account_manager.check_account_status_full",
               AsyncMock(side_effect=results)), \
         patch.object(op_worker, "_is_cancelled", AsyncMock(return_value=False)), \
         patch("asyncio.sleep", new=AsyncMock()):
        res = asyncio.run(op_worker._exec_check_accounts_health(
            pool, None, 5, 99, {"check_spambot": True}, claimed_at=CLAIMED_AT))
    return res, pool


def test_whole_breakdown_fits_in_the_popup():
    res, _ = _check([
        {"status": "active", "reason": "ok"},
        {"status": "active", "reason": "ok"},
        {"status": "unknown", "reason": "сеть"},
        {"status": "spamblock", "spamblock_kind": "perm", "reason": "x"},
        {"status": "session_expired", "reason": "x", "auth_error": True},
    ])
    lines = res["summary"].split("\n")
    # Плашка показывает три строки — каждый статус обязан быть в них.
    head = "\n".join(lines[:3])
    for label in ("активен: 2", "спам-блок: 1", "сессия отозвана: 1",
                  "ошибка проверки: 1"):
        assert label in head, res["summary"]
    # Порядок по важности: активные первыми, ошибки проверки последними.
    breakdown = lines[1]
    assert breakdown.index("активен") < breakdown.index("спам-блок") \
        < breakdown.index("сессия") < breakdown.index("ошибка проверки"), breakdown
    # Сумма раскладки равна числу проверенных.
    assert sum(res["status_counts"].values()) == res["checked"] == 5


def test_unconfirmed_verdicts_are_named_in_summary():
    res, _ = _check([
        {"status": "active", "reason": "ok"},
        {"status": "unknown", "reason": "сеть"},
        {"status": "unknown", "reason": "сеть"},
    ])
    assert res["unchanged"] == 2
    assert "Без подтверждения: 2" in res["summary"]
    assert "эта проверка не изменила их статус" in res["summary"]


def test_auth_error_writes_verdict_not_only_is_active():
    _, pool = _check([
        {"status": "session_expired", "reason": "отозван", "auth_error": True},
    ])
    assert len(pool.verdicts) == 1
    query, args = pool.verdicts[0]
    assert "WHEN $8='auth' THEN FALSE" in query
    assert "THEN $9 ELSE a.acc_status" in query
    assert args[:2] == (5, 99)
    assert args[3:10] == (CLAIMED_AT, 1, 99, 7, "auth", "session_expired", "отозван")


def test_popup_marks_truncated_summary():
    src = (Path(__file__).resolve().parent.parent / "mini_app" / "index.html").read_text(
        encoding="utf-8")
    start = src.index("function showOpComplete(op)")
    body = src[start:start + 3000]
    assert "в деталях" in body, "обрез итога в плашке должен быть помечен"


def test_interrupted_health_probe_explains_partial_without_inventing_counts():
    cases = (
        ("unreadable", "Не удалось подтвердить условия проверки аккаунтов", {}),
        ("not_admitted", "Попытка проверки не подтверждена", {}),
        ("superseded", "Попытка проверки перестала быть текущей", {"checked": 0}),
    )

    for mode, reason, extra in cases:
        class InterruptedPool(_FakePool):
            async def fetchrow(self, query, *args, **kwargs):
                if query == op_worker._HEALTH_PROBE_ADMISSION:
                    if mode == "unreadable":
                        raise TimeoutError("synthetic admission check")
                    if mode == "not_admitted":
                        return {"attempt_intact": False, "eligible_ids": []}
                if query == op_worker._HEALTH_PROBE_CURRENT:
                    assert mode == "superseded"
                    return {"status": "running", "current_attempt": False, "current_account": False}
                return await super().fetchrow(query, *args, **kwargs)

        pool = InterruptedPool([_acc(1)])
        with patch("services.account_manager.check_account_status_full", AsyncMock()) as probe, \
             patch("services.account_health_verdict.settle_deferred_intent", AsyncMock()) as settle, \
             patch.object(op_worker, "_claim_available_accounts", AsyncMock(return_value=pool._accounts)), \
             patch.object(op_worker, "_is_cancelled", AsyncMock(return_value=False)):
            result = asyncio.run(op_worker._exec_check_accounts_health(
                pool, None, 5, 99, {"check_spambot": False}, claimed_at=CLAIMED_AT))
        # База пишет подтверждённые счётчики явно (ok/failed = 0, #545) и
        # квитанцию аренды (#474); выдуманных положительных чисел быть не должно.
        assert {k: result.get(k) for k in ("status", "reason", "summary", *extra)} == {
            "status": "partial", "reason": reason, "summary": reason, **extra}
        assert result.get("ok", 0) == 0 and result.get("failed", 0) == 0
        assert not pool.verdicts
        probe.assert_not_called()
        if mode == "unreadable":
            settle.assert_not_called()
        else:
            settle.assert_awaited_once_with(pool, 5, 99, op_worker._WORKER_ID, CLAIMED_AT)
