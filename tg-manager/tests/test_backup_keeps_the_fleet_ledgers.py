"""Бэкап по умолчанию берёт журналы лимитов флота (R11, 22.12).

operation_audit (суточный бюджет аккаунта, что он создал) и dm_campaign_log
(кому рассылка уже писала) исключались из автобэкапа как «шумные логи».
Учение восстановления требует их (_FLEET_BUDGET_LEDGERS), поэтому раз в неделю
приходило «⚠️ Учение не пройдено» на исправной базе, а восстановленная база
пустила бы аккаунты в работу с нулевым счётом.
"""
from __future__ import annotations

from services import db_backup


def test_the_default_backup_keeps_the_fleet_budget_ledgers(monkeypatch):
    monkeypatch.delenv("DB_BACKUP_EXCLUDE", raising=False)
    excluded = db_backup._excluded_tables()
    assert not excluded & db_backup._FLEET_BUDGET_LEDGERS, excluded
    # Шумные журналы по-прежнему не едут.
    assert {"operation_log", "activity_log"} <= excluded


def test_an_explicit_exclude_still_wins(monkeypatch):
    monkeypatch.setenv("DB_BACKUP_EXCLUDE", "operation_audit, dm_campaign_log")
    assert db_backup._excluded_tables() == {"operation_audit", "dm_campaign_log"}
