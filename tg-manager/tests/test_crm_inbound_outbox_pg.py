"""Run only against a disposable PG cluster with the fixture and unnumbered DDL."""
import asyncio
from datetime import UTC, datetime, timedelta
import os
import unittest

import asyncpg

from services import crm_inbound_outbox as outbox


@unittest.skipUnless(os.getenv("CRM_INBOUND_ALERT_TEST_DSN"), "disposable inbound fixture required")
class CRMInboundOutboxPostgresTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pool = await asyncpg.create_pool(os.environ["CRM_INBOUND_ALERT_TEST_DSN"], min_size=1)
        self.addAsyncCleanup(self.pool.close)
        await self.pool.execute("""
            TRUNCATE notification_settings, tg_accounts, inbox_messages, crm_inbound_alert_outbox;
            INSERT INTO tg_accounts VALUES (11, 1001, TRUE, 'active'),
                (12, 1002, TRUE, 'active'), (13, 1001, TRUE, 'restricted');
        """)
        self.now = datetime(2026, 1, 2, 12, tzinfo=UTC)

    async def setting(self, owner=1001, enabled=True, actor=None):
        return await outbox.set_enabled(
            self.pool, owner_id=owner, authenticated_actor_id=owner if actor is None else actor,
            enabled=enabled,
        )

    async def event(self, msg, owner=1001, account=11):
        async with self.pool.acquire() as conn, conn.transaction():
            await conn.execute(
                """INSERT INTO inbox_messages(owner_id,account_id,peer_user_id,msg_id,text_enc)
                   VALUES ($1,$2,101,$3,'fixture payload not usable by alerts')
                   ON CONFLICT (account_id, peer_user_id, msg_id) DO NOTHING""",
                owner, account, msg,
            )
            return await outbox.enqueue(
                conn, owner_id=owner, account_id=account, peer_user_id=101,
                msg_id=msg, now=self.now,
            )

    async def test_explicit_opt_in_exact_owner_and_saturated_batch(self):
        self.assertFalse(await self.setting(actor=1002))
        self.assertFalse(await self.event(1))
        self.assertTrue(await self.setting())
        self.assertFalse(await self.event(1))  # A disabled event cannot be revived on replay.
        self.assertFalse(await self.event(2, owner=1001, account=12))
        self.assertFalse(await self.event(3, owner=1001, account=13))
        for i in range(4, 110):
            self.assertTrue(await self.event(i))
        self.assertEqual(await self.pool.fetchval(
            "SELECT pending_count FROM crm_inbound_alert_outbox WHERE owner_id=1001",
        ), 100)
        self.assertIsNone(await outbox.claim_due(self.pool, now=self.now))
        ready = self.now + outbox.BATCH_DELAY
        first, second = await asyncio.gather(*(
            outbox.claim_due(self.pool, now=ready) for _ in range(2)
        ))
        claim = first or second
        self.assertTrue(first is None or second is None)
        self.assertEqual((claim.owner_id, claim.count), (1001, 100))
        a, b = await asyncio.gather(*(
            outbox.authorize_claim(self.pool, claim, now=ready) for _ in range(2)
        ))
        self.assertEqual(sorted([a, b]), [False, True])
        self.assertTrue(await outbox.finish(self.pool, claim, outcome="delivered", now=ready))
        await self.pool.expire_connections()
        self.assertFalse(await self.event(4))  # Durable across connection loss after finish.
        self.assertIsNone(await outbox.claim_due(self.pool, now=ready + outbox.MIN_GAP))

    async def test_rollback_prevents_queue_and_message_divergence(self):
        await self.setting()
        class Abort(Exception):
            pass
        with self.assertRaises(Abort):
            async with self.pool.acquire() as conn, conn.transaction():
                await conn.execute(
                    "INSERT INTO inbox_messages(owner_id,account_id,peer_user_id,msg_id) "
                    "VALUES (1001,11,101,1)",
                )
                self.assertTrue(await outbox.enqueue(
                    conn, owner_id=1001, account_id=11, peer_user_id=101, msg_id=1, now=self.now,
                ))
                raise Abort
        self.assertEqual(await self.pool.fetchval("SELECT count(*) FROM inbox_messages"), 0)
        self.assertEqual(await self.pool.fetchval("SELECT count(*) FROM crm_inbound_alert_outbox"), 0)

    async def test_late_quiet_then_revocation_invalidates_claim(self):
        await self.setting()
        await self.event(1)
        ready = self.now + outbox.BATCH_DELAY
        claim = await outbox.claim_due(self.pool, now=ready)
        await self.pool.execute("""
            UPDATE notification_settings SET quiet_enabled=true, quiet_start=12,
                quiet_end=13, tz='UTC' WHERE user_id=1001
        """)
        self.assertFalse(await outbox.authorize_claim(self.pool, claim, now=ready))
        await outbox.finish(self.pool, claim, outcome="not_sent", now=ready)
        self.assertIsNone(await outbox.claim_due(self.pool, now=ready + outbox.MIN_GAP))
        resumed = await outbox.claim_due(self.pool, now=self.now + timedelta(hours=1, minutes=1))
        self.assertIsNotNone(resumed)
        self.assertTrue(await self.setting(enabled=False))
        self.assertFalse(await outbox.authorize_claim(
            self.pool, resumed, now=self.now + timedelta(hours=1, minutes=1),
        ))
        self.assertFalse(await outbox.finish(self.pool, resumed, outcome="not_sent", now=ready))
        self.assertTrue(await self.setting())
        self.assertFalse(await self.event(1))

    async def test_digest_unknown_and_owner_preferences(self):
        await self.setting()
        await self.setting(owner=1002)
        await self.pool.execute("""
            UPDATE notification_settings SET digest_only=true, digest_hour=13, tz='UTC'
            WHERE user_id=1001;
            UPDATE notification_settings SET leads=false WHERE user_id=1002;
        """)
        self.assertTrue(await self.event(1))
        self.assertFalse(await self.event(1, owner=1002, account=12))
        self.assertIsNone(await outbox.claim_due(self.pool, now=self.now + outbox.BATCH_DELAY))
        at_digest = self.now + timedelta(hours=1)
        claim = await outbox.claim_due(self.pool, now=at_digest)
        self.assertTrue(await outbox.authorize_claim(self.pool, claim, now=at_digest))
        self.assertTrue(await outbox.finish(self.pool, claim, outcome="unknown", now=at_digest))
        self.assertIsNone(await outbox.claim_due(self.pool, now=at_digest + outbox.MIN_GAP))

    async def test_crashed_authorized_worker_does_not_replay_old_batch(self):
        await self.setting()
        await self.event(1)
        ready = self.now + outbox.BATCH_DELAY
        old = await outbox.claim_due(self.pool, now=ready)
        self.assertFalse(await outbox.finish(self.pool, old, outcome="delivered", now=ready))
        self.assertTrue(await outbox.authorize_claim(self.pool, old, now=ready))
        await self.event(2)
        later = ready + outbox.MIN_GAP
        current = await outbox.claim_due(self.pool, now=later)
        self.assertIsNotNone(current)
        self.assertNotEqual(current.token, old.token)
        self.assertEqual(current.count, 1)
        self.assertFalse(await outbox.authorize_claim(self.pool, old, now=later))
        self.assertFalse(await outbox.finish(self.pool, old, outcome="not_sent", now=later))

    async def test_settings_are_read_only_exact_and_keep_legacy_preferences(self):
        target = dict(owner_id=1001, authenticated_actor_id=1001)
        self.assertIsNone(await outbox.get_setting(
            self.pool, owner_id=1001, authenticated_actor_id=1002,
        ))
        self.assertEqual(await outbox.get_setting(self.pool, **target),
                         outbox.AlertSetting(False, False, "batched", False))
        self.assertEqual(await self.pool.fetchval("SELECT count(*) FROM notification_settings"), 0)

        await self.pool.execute("""
            INSERT INTO notification_settings
              (user_id, leads, quiet_enabled, quiet_start, quiet_end, digest_only, digest_hour, tz)
            VALUES (1001, false, true, 22, 6, true, 16, 'UTC')
        """)
        original = await self.pool.fetchrow("""
            SELECT leads, quiet_enabled, quiet_start, quiet_end, digest_only, digest_hour, tz
            FROM notification_settings WHERE user_id=1001
        """)
        self.assertTrue(await self.setting())
        self.assertEqual(await outbox.get_setting(self.pool, **target),
                         outbox.AlertSetting(True, False, "digest", True))
        await self.pool.execute("UPDATE notification_settings SET leads=true WHERE user_id=1001")
        self.assertEqual(await outbox.get_setting(self.pool, **target),
                         outbox.AlertSetting(True, True, "digest", True))
        await self.pool.execute("UPDATE notification_settings SET leads=false WHERE user_id=1001")
        self.assertTrue(await self.setting(enabled=False))
        self.assertEqual(await outbox.get_setting(self.pool, **target),
                         outbox.AlertSetting(False, False, "digest", True))
        self.assertEqual(await self.pool.fetchrow("""
            SELECT leads, quiet_enabled, quiet_start, quiet_end, digest_only, digest_hour, tz
            FROM notification_settings WHERE user_id=1001
        """), original)
