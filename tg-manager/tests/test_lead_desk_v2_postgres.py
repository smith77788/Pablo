"""Менеджер ведёт диалог, свои шаблоны, сводка с кнопками — на живой базе.

Регрессии второй версии «новых пользователей»:
* ответ человека менеджеру доходил владельцу только счётчиком — теперь лид
  помечен «ответил», CRM сдвинута с «Лид» на «Контакт», владельцу — текст
  ответа с кнопками, а карточка показывает переписку;
* назначенный менеджер слушает входящие (listener_enabled) и выпадает из
  «всех аккаунтов» мини-аппа;
* свои шаблоны и состав сводки — строго в рамках владельца;
* напоминание «через 3 дня» не удаляется после первого сбоя доставки.
"""
from __future__ import annotations

import asyncio
import os

import pytest

from services import lead_desk as ld

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 994031
STRANGER = 994032
BOT_ID = 9940310001
UID = 7700223344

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
        "DELETE FROM lead_templates WHERE owner_id = ANY($1::bigint[])",
        "DELETE FROM lead_batches WHERE owner_id = ANY($1::bigint[])",
    ):
        await p.execute(q, [OWNER, STRANGER])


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


IDENT = {"id": UID, "username": "reply_user", "first_name": "Ответ", "last_name": "",
         "language_code": "ru", "is_premium": False}


def _account(pool, owner, phone):
    return _run(pool.fetchval(
        "INSERT INTO tg_accounts (owner_id, phone, session_str) VALUES ($1, $2, 's') "
        "ON CONFLICT (owner_id, phone) DO UPDATE SET session_str = 's' RETURNING id",
        owner, phone))


def test_manager_listens_and_leaves_all_accounts(pool):
    from services.mini_app_api import alive_accounts

    first = _account(pool, OWNER, "+10000000301")
    mgr = _account(pool, OWNER, "+10000000302")
    assert _run(ld.set_manager(pool, OWNER, first))
    assert _run(ld.set_manager(pool, OWNER, mgr))
    flags = dict(_run(pool.fetch(
        "SELECT id, listener_enabled FROM tg_accounts WHERE owner_id=$1", OWNER)))
    # Новый менеджер слушает ответы, прежний вернулся в обычную работу.
    assert flags[mgr] is True and flags[first] is False
    everyone = _run(alive_accounts(pool, OWNER))
    assert mgr not in everyone and first in everyone
    # Явный выбор владельца — его право.
    assert _run(alive_accounts(pool, OWNER, [mgr])) == [mgr]


def test_reply_to_manager_reaches_owner_moves_crm_and_shows_in_dialog(pool, monkeypatch):
    from database import db

    mgr = _account(pool, OWNER, "+10000000302")
    _run(ld.set_manager(pool, OWNER, mgr))
    lid = _run(ld.record_lead(pool, OWNER, IDENT, kind="start", bot_id=BOT_ID))
    lead = _run(ld.get_lead(pool, OWNER, lid))
    _run(ld.to_crm(pool, OWNER, lead))
    _run(ld.log_action(pool, OWNER, lid, "message", via="mgr", detail="Здравствуйте!",
                       status="messaged"))
    sent = []

    async def notify(pool_, bot, uid, pref, text, reply_markup=None, **kw):
        sent.append((uid, pref, text, reply_markup))
        return True

    monkeypatch.setattr(db, "notify_if_enabled", notify)
    peer = {"peer_user_id": UID, "peer_username": "reply_user", "peer_name": "Ответ"}
    # Чужой аккаунт (не менеджер) — не ответ лида.
    other = _account(pool, OWNER, "+10000000303")
    assert not _run(ld.on_manager_inbound(pool, None, OWNER, other, peer, "привет"))
    # Человек, который не лид, — тоже нет.
    assert not _run(ld.on_manager_inbound(pool, None, OWNER, mgr,
                                          dict(peer, peer_user_id=1), "кто вы?"))
    assert _run(ld.on_manager_inbound(pool, None, OWNER, mgr, peer, "Да, <интересно>"))
    lead = _run(ld.get_lead(pool, OWNER, lid))
    assert lead["status"] == "replied" and lead["replies"] == 1
    stage = _run(pool.fetchval("SELECT stage FROM contact_crm WHERE owner_id=$1", OWNER))
    assert stage == "contact"
    (uid, pref, text, markup), = sent
    assert uid == OWNER and pref == "lead_reply"
    assert "&lt;интересно&gt;" in text and "Контакт" in text
    actions = [b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data]
    assert f"lead:wm:{lid}:" in actions
    talk = _run(ld.dialog(pool, OWNER, lid))
    assert [(t["action"], t["detail"]) for t in talk] == [
        ("message", "Здравствуйте!"), ("reply", "Да, <интересно>")]
    assert "← Человек: Да, &lt;интересно&gt;" in ld.dialog_text(talk)


