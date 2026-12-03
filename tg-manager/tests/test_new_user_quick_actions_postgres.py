"""Быстрые действия по новому пользователю — на живой базе.

Заглушка пула не проверяет ни типы параметров, ни уникальность, ни скоуп по
владельцу, а здесь всё держится именно на них: лид один на (владелец,
человек), кнопка несёт только id лида и чужой id обязан не находиться,
повторное «В CRM» не заводит вторую сделку, телефон берётся только из ботов
ЭТОГО владельца, менеджером назначается только свой живой аккаунт,
напоминание ложится в очередь уведомлений со сроком в будущем.
"""
from __future__ import annotations

import asyncio
import os

import pytest

from services import lead_desk as ld

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 994021
STRANGER = 994022
BOT_ID = 9940210001
OTHER_BOT = 9940220001
UID = 7700112233

_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


async def _cleanup(p):
    for q in (
        "DELETE FROM user_leads WHERE owner_id = ANY($1::bigint[])",
        "DELETE FROM virtual_managers WHERE owner_id = ANY($1::bigint[])",
        "DELETE FROM contact_crm WHERE owner_id = ANY($1::bigint[])",
        "DELETE FROM unified_contacts WHERE owner_id = ANY($1::bigint[])",
        "DELETE FROM notification_outbox WHERE user_id = ANY($1::bigint[])",
        "DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])",
        "DELETE FROM managed_bots WHERE added_by = ANY($1::bigint[])",
    ):
        try:
            await p.execute(q, [OWNER, STRANGER])
        except Exception:
            pass
    try:
        await p.execute("DELETE FROM contact_opt_out WHERE owner_id = ANY($1::bigint[])",
                        [OWNER, STRANGER])
    except Exception:
        pass


@pytest.fixture(scope="module")
def pool():
    if not DSN:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    import asyncpg

    async def _mk():
        return await asyncpg.create_pool(DSN, min_size=1, max_size=4)

    try:
        p = _run(_mk())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    _run(_cleanup(p))
    yield p
    _run(_cleanup(p))
    _run(p.close())


IDENT = {"id": UID, "username": "lead_user", "first_name": "Лид", "last_name": "",
         "language_code": "ru", "is_premium": False}


def test_one_lead_per_person_and_foreign_id_is_not_found(pool):
    a = _run(ld.record_lead(pool, OWNER, IDENT, kind="start", bot_id=BOT_ID, title="@shop"))
    b = _run(ld.record_lead(pool, OWNER, dict(IDENT, username=""), kind="join",
                            chat_id=-1001, title="Канал"))
    assert a and a == b
    lead = _run(ld.get_lead(pool, OWNER, a))
    assert lead["events"] == 2
    assert lead["username"] == "lead_user"  # пустой ник не затирает известный
    assert lead["source_kind"] == "join"
    assert _run(ld.get_lead(pool, STRANGER, a)) is None


def test_phone_comes_only_from_this_owners_bots(pool):
    _run(pool.execute(
        "INSERT INTO managed_bots (token, bot_id, username, added_by) VALUES "
        "('t-lead-1', $1, 'shopbot', $2), ('t-lead-2', $3, 'alien', $4) "
        "ON CONFLICT DO NOTHING", BOT_ID, OWNER, OTHER_BOT, STRANGER))
    _run(pool.execute(
        "INSERT INTO bot_users (bot_id, user_id, phone) VALUES ($1, $2, '+380671112233') "
        "ON CONFLICT (bot_id, user_id) DO UPDATE SET phone = EXCLUDED.phone",
        OTHER_BOT, UID))
    assert _run(ld.lookup_phone(pool, OWNER, UID)) is None
    _run(pool.execute(
        "INSERT INTO bot_users (bot_id, user_id, phone) VALUES ($1, $2, '+380501234567') "
        "ON CONFLICT (bot_id, user_id) DO UPDATE SET phone = EXCLUDED.phone", BOT_ID, UID))
    assert _run(ld.lookup_phone(pool, OWNER, UID)) == "+380501234567"


