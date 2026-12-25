"""Gift claims cannot be reassigned, cross order boundaries or revive closed orders."""
import asyncio
import json

import asyncpg
import pytest
from services import bot_api, sales_contact, sales_desk, sales_gift
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401

ADDRESS = "SYNTHETIC_PRIVATE_DELIVERY_LOCATION"
OWNER = 81001
BUYER = 81002
FIRST = 81003
SECOND = 81004


async def seed(pool, *, key="gift", bot=7, claim_bot=7, status="new",
               recipient=None, expired=False, contact=None, bot_owner=OWNER, active=True):
    await pool.execute("INSERT INTO managed_bots(token,bot_id,added_by,is_active) VALUES($1,$2,$3,$4) "
                       "ON CONFLICT(bot_id) DO NOTHING", f"synthetic-bot-{bot}", bot, bot_owner, active)
    oid = await pool.fetchval(
        "INSERT INTO bot_sales_orders(owner_id,bot_id,customer_chat_id,status,contact) "
        "VALUES($1,$2,$3,$4,$5::jsonb) RETURNING id",
        OWNER, bot, BUYER, status, json.dumps(contact or {}))
    await pool.execute(
        "INSERT INTO sales_gift_claims(token,order_id,bot_id,recipient_id,claimed_at,created_at) "
        "VALUES($1,$2,$3,$4,CASE WHEN $4::bigint IS NOT NULL THEN now() END,"
        "now()-make_interval(days => $5))", key, oid, claim_bot, recipient, 15 if expired else 0)
    return oid


@pytest.mark.asyncio
async def test_first_recipient_cannot_be_replaced(migrated_local_dsn):
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        await seed(pool)
        assert await sales_gift.claim(pool, 7, FIRST, "gift_gift") == sales_gift.RECIPIENT_HELLO
        assert await sales_gift.claim(pool, 7, SECOND, "gift_gift") != sales_gift.RECIPIENT_HELLO
        assert await sales_gift.claim(pool, 7, FIRST, "gift_gift") == sales_gift.RECIPIENT_HELLO
        assert await pool.fetchval("SELECT recipient_id FROM sales_gift_claims WHERE token='gift'") == FIRST


@pytest.mark.asyncio
async def test_concurrent_claim_has_one_winner(migrated_local_dsn):
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        await seed(pool)
        results = await asyncio.gather(*(sales_gift.claim(pool, 7, uid, "gift_gift") for uid in [FIRST, SECOND]))
        assert results.count(sales_gift.RECIPIENT_HELLO) == 1
        winner = [FIRST, SECOND][results.index(sales_gift.RECIPIENT_HELLO)]
        assert await pool.fetchval("SELECT recipient_id FROM sales_gift_claims WHERE token='gift'") == winner


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["expired", "cancelled", "done", "wrong_bot", "buyer", "existing_address", "owner_changed", "inactive_bot"])
async def test_invalid_context_cannot_capture_address(migrated_local_dsn, monkeypatch, case):
    sent = []
    async def message(*args, **kwargs):
        sent.append(args)
        return True
    monkeypatch.setattr(bot_api, "send_message", message)
    monkeypatch.setattr(sales_contact, "plausible_address", lambda _: True)
    monkeypatch.setattr(sales_desk, "_main_token", lambda: "")
    kwargs = {"recipient": BUYER if case == "buyer" else FIRST}
    if case == "wrong_bot":
        kwargs["bot"] = 8
    elif case == "owner_changed":
        kwargs["bot_owner"] = OWNER + 1
    elif case == "inactive_bot":
        kwargs["active"] = False
    elif case == "expired":
        kwargs["expired"] = True
    elif case in ("cancelled", "done"):
        kwargs["status"] = case
    elif case == "existing_address":
        kwargs["contact"] = {"address": "OWNER_APPROVED_ADDRESS"}
    chat = kwargs["recipient"]
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        oid = await seed(pool, **kwargs)
        assert await sales_gift.claim(pool, 7, chat, "gift_gift") != sales_gift.RECIPIENT_HELLO
        # The known recent but invalid claim consumes a likely private
        # address without writing it or sending it to ordinary sales.
        assert await sales_gift.on_message(pool, None, "synthetic", 7, chat, ADDRESS)
        row = await pool.fetchrow("SELECT contact,status FROM bot_sales_orders WHERE id=$1", oid)
        assert json.loads(row["contact"]) == kwargs.get("contact", {})
        assert row["status"] == kwargs.get("status", "new")
        assert await pool.fetchval("SELECT done_at IS NULL FROM sales_gift_claims WHERE token='gift'")
    assert len(sent) == 1 and sent[0][2] == chat and sent[0][3] == sales_gift._STALE_REPLY
    assert ADDRESS not in repr(sent)


