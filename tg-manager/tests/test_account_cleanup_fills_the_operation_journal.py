"""Чистка аккаунта пишет журнал операции по каждой цели, с аккаунтом.

Жалоба владельца 24.12.2026: «у большинства операций пустой журнал». Выход из
чатов, прочтение диалогов, удаление личных диалогов и контактов считали
успехи и ошибки только счётчиками, и карточка операции показывала «по журналу
завершено 0», пустые «Цели» и «Исполнители», хотя работа шла. Теперь каждый
чат, диалог и контакт — строка журнала: исход, код итога и аккаунт.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from services import op_worker
from services.op_drivers import account_cleanup as ac


class _Pool:
    def __init__(self, acc):
        self._acc = acc
        self.executed: list = []
        self.many: list = []

    async def fetchrow(self, q, *a):
        return self._acc

    async def fetch(self, q, *a):
        return []

    async def execute(self, q, *a):
        self.executed.append((q, a))
        return "OK"

    async def executemany(self, q, rows):
        self.many.append((q, list(rows)))
        return "OK"

    def journal(self):
        return [a for q, a in self.executed if "INSERT INTO operation_log" in q]


class FloodWaitError(Exception):
    pass


def _dialog(i, title, username=None, is_user=False):
    ent = SimpleNamespace(id=i, username=username, title=title, first_name=None,
                          last_name=None)
    return SimpleNamespace(id=i, name=title, entity=ent, is_user=is_user,
                           is_group=not is_user, is_channel=False, unread_count=3,
                           date=None, archived=False, pinned=False)


def _client(dialogs, fail_on=None):
    client = AsyncMock()
    client.get_dialogs = AsyncMock(return_value=dialogs)

    async def _act(entity, *a, **k):
        if fail_on is not None and entity is fail_on:
            raise FloodWaitError("A wait of 30 seconds is required")

    client.delete_dialog = AsyncMock(side_effect=_act)
    client.send_read_acknowledge = AsyncMock(side_effect=_act)
    return client


def _run(executor, pool, dialogs, fail_on=None, params=None):
    client = _client(dialogs, fail_on)
    with patch("services.account_manager._make_client", return_value=client), \
         patch.object(op_worker, "_is_cancelled", AsyncMock(return_value=False)), \
         patch.object(op_worker, "cancellable_pause", AsyncMock()), \
         patch("asyncio.sleep", new=AsyncMock()):
        return asyncio.run(executor(pool, None, 7, 99, {"account_id": 31, **(params or {})}))


def test_every_left_chat_and_every_failure_lands_in_the_journal():
    acc = {"id": 31, "session_str": "s", "proxy_url": ""}
    pool = _Pool(acc)
    a, b = _dialog(1, "Клуб", "club"), _dialog(2, "Барахолка")
    with patch("services.account_cleaner.pick_chats_to_leave", return_value=([a, b], {})):
        res = _run(op_worker._exec_leave_all_chats, pool, [a, b], fail_on=b.entity)
    assert res["left"] == 1 and res["failed"] == 1
    rows = pool.journal()
    assert len(rows) == 2, "не каждая цель попала в журнал операции"
    ok = [r for r in rows if r[2] == "@club"]
    err = [r for r in rows if r[2] == "Барахолка · 2"]
    assert ok and ok[0][4] == 31, "успех записан без аккаунта — «Исполнители» пусты"
    # Отказ пишет общая дверь `_journal_error`: (op, шаг, цель, текст, код, аккаунт).
    assert err and err[0][5] == 31 and err[0][4] == "flood_wait", err
    assert err[0][3].startswith("не вышел")


def test_read_and_private_dialogs_write_their_targets():
    acc = {"id": 31, "session_str": "s", "proxy_url": ""}
    d1 = _dialog(5, "Иван", "ivan", is_user=True)
    pool = _Pool(acc)
    _run(op_worker._exec_read_all_dialogs, pool, [d1])
    assert [(r[2], r[4]) for r in pool.journal()] == [("@ivan", 31)]
    pool = _Pool(acc)
    with patch("services.account_cleaner.pick_private_dialogs", return_value=([d1], {})):
        _run(op_worker._exec_delete_private_dialogs, pool, [d1])
    assert [(r[2], r[4]) for r in pool.journal()] == [("@ivan", 31)]


def test_bulk_contact_delete_writes_one_row_per_contact():
    acc = {"id": 31, "session_str": "s", "proxy_url": ""}
    users = [SimpleNamespace(id=10, username="a", first_name="A", last_name=None,
                             mutual_contact=False),
             SimpleNamespace(id=11, username=None, first_name="Б", last_name="В",
                             mutual_contact=False)]
    client = AsyncMock()
    client.side_effect = [SimpleNamespace(users=users), None]
    pool = _Pool(acc)
    with patch("services.account_manager._make_client", return_value=client), \
         patch.object(op_worker, "_is_cancelled", AsyncMock(return_value=False)), \
         patch("asyncio.sleep", new=AsyncMock()):
        res = asyncio.run(op_worker._exec_delete_contacts(pool, None, 7, 99, {"account_id": 31}))
    assert res["deleted"] == 2
    assert len(pool.many) == 1
    rows = pool.many[0][1]
    assert [(r[2], r[3]) for r in rows] == [("@a", 31), ("Б В · 11", 31)]


def test_target_names_are_unique_and_readable():
    assert ac._dialog_target(_dialog(1, "Клуб", "@club")) == "@club"
    assert ac._dialog_target(_dialog(2, "  Барахолка  ")) == "Барахолка · 2"
    assert ac._dialog_target(SimpleNamespace(id=3)) == "3"


def test_bulk_profile_update_writes_one_row_per_account():
    """Массовая правка профилей: аккаунт — и цель, и исполнитель."""
    from services.op_drivers import profile

    accs = [{"id": 31, "first_name": "Xfbcpax", "phone": "+7", "session_str": "s"},
            {"id": 32, "first_name": None, "phone": 79001112233, "session_str": "s"}]
    pool = _Pool(None)

    async def _update(session, _acc=None, **kw):
        return True if _acc["id"] == 31 else {"flood_wait": 3600}

    with patch.object(op_worker.resource_selector, "select_all_active",
                      AsyncMock(return_value=accs)), \
         patch.object(op_worker, "try_claim_accounts", AsyncMock(return_value=[31, 32])), \
         patch.object(op_worker, "_is_cancelled", AsyncMock(return_value=False)), \
         patch.object(op_worker, "_note_flood_penalty", AsyncMock()), \
         patch("services.account_manager.update_profile", side_effect=_update), \
         patch("asyncio.sleep", new=AsyncMock()):
        res = asyncio.run(op_worker._exec_bulk_update_profile(
            pool, None, 7, 99, {"account_ids": [31, 32], "field": "about", "value": "Привет"}))
    assert res["ok"] == 1 and res["failed"] == 1
    rows = pool.journal()
    assert [(r[2], r[3], r[5], r[6]) for r in rows] == [
        ("Xfbcpax · #31", "ok", 31, "ok"),
        ("79001112233 · #32", "error", 32, "flood_wait")], rows
    assert profile.account_target({"id": 5}) == "Аккаунт #5"


def test_contacts_push_writes_one_row_per_account(monkeypatch):
    """Выгрузка в книги флота: строка на аккаунт, карантин — пропуск, не ошибка."""
    from database import db
    from services.contacts_hub import device_sync, sync_service

    accs = {7: {"id": 7, "phone": "+7999", "first_name": "Аня", "session_str": "s"},
            8: {"id": 8, "phone": "+7888", "first_name": None, "session_str": "s"},
            9: {"id": 9, "phone": "+7777", "first_name": None, "session_str": None}}

    async def _acc(pool, acc_id, owner):
        return accs[acc_id]

    async def _hub(pool, owner):
        return [{"phone": "+71"}]

    async def _push(sess, acc, contacts):
        return {"sent": 1, "imported": 1, "already": 0, "left": 0}

    async def _quarantined(pool, acc_id):
        return acc_id == 8

    async def _yes(*a, **k):
        return True

    async def _none(*a, **k):
        return None

    monkeypatch.setattr(db, "get_account_for_telethon", _acc)
    monkeypatch.setattr(device_sync, "hub_contacts", _hub)
    monkeypatch.setattr(device_sync, "push_contacts", _push)
    monkeypatch.setattr(sync_service, "sync_account", _none)
    monkeypatch.setattr(op_worker, "_is_cancelled", AsyncMock(return_value=False))
    monkeypatch.setattr(op_worker, "try_claim_account", _yes)
    monkeypatch.setattr(op_worker, "release_accounts", _none)
    monkeypatch.setattr(op_worker._infra_mem, "is_account_quarantined", _quarantined)
    pool = _Pool(None)
    asyncio.run(op_worker._exec_contacts_push(pool, 1, 5, {"account_ids": [7, 8, 9]}))
    rows = [(r[2], r[3], r[5]) for r in pool.journal()]
    assert rows == [("Аня · #7", "ok", 7), ("+7888 · #8", "skip", 8),
                    ("+7777 · #9", "error", 9)], rows
