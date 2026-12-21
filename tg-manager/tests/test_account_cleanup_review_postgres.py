"""Expiry cleanup tests with fresh local rows and no Telegram or real credentials."""
import asyncio
import os
from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.parse import urlsplit

import asyncpg
import pytest
from aiogram.types import Chat, Message
from telethon.errors import AuthKeyUnregisteredError, SessionRevokedError

from bot.callbacks import AccCb
from bot.handlers import accounts
from services import account_manager
from services.account_cleanup_review import CleanupReviews, CleanupRow, verified_expiry

OWNER = 911
DSN = os.getenv("INFRAGRAM_TEST_DSN")
TYPED = {"status": "session_expired", "typed_auth_expiry": True}
TEXT_ONLY = {"status": "session_expired", "auth_error": True}


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,typed", [
    (RuntimeError("SESSION_REVOKED"), False),
    (AuthKeyUnregisteredError(None), True),
    (SessionRevokedError(None), True),
])
async def test_provider_receipt_has_typed_provenance_only(monkeypatch, failure, typed):
    sentinel = "not-a-telegram-session-test-fixture"

    class Transport:
        async def connect(self):
            raise failure

        def is_connected(self):
            return False

        async def disconnect(self):
            return None

    monkeypatch.setattr(account_manager, "_make_client", lambda *a, **kw: Transport())
    result = await account_manager.check_account_status_full(sentinel, check_spambot=False)
    assert result["auth_error"] is True  # Existing diagnostic compatibility.
    assert verified_expiry(result) is typed


def test_review_is_one_use_scoped_to_exact_origin_action_and_time():
    now = [511.0]
    store = CleanupReviews(clock=lambda: now[0])
    origin = (1, 2, 2, 4)
    row = CleanupRow(1, 0, "100", "(0,1)")
    old = store.stage(origin, "scan", [row])
    new = store.stage(origin, "scan", [row])
    assert store.take(old, origin, "scan") is None
    assert store.take(new, origin, "purge") is None
    for wrong in [(8, 2, 2, 4), (1, 9, 9, 4), (1, 2, 9, 4), (1, 2, 2, 5)]:
        assert store.take(new, wrong, "scan") is None
    other = CleanupReviews(clock=lambda: now[0])
    assert other.take(new, origin, "scan") is None
    assert store.take(new, origin, "scan").rows == (row,)
    assert store.take(new, origin, "scan") is None
    e = store.stage(origin, "purge", [row])
    now[0] += 180
    assert store.take(e, origin, "purge") is None


def test_group_or_missing_message_cannot_create_an_origin():
    m = Message(message_id=44, date=datetime.now(timezone.utc), chat=Chat(id=OWNER, type="private"))
    cb = SimpleNamespace(message=m, from_user=SimpleNamespace(id=OWNER), bot=SimpleNamespace(id=26))
    assert accounts._cleanup_origin(cb) == (26, OWNER, OWNER, 44)
    cb.from_user.id = OWNER + 1
    assert accounts._cleanup_origin(cb) is None
    cb.message = None
    assert accounts._cleanup_origin(cb) is None


class Callback:
    def __init__(self, origin):
        self.origin = origin
        self.from_user = SimpleNamespace(id=origin[1])
        self.answers = []
        self.views = []
        self.message = SimpleNamespace(edit_text=self.edit_text)

    async def edit_text(self, text, **kwargs):
        self.views.append((text, kwargs))

    async def answer(self, text=None, **kwargs):
        self.answers.append(text)

    def button(self, action):
        for line in self.views[-1][1]["reply_markup"].inline_keyboard:
            for button in line:
                if button.callback_data:
                    cb = AccCb.unpack(button.callback_data)
                    if cb.action == action:
                        return cb
        raise AssertionError(f"missing {action}")


async def _fixtures(pool, monkeypatch):
    assert urlsplit(DSN).hostname in {"127.0.0.1", "localhost", "::1"}
    monkeypatch.setattr(accounts, "_cleanup_reviews", CleanupReviews())
    monkeypatch.setattr(accounts, "_cleanup_origin", lambda c: c.origin)
    await pool.execute("""
        CREATE TEMP TABLE tg_accounts(
            id bigint PRIMARY KEY, owner_id bigint, first_name text, acc_status text DEFAULT 'session_expired',
            health_state_revision bigint DEFAULT 0, session_str text DEFAULT 'synthetic-placeholder',
            added_at timestamptz DEFAULT now(), in_operation boolean DEFAULT FALSE, op_lease_until timestamptz
        );
        CREATE TEMP TABLE operation_audit(
            owner_id bigint, action text, target text CHECK (target <> '16'),
            result text, error_msg text, operation_id bigint
        );
        INSERT INTO tg_accounts(id, owner_id, first_name) VALUES
            (11, 911, 'Fixture A'), (12, 911, 'Fixture B'), (13, 911, 'Fixture C'),
            (14, 911, 'Fixture D'), (15, 912, 'Other workspace'), (16, 911, 'Fixture E');
        UPDATE tg_accounts SET acc_status='active' WHERE id=14;
    """)

    async def synthetic_account(connection, aid, owner):
        row = await connection.fetchrow(
            "SELECT id, session_str FROM tg_accounts WHERE id=$1 AND owner_id=$2", aid, owner
        )
        return dict(row) if row else None

    monkeypatch.setattr(accounts.db, "get_account_for_telethon", synthetic_account)