@pytest.mark.asyncio
async def test_double_address_commits_once(migrated_local_dsn, monkeypatch):
    sent = []
    async def message(http, token, uid, text, **kwargs):
        sent.append((uid, text))
        return True
    monkeypatch.setattr(bot_api, "send_message", message)
    monkeypatch.setattr(sales_contact, "plausible_address", lambda _: True)
    monkeypatch.setattr(sales_desk, "_main_token", lambda: "")
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        oid = await seed(pool, recipient=FIRST, contact={"phone":"SYNTHETIC", "_awaiting":"address"})
        results = await asyncio.gather(*(sales_gift.on_message(pool, None, "synthetic", 7, FIRST, ADDRESS)
                                        for _ in range(2)))
        # Both messages are consumed, but only the first is persisted and
        # acknowledged. The duplicate never falls into ordinary sales.
        assert results == [True, True]
        assert len(sent) == 3
        assert sum(uid == BUYER for uid, _ in sent) == 1
        assert sum(uid == FIRST and text == sales_gift._STALE_REPLY for uid, text in sent) == 1
        assert all(ADDRESS not in text for _, text in sent)
        row = await pool.fetchrow("SELECT contact,status FROM bot_sales_orders WHERE id=$1", oid)
        assert json.loads(row["contact"]) == {"address": ADDRESS, "gift_recipient": FIRST, "phone":"SYNTHETIC"}
        assert row["status"] == "confirmed"
        assert await pool.fetchval("SELECT done_at IS NOT NULL FROM sales_gift_claims WHERE token='gift'")


@pytest.mark.asyncio
async def test_ambiguous_claims_do_not_choose_order(migrated_local_dsn, monkeypatch):
    sent = []
    async def message(*args, **kwargs):
        sent.append(args)
        return True
    monkeypatch.setattr(bot_api, "send_message", message)
    monkeypatch.setattr(sales_contact, "plausible_address", lambda _: True)
    monkeypatch.setattr(sales_desk, "_main_token", lambda: "")
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        a = await seed(pool, key="one", recipient=FIRST)
        b = await seed(pool, key="two", recipient=FIRST)
        await sales_gift.on_message(pool, None, "synthetic", 7, FIRST, ADDRESS)
        assert await pool.fetchval("SELECT count(*) FROM bot_sales_orders WHERE id=ANY($1::bigint[]) AND contact ? 'address'", [a,b]) == 0
        assert await pool.fetchval("SELECT count(*) FROM sales_gift_claims WHERE done_at IS NOT NULL") == 0
    assert all(ADDRESS not in repr(x) for x in sent)


@pytest.mark.asyncio
async def test_claim_receipt_failure_rolls_back_private_address(migrated_local_dsn, monkeypatch, caplog):
    sent = []
    async def message(*args, **kwargs):
        sent.append(args)
        return True
    monkeypatch.setattr(bot_api, "send_message", message)
    monkeypatch.setattr(sales_contact, "plausible_address", lambda _: True)
    monkeypatch.setattr(sales_desk, "_main_token", lambda: "")
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        oid = await seed(pool, recipient=FIRST)
        await pool.execute("""
            CREATE FUNCTION reject_gift_receipt() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'SYNTHETIC_PRIVATE_DB_DETAIL'; END $$;
            CREATE TRIGGER reject_gift_receipt BEFORE UPDATE ON sales_gift_claims
            FOR EACH ROW WHEN (NEW.done_at IS NOT NULL) EXECUTE FUNCTION reject_gift_receipt();
        """)
        assert await sales_gift.on_message(pool, None, "synthetic", 7, FIRST, ADDRESS)
        row = await pool.fetchrow("SELECT contact,status FROM bot_sales_orders WHERE id=$1", oid)
        assert json.loads(row["contact"]) == {}
        assert row["status"] == "new"
        assert await pool.fetchval("SELECT done_at IS NULL FROM sales_gift_claims WHERE token='gift'")
    assert len(sent) == 1 and sent[0][2] == FIRST and sent[0][3] == sales_gift._UNKNOWN_REPLY
    assert ADDRESS not in repr(sent)
    assert "SYNTHETIC_PRIVATE_DB_DETAIL" not in caplog.text
    assert ADDRESS not in caplog.text


@pytest.mark.asyncio
async def test_no_context_and_unrelated_text_preserve_normal_route(migrated_local_dsn, monkeypatch):
    monkeypatch.setattr(sales_contact, "plausible_address", lambda text: text == ADDRESS)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        await seed(pool, status="cancelled", recipient=FIRST)
        assert not await sales_gift.on_message(pool, None, "synthetic", 7, FIRST, "ordinary question")
        assert not await sales_gift.on_message(pool, None, "synthetic", 7, SECOND, ADDRESS)
        await pool.execute("UPDATE sales_gift_claims SET claimed_at=now()-interval '25 hours'")
        assert not await sales_gift.on_message(pool, None, "synthetic", 7, FIRST, ADDRESS)


