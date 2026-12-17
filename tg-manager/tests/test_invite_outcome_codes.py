"""Коды итога у отказов массового инвайта (R3, дефект из R5 сценария 3).

ЧТО БЫЛО СЛОМАНО. Инвайтер пишет в журнал причину отказа своими словами:
подпись корзины («👻 нет в Telegram …»), «not added (privacy/limit —
missing_invitee)», «peer flood — аккаунт ограничен». Справочник
`outcome_codes` ни одну из них не узнавал, и у всех отказов инвайта код
выходил «Ошибка»: фильтр журнала по коду и сводка по кодам не отличали
мёртвую цель от закрытой приватностью и от ограниченного аккаунта.

Теперь исполнитель пишет код в `operation_log.outcome` сам, по корзине
отказа, а английские метки инвайтера справочник узнаёт и у старых строк.
"""
from __future__ import annotations

import pytest
from services import mass_inviter_engine as inv
from services import op_worker
from services import outcome_codes as oc

from tests.test_invite_retention_marker import _mk_stand, _run
from tests.worker_source import worker_source


def test_every_invite_bucket_has_a_decided_code():
    """Новая корзина отказа без решения о коде не проходит тихо в «Ошибку»."""
    kinds = set(inv.FAIL_LABELS)
    assert kinds == set(oc.INVITE_KIND_CODES), (
        f"корзины без кода: {sorted(kinds - set(oc.INVITE_KIND_CODES))}; "
        f"лишние: {sorted(set(oc.INVITE_KIND_CODES) - kinds)}")
    assert set(oc.INVITE_KIND_CODES.values()) <= set(oc.CODES)


@pytest.mark.parametrize("message, code", [
    (inv.FAIL_LABELS[inv.FAIL_DEAD], oc.NOT_FOUND),
    (inv.FAIL_LABELS[inv.FAIL_PRIVACY], oc.PRIVACY_RESTRICTED),
    (inv.FAIL_LABELS[inv.FAIL_NOT_MUTUAL], oc.PRIVACY_RESTRICTED),
    (inv.FAIL_LABELS[inv.FAIL_BANNED], oc.TARGET_BANNED),
    (inv.FAIL_LABELS[inv.FAIL_ALREADY_IN], oc.ALREADY_MEMBER),
    (inv.FAIL_LABELS[inv.FAIL_OTHER], oc.ERROR),
    ("not added (privacy/limit — missing_invitee)", oc.PRIVACY_RESTRICTED),
    ("peer flood — аккаунт ограничен", oc.PEER_FLOOD),
    ("peer flood", oc.PEER_FLOOD),
    ("flood wait 30s", oc.FLOOD_WAIT),
    ("privacy restricted", oc.PRIVACY_RESTRICTED),
    ("not mutual contact", oc.PRIVACY_RESTRICTED),
    ("нет доступа к чату (ChatAdminRequiredError)", oc.ERROR),
])
def test_invite_messages_get_their_code(message, code):
    assert oc.invite_kind_code(message, inv.FAIL_LABELS) == code


@pytest.mark.parametrize("message, code", [
    ("not added (privacy/limit — missing_invitee)", oc.PRIVACY_RESTRICTED),
    ("peer flood — аккаунт ограничен", oc.PEER_FLOOD),
    ("flood wait 30s", oc.FLOOD_WAIT),
])
def test_old_rows_without_outcome_are_read_by_the_same_markers(message, code):
    """Строки, записанные до правки (outcome пуст), выводятся по тексту."""
    assert oc.infer("error", message) == code


def test_the_sql_reader_knows_the_new_markers():
    """SQL-вывод кода строится из той же таблицы шаблонов."""
    sql = oc.sql_outcome("log.")
    for marker in ("missing_invitee", "peer flood", "flood wait [0-9]+",
                   "privacy restricted", "not mutual contact"):
        assert marker in sql


class _JournalPool:
    """Ловит строки журнала: успехи (executemany) и отказы (execute)."""

    def __init__(self):
        self.errors: list[tuple] = []

    async def execute(self, q, *a):
        if "INSERT INTO operation_log" in q and "'error'" in q:
            self.errors.append((q, a))
        return "OK"

    async def executemany(self, q, args):
        return "OK"

    async def fetch(self, q, *a):
        return []

    async def fetchrow(self, q, *a):
        return None


def test_the_executor_writes_the_code_of_each_refused_target(monkeypatch):
    _mk_stand(monkeypatch)
    dead = inv.FAIL_LABELS[inv.FAIL_DEAD]

    async def _batch(session, acc, group, refs, pace_mult=1.0, bulk=None, **_kw):
        return {
            "ok": 1, "failed": 2,
            "errors": [f"@a: {dead}",
                       "@b: not added (privacy/limit — missing_invitee)"],
            "fail_kinds": {inv.FAIL_DEAD: 1, inv.FAIL_PRIVACY: 1},
        }
    monkeypatch.setattr(inv, "invite_batch", _batch)

    pool = _JournalPool()
    _run(pool)
    got = {}
    for q, a in pool.errors:
        assert "outcome" in q, "строка отказа инвайта пишется без кода итога"
        got[a[2]] = a[-1]
    assert got == {"@a": oc.NOT_FOUND, "@b": oc.PRIVACY_RESTRICTED}, got


def test_the_refusal_row_is_written_through_the_code_helper():
    src = worker_source()
    i = src.index("async def _exec_mass_invite")
    j = src.index("\nasync def ", i + 1)
    assert "invite_kind_code(_msg, inv.FAIL_LABELS)" in src[i:j]
    assert op_worker._outcomes is oc