@pytest.mark.asyncio
@pytest.mark.skipif(not DSN, reason="isolated loopback PostgreSQL required")
async def test_purge_admission_and_row_receipts(monkeypatch):
    async with asyncpg.create_pool(DSN, min_size=1, max_size=1) as pool:
        await _fixtures(pool, monkeypatch)
        probed = []

        async def probe(*args, _acc, **kwargs):
            aid = _acc["id"]
            probed.append(aid)
            if aid == 13:
                # In-flight worker claim after probe read. Same row, fresh lease.
                await pool.execute(
                    "UPDATE tg_accounts SET in_operation=true, op_lease_until=now()+interval '1 minute' WHERE id=13"
                )
            return TEXT_ONLY if aid == 12 else TYPED

        monkeypatch.setattr(accounts, "check_account_status_full", probe)
        c = Callback((26, OWNER, OWNER, 101))
        await accounts.cb_purge_expired_sessions(c, pool)
        confirm = c.button("cleanup_purge_v1")
        assert "до 4" in c.views[-1][0]
        assert probed == []
        for origin in ((26, OWNER+1, OWNER+1, 101), (26, OWNER, OWNER, 102), (26, OWNER, OWNER+1, 101)):
            await accounts.cb_purge_expired_confirm(Callback(origin), confirm, pool)
        different_actor = Callback(c.origin)
        different_actor.from_user.id = OWNER + 1
        await accounts.cb_purge_expired_confirm(different_actor, confirm, pool)
        assert "устарело" in different_actor.answers[-1]
        assert probed == []
        # A newly eligible candidate was not included in the approved receipt.
        await pool.execute("UPDATE tg_accounts SET acc_status='session_expired' WHERE id=14")
        assert await pool.fetchval("SELECT count(*) FROM tg_accounts") == 6
        await asyncio.gather(
            accounts.cb_purge_expired_confirm(c, confirm, pool),
            accounts.cb_purge_expired_confirm(c, confirm, pool),
        )
        assert sorted(probed) == [11, 12, 13, 16]
        assert [r["id"] for r in await pool.fetch("SELECT id FROM tg_accounts ORDER BY id")] == [12, 13, 14, 15, 16]
        assert [r["target"] for r in await pool.fetch("SELECT target FROM operation_audit")] == ["11"]
        text = c.views[-1][0]
        assert "подтверждено: 1" in text and "Пропущено без удаления: 2" in text and "Исход не подтверждён: 1" in text


@pytest.mark.asyncio
@pytest.mark.skipif(not DSN, reason="isolated loopback PostgreSQL required")
async def test_scan_will_not_delete_a_replaced_physical_row(monkeypatch):
    async with asyncpg.create_pool(DSN, min_size=1, max_size=1) as pool:
        await _fixtures(pool, monkeypatch)

        async def probe(*args, _acc, **kwargs):
            return TYPED if _acc["id"] == 11 else TEXT_ONLY

        monkeypatch.setattr(accounts, "check_account_status_full", probe)
        c = Callback((26, OWNER, OWNER, 103))
        await accounts.cb_del_dead_accounts(c, pool)
        confirm = c.button("cleanup_scan_v1")
        assert "1 аккаунтов" in c.views[-1][0]
        async with pool.acquire() as conn, conn.transaction():
            # Synthetic replacement keeps the id and logical revision number.
            await conn.execute("DELETE FROM tg_accounts WHERE id=11")
            await conn.execute("INSERT INTO tg_accounts(id, owner_id, first_name) VALUES (11, 911, 'replacement')")
        await accounts.cb_del_dead_accounts_do(c, confirm, pool)
        assert await pool.fetchval("SELECT first_name FROM tg_accounts WHERE id=11") == "replacement"
        assert await pool.fetchval("SELECT count(*) FROM operation_audit") == 0
        assert "Пропущено без удаления: 1" in c.views[-1][0]


@pytest.mark.asyncio
@pytest.mark.skipif(not DSN, reason="isolated loopback PostgreSQL required")
async def test_deadline_is_checked_after_row_admission(monkeypatch):
    now = [510.0]

    class ClockedConnection(asyncpg.Connection):
        async def fetchval(self, statement, *args, **kwargs):
            value = await super().fetchval(statement, *args, **kwargs)
            if "FOR UPDATE NOWAIT" in statement and value is not None:
                now[0] += 180
            return value

    async with asyncpg.create_pool(DSN, min_size=1, max_size=1, connection_class=ClockedConnection) as pool:
        await _fixtures(pool, monkeypatch)
        monkeypatch.setattr(accounts, "_cleanup_reviews", CleanupReviews(clock=lambda: now[0]))

        async def probe(*args, **kwargs):
            return TYPED

        monkeypatch.setattr(accounts, "check_account_status_full", probe)
        c = Callback((26, OWNER, OWNER, 104))
        await accounts.cb_purge_expired_sessions(c, pool)
        await accounts.cb_purge_expired_confirm(c, c.button("cleanup_purge_v1"), pool)
        assert now[0] == 690
        assert await pool.fetchval("SELECT count(*) FROM tg_accounts") == 6
        assert await pool.fetchval("SELECT count(*) FROM operation_audit") == 0
        assert "Пропущено без удаления: 4" in c.views[-1][0]
