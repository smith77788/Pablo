"""Напоминание CRM из карточки клиента приходит владельцу сообщением в срок.

Раньше `contact_crm.next_reminder_at` видел только экран: сообщения в срок не
отправлял никто (services/crm_reminders.py).
"""
from __future__ import annotations

import asyncio
import os
import pathlib
import uuid

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 993_918


def test_text_escapes_what_people_typed():
    from services import crm_reminders as cr
    text = cr.reminder_text({"first_name": "<b>Анна</b>", "next_reminder_text": "Счёт & договор",
                             "stage": "proposal"})
    assert "&lt;b&gt;Анна&lt;/b&gt;" in text and "Счёт &amp; договор" in text
    assert "Этап: Предложение" in text
    assert cr.reminder_text({"username": "ivan"}).endswith("@ivan")


def test_claim_is_atomic_and_rearms_on_reschedule():
    from services import crm_reminders as cr
    sql = cr._CLAIM_SQL
    assert "FOR UPDATE SKIP LOCKED" in sql, "два процесса пришлют одно напоминание дважды"
    assert "reminder_sent_at < cc.next_reminder_at" in sql, "перенос напоминания его не взводит"
    assert "uc.owner_id = cc.owner_id" in sql
    assert "INTERVAL '2 days'" in sql, "после простоя придёт пачка старых напоминаний"


class _Pool:
    def __init__(self, rows):
        self.rows = rows
        self.executed = []

    async def fetch(self, q, *a):
        # Обход забирает и напоминания по простым сделкам (crm_deals): пул,
        # который на любой запрос отдаёт одни и те же строки карточек,
        # отправил бы их дважды и проверял бы не то.
        return [] if "crm_deals" in q else self.rows

    async def execute(self, q, *a):
        self.executed.append((q, a))
        return "UPDATE 1"


def test_refused_queue_unmarks_for_retry(monkeypatch):
    from services import crm_reminders as cr
    from services import notify_outbox

    got = []

    async def enqueue(pool, uid, pref, text, markup=None, **kw):
        got.append((uid, pref))
        return uid == 1

    monkeypatch.setattr(notify_outbox, "enqueue", enqueue)
    monkeypatch.setattr(cr, "_markup", lambda cid, rid=0: None)
    pool = _Pool([{"id": 10, "owner_id": 1, "contact_id": uuid.uuid4(), "first_name": "А"},
                  {"id": 11, "owner_id": 2, "contact_id": uuid.uuid4(), "first_name": "Б"}])
    assert asyncio.run(cr.deliver_due(pool)) == 1
    assert got == [(1, "lead_reminder"), (2, "lead_reminder")]
    assert pool.executed and pool.executed[0][1] == (11,), "непринятое напоминание потеряно"


def test_loop_is_started():
    src = (ROOT / "main.py").read_text(encoding="utf-8")
    assert '_resilient("crm_reminders", _crm_reminders.run, pool, bot)' in src


def test_migration_is_locked():
    assert "schema_v443_crm_reminder_sent.sql" in (ROOT / "schema_checksums.txt").read_text()


_LOOP = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


@pytest.fixture(scope="module")
def pool():
    if not DSN:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    import asyncpg

    async def _mk():
        return await asyncpg.create_pool(DSN, min_size=1, max_size=2)
    try:
        p = _run(_mk())
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    _run(p.execute("DELETE FROM unified_contacts WHERE owner_id=$1", OWNER))
    yield p
    _run(p.execute("DELETE FROM unified_contacts WHERE owner_id=$1", OWNER))
    _run(p.close())


def test_due_reminder_is_sent_once_on_postgres(pool, monkeypatch):
    from services import crm_reminders as cr
    from services import notify_outbox

    sent = []

    async def enqueue(_pool, uid, pref, text, markup=None, **kw):
        if uid == OWNER:
            sent.append(text)
        return True

    monkeypatch.setattr(notify_outbox, "enqueue", enqueue)
    monkeypatch.setattr(cr, "_markup", lambda cid, rid=0: None)
    cid = _run(pool.fetchval(
        "INSERT INTO unified_contacts (owner_id, telegram_user_id, first_name) "
        "VALUES ($1, 7700000101, 'Анна') RETURNING id", OWNER))
    _run(pool.execute(
        "INSERT INTO contact_crm (owner_id, contact_id, stage, next_reminder_at, next_reminder_text) "
        "VALUES ($1, $2, 'proposal', NOW() - interval '5 minutes', 'Отправить счёт')", OWNER, cid))
    _run(cr.deliver_due(pool))
    _run(cr.deliver_due(pool))
    assert len([t for t in sent if "Анна" in t]) == 1, "напоминание не пришло или пришло дважды"
    _run(pool.execute(
        "UPDATE contact_crm SET next_reminder_at = NOW() + interval '1 hour' WHERE contact_id=$1", cid))
    _run(cr.deliver_due(pool))
    assert len([t for t in sent if "Анна" in t]) == 1, "будущее напоминание пришло раньше срока"