def test_templates_are_owner_scoped_and_capped(pool):
    res = _run(ld.add_template(pool, OWNER, "Скидка 10% для вас", "Скидка"))
    assert res["ok"]
    key = f"t{res['id']}"
    assert _run(ld.get_template(pool, OWNER, key))["body"] == "Скидка 10% для вас"
    assert _run(ld.get_template(pool, STRANGER, key)) is None
    assert not _run(ld.delete_template(pool, STRANGER, res["id"]))
    keys = [t["key"] for t in _run(ld.list_templates(pool, OWNER))]
    assert keys[0] == key and "d0" in keys
    for i in range(ld.TEMPLATES_MAX - 1):
        assert _run(ld.add_template(pool, OWNER, f"текст {i}"))["ok"]
    assert not _run(ld.add_template(pool, OWNER, "лишний"))["ok"]
    assert _run(ld.delete_template(pool, OWNER, res["id"]))


def test_batch_lists_only_own_leads_in_order(pool):
    a = _run(ld.record_lead(pool, OWNER, IDENT, kind="start", bot_id=BOT_ID))
    b = _run(ld.record_lead(pool, OWNER, dict(IDENT, id=UID + 1, username="b_user"),
                            kind="start", bot_id=BOT_ID))
    bid = _run(ld.save_batch(pool, OWNER, [b, a]))
    assert [x["id"] for x in _run(ld.batch_leads(pool, OWNER, bid))] == [b, a]
    assert _run(ld.batch_leads(pool, STRANGER, bid)) == []
    assert _run(ld.save_batch(pool, OWNER, [a])) is None  # один человек — не сводка


def test_scheduled_reminder_survives_a_failed_delivery(pool):
    from unittest.mock import AsyncMock

    from services import notify_outbox

    assert _run(notify_outbox.enqueue(pool, OWNER, "lead_reminder", "⏰ связаться",
                                      delay_s=3 * 86400))
    # Срок наступил: строку поставили три дня назад.
    _run(pool.execute(
        "UPDATE notification_outbox SET created_at = now() - interval '3 days', "
        "due_at = now(), next_attempt_at = now() WHERE user_id = $1", OWNER))

    class Down(Exception):
        pass

    bot = AsyncMock()
    bot.send_message.side_effect = Down("network down")
    _run(notify_outbox.deliver_once(pool, bot))
    left = _run(pool.fetchval("SELECT count(*) FROM notification_outbox WHERE user_id=$1",
                              OWNER))
    assert left == 1, "напоминание удалено после одного сбоя"