def test_crm_is_idempotent_and_stage_moves(pool):
    lid = _run(ld.record_lead(pool, OWNER, IDENT, kind="start", bot_id=BOT_ID))
    lead = _run(ld.get_lead(pool, OWNER, lid))
    first = _run(ld.to_crm(pool, OWNER, lead))
    second = _run(ld.to_crm(pool, OWNER, lead))
    assert first["created"] and not second["created"]
    assert first["contact_id"] == second["contact_id"]
    n = _run(pool.fetchval("SELECT count(*) FROM contact_crm WHERE owner_id=$1", OWNER))
    assert n == 1
    res = _run(ld.set_stage(pool, OWNER, lead, "negotiation"))
    assert res["stage_label"] == "Переговоры"
    assert _run(pool.fetchval("SELECT stage FROM contact_crm WHERE owner_id=$1",
                              OWNER)) == "negotiation"
    assert _run(ld.toggle_favorite(pool, OWNER, lead)) is True
    _run(ld.add_note(pool, OWNER, lead, "любит скидки"))
    _run(ld.log_action(pool, OWNER, lid, "note", detail="x", status="in_crm"))
    assert _run(ld.get_lead(pool, OWNER, lid))["status"] == "in_crm"


def test_reminder_goes_to_the_outbox_in_the_future(pool):
    lid = _run(ld.record_lead(pool, OWNER, IDENT, kind="start", bot_id=BOT_ID))
    lead = _run(ld.get_lead(pool, OWNER, lid))
    res = _run(ld.schedule_reminder(pool, OWNER, lead, "1d"))
    assert res["queued"]
    row = _run(pool.fetchrow(
        "SELECT pref, next_attempt_at > now() + interval '23 hours' AS later "
        "FROM notification_outbox WHERE user_id=$1 ORDER BY id DESC LIMIT 1", OWNER))
    assert row["pref"] == "lead_reminder" and row["later"]


def test_manager_must_be_own_live_account(pool):
    acc = _run(pool.fetchval(
        "INSERT INTO tg_accounts (owner_id, phone, session_str) VALUES ($1, '+10000000001', 's') "
        "RETURNING id", STRANGER))
    assert not _run(ld.set_manager(pool, OWNER, acc))
    own = _run(pool.fetchval(
        "INSERT INTO tg_accounts (owner_id, phone, session_str, username) "
        "VALUES ($1, '+10000000002', 's', 'mgr_acc') RETURNING id", OWNER))
    assert _run(ld.set_manager(pool, OWNER, own))
    assert ld.account_label(_run(ld.get_manager(pool, OWNER))) == "@mgr_acc"


def test_opt_out_and_stats(pool):
    lid = _run(ld.record_lead(pool, OWNER, IDENT, kind="start", bot_id=BOT_ID))
    lead = _run(ld.get_lead(pool, OWNER, lid))
    targets = _run(ld.opt_out(pool, OWNER, lead))
    assert targets
    _run(ld.log_action(pool, OWNER, lid, "message", via="bot", ok=False, detail="blocked"))
    data = _run(ld.stats(pool, OWNER, 7))
    assert data["leads"]["total"] >= 1
    assert any(a["action"] == "message" and a["failed"] == 1 for a in data["actions"])


def test_phone_from_telegram_is_cached_on_the_lead(pool, monkeypatch):
    """Второй /start того же человека не гоняет аккаунт в Telegram снова."""
    from services import account_console

    calls = []

    async def profile(session, acc, uid, **kw):
        calls.append(uid)
        return {"ok": True, "profile": {"phone": "380991112233"}}

    monkeypatch.setattr(account_console, "get_user_profile", profile)
    lid = _run(ld.record_lead(pool, OWNER, IDENT, kind="start", bot_id=BOT_ID))
    _run(pool.execute("UPDATE user_leads SET phone_checked_at = NULL WHERE id=$1", lid))
    # Менеджер назначен в test_manager_must_be_own_live_account; на случай
    # отдельного прогона заведём его здесь.
    acc = _run(pool.fetchval(
        "INSERT INTO tg_accounts (owner_id, phone, session_str) VALUES ($1, '+10000000009', 's') "
        "ON CONFLICT (owner_id, phone) DO UPDATE SET session_str = 's' RETURNING id", OWNER))
    _run(ld.set_manager(pool, OWNER, acc))
    first = _run(ld.live_phone(pool, OWNER, lid, IDENT))
    second = _run(ld.live_phone(pool, OWNER, lid, IDENT))
    assert first == second == ("+380991112233", "found")
    assert calls == [UID]
