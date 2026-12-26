"""Админское «Удалить все данные пользователя» удаляет всё, как /delete_my_data.

Раньше ветка админки стирала только ботов, подписки и платежи и отвечала
«Данные пользователя удалены»: аккаунты, сессии, аудитории, рассылки и архив
Хранилища с бизнес-перепиской оставались в базе. Условия Telegram для
разработчиков (п. 4.2) требуют удалять данные по запросу, а владелец
платформы (26.12.2026) попросил полное удаление, как у /delete_my_data.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

from services import owner_data

ROOT = Path(__file__).resolve().parents[1]


def _run(coro):
    return asyncio.run(coro)


def test_admin_delete_uses_the_owner_deletion_and_writes_the_journal(monkeypatch):
    calls, journal = [], []

    async def fake_delete(pool, owner_id):
        calls.append(owner_id)
        return {"deleted": {"accounts": 2, "vault_messages": 40, "managed_bots": 1}}

    async def fake_log(pool, admin_id, action, target_user_id=None, details=None, **kw):
        journal.append((admin_id, action, target_user_id, details))
        return 1

    from database import db
    monkeypatch.setattr(owner_data, "delete_owner_data", fake_delete)
    monkeypatch.setattr(db, "log_admin_action", fake_log)
    text = _run(owner_data.admin_delete(object(), 555, 9))
    assert calls == [555]
    assert "записей 43" in text and "платежи, подписки" in text
    assert journal == [(9, "delete_user_data", 555, {"rows": 43, "tables": 3})]


def test_admin_delete_reports_a_rolled_back_deletion_honestly(monkeypatch):
    journal = []

    async def failing(pool, owner_id):
        raise owner_data.OwnerDataDeleteError(["vault_messages"])

    async def fake_log(*a, **kw):
        journal.append(a)

    from database import db
    monkeypatch.setattr(owner_data, "delete_owner_data", failing)
    monkeypatch.setattr(db, "log_admin_action", fake_log)
    text = _run(owner_data.admin_delete(object(), 555, 9))
    assert "ничего не изменено" in text and "удалены" not in text
    assert journal == []


def test_admin_branch_no_longer_deletes_only_three_tables():
    src = (ROOT / "bot/handlers/admin.py").read_text(encoding="utf-8")
    branch = src[src.index('elif state == "delete_user":'):src.index('elif state == "grant":')]
    assert "owner_data.admin_delete(" in branch
    assert not re.search(r"DELETE FROM (payments|subscriptions|managed_bots)", branch), branch