@pytest.mark.asyncio
async def test_uncertain_context_does_not_forward_probable_address(monkeypatch, caplog):
    from contextlib import asynccontextmanager
    monkeypatch.setattr(sales_contact, "plausible_address", lambda text: text == ADDRESS)
    sent = []
    async def message(*args, **kwargs):
        sent.append(args)
        return True
    monkeypatch.setattr(bot_api, "send_message", message)
    class BrokenPool:
        @asynccontextmanager
        async def acquire(self):
            raise RuntimeError("SYNTHETIC_PRIVATE_DB_DETAIL")
            yield
    assert await sales_gift.on_message(BrokenPool(), None, "synthetic", 7, FIRST, ADDRESS)
    assert "SYNTHETIC_PRIVATE_DB_DETAIL" not in caplog.text
    assert len(sent) == 1 and sent[0][2] == FIRST and sent[0][3] == sales_gift._UNKNOWN_REPLY
    assert ADDRESS not in repr(sent)
    with pytest.raises(RuntimeError):
        await sales_gift.on_message(BrokenPool(), None, "synthetic", 7, FIRST, "ordinary question")


@pytest.mark.asyncio
async def test_waiting_delivery_observes_competing_claim_after_bot_lock(migrated_local_dsn, monkeypatch):
    sent = []
    async def message(*args, **kwargs):
        sent.append(args)
        return True
    monkeypatch.setattr(bot_api, "send_message", message)
    monkeypatch.setattr(sales_contact, "plausible_address", lambda _: True)
    monkeypatch.setattr(sales_desk, "_main_token", lambda: "")
    async with (
        asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool,
        asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=1,
                            server_settings={"application_name":"gift_claim_race"}) as claim_pool,
        asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=1,
                            server_settings={"application_name":"gift_delivery_race"}) as delivery_pool,
    ):
        a = await seed(pool, key="one", recipient=FIRST)
        b = await seed(pool, key="two")

        async def waiting(name):
            for _ in range(100):
                if await pool.fetchval("SELECT EXISTS(SELECT 1 FROM pg_stat_activity "
                                       "WHERE application_name=$1 AND wait_event_type='Lock')", name):
                    return
                await asyncio.sleep(.02)
            raise AssertionError(f"{name} did not wait for the common bot lock")

        tasks = []
        try:
            async with pool.acquire() as lock, lock.transaction():
                await lock.fetchval("SELECT bot_id FROM managed_bots WHERE bot_id=7 FOR UPDATE")
                claim = asyncio.create_task(sales_gift.claim(claim_pool, 7, FIRST, "gift_two"))
                tasks.append(claim)
                await waiting("gift_claim_race")
                delivery = asyncio.create_task(sales_gift.on_message(delivery_pool, None, "synthetic", 7, FIRST, ADDRESS))
                tasks.append(delivery)
                await waiting("gift_delivery_race")
            assert await claim == sales_gift.RECIPIENT_HELLO
            assert await delivery
        finally:
            await asyncio.gather(*tasks, return_exceptions=True)
        assert await pool.fetchval("SELECT count(*) FROM bot_sales_orders WHERE id=ANY($1::bigint[]) AND contact ? 'address'", [a,b]) == 0
        assert await pool.fetchval("SELECT count(*) FROM sales_gift_claims WHERE done_at IS NOT NULL") == 0
    assert all(ADDRESS not in repr(x) for x in sent)


@pytest.mark.asyncio
async def test_real_address_heuristic_cannot_silence_ordinary_sales_for_days(migrated_local_dsn, monkeypatch):
    message_text = "Цена 500 грн?"
    assert sales_contact.plausible_address(message_text)
    sent = []
    async def message(*args, **kwargs):
        sent.append(args)
        return True
    monkeypatch.setattr(bot_api, "send_message", message)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        await seed(pool, status="confirmed", recipient=FIRST, contact={"address":"EXISTING_ADDRESS"})
        await pool.execute("UPDATE sales_gift_claims SET done_at=now()")
        assert await sales_gift.on_message(pool, None, "synthetic", 7, FIRST, message_text)
        assert len(sent) == 1 and sent[0][3] == sales_gift._STALE_REPLY
        await pool.execute("UPDATE sales_gift_claims SET done_at=now()-interval '6 minutes'")
        assert not await sales_gift.on_message(pool, None, "synthetic", 7, FIRST, message_text)
        assert len(sent) == 1