@pytest.mark.parametrize("revocation", ["reassigned", "inactive"])
def test_stale_manager_binding_never_records_message_or_notifies_previous_owner(pool, monkeypatch, revocation):
    from database import db

    owner = OWNER
    mgr = _account(pool, owner, "+10000000391" if revocation == "reassigned" else "+10000000392")
    assert _run(ld.set_manager(pool, owner, mgr))
    uid = UID + (11 if revocation == "reassigned" else 12)
    lid = _run(ld.record_lead(pool, owner, dict(IDENT, id=uid), kind="start", bot_id=BOT_ID))
    if revocation == "reassigned":
        _run(pool.execute("UPDATE tg_accounts SET owner_id=$1 WHERE id=$2", STRANGER, mgr))
    else:
        _run(pool.execute("UPDATE tg_accounts SET is_active=FALSE WHERE id=$1", mgr))

    delivered = []

    async def notify(*args, **kwargs):
        delivered.append(args)
        return True

    monkeypatch.setattr(db, "notify_if_enabled", notify)
    before = _run(ld.get_lead(pool, owner, lid))
    assert not _run(ld.on_manager_inbound(pool, None, owner, mgr, {"peer_user_id": uid}, "synthetic"))
    after = _run(ld.get_lead(pool, owner, lid))
    assert not delivered
    assert after["replies"] == before["replies"]
    assert after["status"] == before["status"]
    assert _run(ld.dialog(pool, owner, lid)) == []


def test_manager_revoked_after_admission_is_not_notified(pool, monkeypatch):
    from database import db

    mgr = _account(pool, OWNER, "+10000000393")
    assert _run(ld.set_manager(pool, OWNER, mgr))
    uid = UID + 13
    lid = _run(ld.record_lead(pool, OWNER, dict(IDENT, id=uid), kind="start", bot_id=BOT_ID))
    persist = ld.log_action

    async def revoke_after_admission(*args, **kwargs):
        await persist(*args, **kwargs)
        await pool.execute("UPDATE tg_accounts SET owner_id=$1 WHERE id=$2", STRANGER, mgr)

    delivered = []

    async def notify(*args, **kwargs):
        delivered.append(args)
        return True

    monkeypatch.setattr(ld, "log_action", revoke_after_admission)
    monkeypatch.setattr(db, "notify_if_enabled", notify)
    assert _run(ld.on_manager_inbound(pool, None, OWNER, mgr, {"peer_user_id": uid}, "synthetic"))
    assert _run(ld.get_lead(pool, OWNER, lid))["replies"] == 1  # classified before revocation
    assert not delivered


def test_manager_reply_waiting_for_owner_transfer_uses_committed_owner(pool, monkeypatch):
    from database import db

    mgr = _account(pool, OWNER, "+10000000394")
    assert _run(ld.set_manager(pool, OWNER, mgr))
    uid = UID + 14
    lid = _run(ld.record_lead(pool, OWNER, dict(IDENT, id=uid), kind="start", bot_id=BOT_ID))
    delivered = []

    async def notify(*args, **kwargs):
        delivered.append(args)
        return True

    monkeypatch.setattr(db, "notify_if_enabled", notify)

    async def race():
        async with pool.acquire() as transfer, pool.acquire() as ingress:
            async with transfer.transaction():
                await transfer.execute("UPDATE tg_accounts SET owner_id=$1 WHERE id=$2", STRANGER, mgr)
                task = asyncio.create_task(ld.on_manager_inbound(
                    ingress, None, OWNER, mgr, {"peer_user_id": uid}, "synthetic"))
                try:
                    deadline = asyncio.get_running_loop().time() + 2
                    while not task.done():
                        blocked = await transfer.fetchval(
                            "SELECT $1::int = ANY(pg_blocking_pids($2))",
                            transfer.get_server_pid(), ingress.get_server_pid())
                        if blocked:
                            break
                        assert asyncio.get_running_loop().time() < deadline, "ingress did not reach admission"
                        await asyncio.sleep(0.01)
                    assert not task.done(), "lead ingress accepted the old owner while transfer was pending"
                except BaseException:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    raise
            return await asyncio.wait_for(task, 2)

    assert not _run(race())
    assert not delivered
    assert _run(ld.get_lead(pool, OWNER, lid))["replies"] == 0
