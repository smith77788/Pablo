"""Регрессия: check_accounts_health падал «failed 0/N» при лаге миграции колонок.

_HC_COLS (device-fingerprint + proxy) через _safe_fetch глушил
UndefinedColumnError → [] → «Нет аккаунтов» → операция failed за 1с, 0/6, хотя
аккаунты есть (скрин пользователя: op #85 check_accounts_health failed 0/6).
Теперь: полный набор → фолбэк на минимальный → реальная ошибка (не ложное
«нет аккаунтов»).
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

from services import op_worker

CLAIMED_AT = datetime(2026, 12, 6, tzinfo=UTC)


class _FakePool:
    """fetch: полный запрос (_HC_COLS с device-полями) падает, минимальный — ок."""

    def __init__(self, accounts, fail_full=True, fail_min=False):
        self._accounts = accounts
        self._fail_full = fail_full
        self._fail_min = fail_min
        self.selected = []

    async def fetch(self, query, *a):
        if "a.session_str" not in query or "LEFT JOIN user_proxies" not in query:
            return []  # ancillary fleet readiness or notification reads
        self.selected.append(query)
        assert "a.owner_id, a.health_state_revision" in query
        is_full = "device_model" in query
        if is_full and self._fail_full:
            raise Exception('column a.app_version does not exist')
        if (not is_full) and self._fail_min:
            raise Exception('db down')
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
        return {"attempt_intact": True, "account_intact": True, "reactivated": False}

    async def fetchval(self, query, *a):
        return 0


def _run(coro):
    return asyncio.run(coro)


def _acc(i=1):
    return {"id": i, "owner_id": 99, "health_state_revision": 7, "session_str": "s", "first_name": "A", "phone": "+1", "username": "u", "proxy_url": None}


def test_falls_back_to_minimal_and_processes():
    pool = _FakePool([_acc(1), _acc(2)], fail_full=True, fail_min=False)
    with patch.object(op_worker, "_is_cancelled", AsyncMock(return_value=False)), \
         patch("services.account_manager.check_account_status_full", AsyncMock(return_value={"status": "active"})), \
         patch("services.account_manager.should_persist_account_status", lambda *a, **k: False), \
         patch("asyncio.sleep", new=AsyncMock()):
        res = _run(op_worker._exec_check_accounts_health(pool, None, 5, 99, {"check_spambot": False}, claimed_at=CLAIMED_AT))
    # НЕ «нет аккаунтов»: фолбэк нашёл 2 аккаунта и обработал их
    assert res["status"] == "done" and res["checked"] == 2
    assert "Проверено" in res["summary"]
    assert len(pool.selected) == 2 and "device_model" in pool.selected[0]
    assert "device_model" not in pool.selected[1]


def test_real_db_error_surfaced_not_masked():
    pool = _FakePool([], fail_full=True, fail_min=True)
    with patch("services.account_manager.check_account_status_full", AsyncMock()), \
         patch("services.account_manager.should_persist_account_status", lambda *a, **k: False):
        res = _run(op_worker._exec_check_accounts_health(pool, None, 5, 99, {}, claimed_at=CLAIMED_AT))
    assert res["status"] == "failed" and "Ошибка запроса" in res["reason"]


def test_genuinely_no_accounts_still_reports_no_accounts():
    pool = _FakePool([], fail_full=False, fail_min=False)
    with patch("services.account_manager.check_account_status_full", AsyncMock()), \
         patch("services.account_manager.should_persist_account_status", lambda *a, **k: False):
        res = _run(op_worker._exec_check_accounts_health(pool, None, 5, 99, {}, claimed_at=CLAIMED_AT))
    assert res["status"] == "failed" and "Нет аккаунтов" in res["reason"]
