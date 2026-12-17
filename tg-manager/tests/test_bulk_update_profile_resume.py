"""Массовая смена профиля не меняет повторно аккаунты, уже изменённые до паузы.

Пауза, мягкая остановка и подхват операции другим процессом запускают
исполнителя заново. Раньше `_exec_bulk_update_profile` не вёл журнал целей и
снова звал Telegram для каждого аккаунта (сценарий 4 на двойнике Telegram).
Здесь исполнитель гоняется на стенде без сети: журнал — словарь в памяти,
вызовы Telegram — счётчик.
"""
from __future__ import annotations

import asyncio

import pytest
from services import op_worker as w
from services.op_drivers import profile as drv


class _Pool:
    """Ничего не делает: все обращения к базе подменены ниже."""


def _stand(monkeypatch, journal: dict, calls: list, fail_ids: set[int] = frozenset()):
    accounts = [{"id": i, "first_name": f"a{i}", "session_str": f"s{i}"} for i in (1, 2, 3, 4)]

    async def select_all_active(pool, owner_id, include_ids=None, **kw):
        return [a for a in accounts if a["id"] in include_ids]

    async def try_claim(ids):
        return list(ids)

    async def release(ids):
        return None

    async def safe_execute(*a, **kw):
        return None

    async def is_cancelled(pool, op_id):
        return False

    async def completed_targets(pool, op_id, **kw):
        return {k for k, (status, _) in journal.items() if status == "ok"}

    async def journal_done(pool, op_id, step, target, message=None, acc_id=None):
        journal[target] = ("ok", acc_id)
        return True

    async def journal_write(pool, query, *args, log_ctx="", where=""):
        assert "'error'" in query
        journal.setdefault(args[2], ("error", args[4]))
        return "ok"

    async def update_profile(session_str, _acc=None, **fields):
        calls.append(_acc["id"])
        return _acc["id"] not in fail_ids

    async def no_sleep(*_a, **_kw):
        return None

    monkeypatch.setattr(w.resource_selector, "select_all_active", select_all_active)
    monkeypatch.setattr(w, "try_claim_accounts", try_claim)
    monkeypatch.setattr(w, "release_accounts", release)
    monkeypatch.setattr(w, "_safe_execute", safe_execute)
    monkeypatch.setattr(w, "_is_cancelled", is_cancelled)
    monkeypatch.setattr(w, "completed_targets", completed_targets)
    monkeypatch.setattr(w, "_journal_done", journal_done)
    monkeypatch.setattr(w, "_journal_write", journal_write)
    from services import account_manager
    monkeypatch.setattr(account_manager, "update_profile", update_profile)
    monkeypatch.setattr(drv.asyncio, "sleep", no_sleep)


def _run(op_id: int = 7):
    params = {"account_ids": [1, 2, 3, 4], "field": "about", "value": "привет"}
    return asyncio.run(drv._exec_bulk_update_profile(_Pool(), None, op_id, 1, params))


def test_second_pass_skips_every_account_already_changed(monkeypatch):
    journal: dict = {}
    calls: list = []
    _stand(monkeypatch, journal, calls)
    first = _run()
    assert first["status"] == "done" and first["ok"] == 4
    assert sorted(calls) == [1, 2, 3, 4]
    assert set(journal) == {"acc#1", "acc#2", "acc#3", "acc#4"}

    calls.clear()
    second = _run()
    assert calls == [], "повторный проход снова позвал Telegram"
    assert second["ok"] == 4 and second["failed"] == 0


def test_resume_after_partial_pass_touches_only_the_rest(monkeypatch):
    journal = {"acc#1": ("ok", 1), "acc#2": ("ok", 2)}
    calls: list = []
    _stand(monkeypatch, journal, calls)
    res = _run()
    assert sorted(calls) == [3, 4]
    assert res["ok"] == 4


def test_failed_account_is_journaled_as_error_and_retried(monkeypatch):
    journal: dict = {}
    calls: list = []
    _stand(monkeypatch, journal, calls, fail_ids={3})
    res = _run()
    assert res["failed"] == 1 and res["ok"] == 3
    assert journal["acc#3"][0] == "error"

    calls.clear()
    _run()
    # Ошибка не считается сделанной: на продолжении аккаунт пробуют снова.
    assert calls == [3]


@pytest.mark.parametrize("name", ["_exec_bulk_update_profile"])
def test_executor_reads_and_writes_the_target_journal(name):
    import inspect
    src = inspect.getsource(getattr(drv, name))
    assert "completed_targets(" in src
    assert "_journal_done(" in src
    assert 'f"acc#{acc[\'id\']}"' in src
