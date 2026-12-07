"""The bot reports a recorded observation without crediting it as a repair."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from bot.handlers import infra_health_center as center
from services import recovery_engine


def test_manual_recovery_reports_observation_as_needs_review(monkeypatch):
    entry = recovery_engine.RecoveryAction(
        recovery_type="operation", target_type="operation", target_id=91,
        action="report_unfinished", severity="warning", owner_id=17,
        status="observed", outcome={"restored": False, "notification": "not_sent"},
    )
    report = AsyncMock(return_value=[entry])
    edit = AsyncMock()
    cb = SimpleNamespace(from_user=SimpleNamespace(id=17), answer=AsyncMock())
    monkeypatch.setattr(recovery_engine, "_recover_owner", report)
    monkeypatch.setattr(center, "safe_edit", edit)
    asyncio.run(center.cb_hc_run_recovery(cb, None))
    report.assert_awaited_once_with(None, None, 17, report_trigger="manual")
    args, _ = edit.await_args
    assert "Требует проверки; не восстановлена" in args[1] and "#91" in args[1]
    assert "0 успешных" in args[1] and "1 требуют проверки" in args[1]


def test_no_new_actions_does_not_imply_healthy_infrastructure(monkeypatch):
    edit = AsyncMock()
    cb = SimpleNamespace(from_user=SimpleNamespace(id=17), answer=AsyncMock())
    monkeypatch.setattr(recovery_engine, "_recover_owner", AsyncMock(return_value=[]))
    monkeypatch.setattr(center, "safe_edit", edit)
    asyncio.run(center.cb_hc_run_recovery(cb, None))
    args, _ = edit.await_args
    assert "Новых действий или записей нет." in args[1]
    assert "инфраструктура в норме" not in args[1]


def test_manual_failed_observation_is_not_reported_as_empty(monkeypatch):
    warn = recovery_engine.RecoveryAction(
        recovery_type="operation", target_type="operation", target_id=None,
        action="report_unavailable", severity="warning", owner_id=17, status="failed",
    )
    edit = AsyncMock()
    cb = SimpleNamespace(from_user=SimpleNamespace(id=17), answer=AsyncMock())
    monkeypatch.setattr(recovery_engine, "_recover_owner", AsyncMock(return_value=[warn]))
    monkeypatch.setattr(center, "safe_edit", edit)
    asyncio.run(center.cb_hc_run_recovery(cb, None))
    args, _ = edit.await_args
    assert "Не удалось подтвердить запись в истории" in args[1]
    assert "#None" not in args[1] and "Новых действий или записей нет." not in args[1]
