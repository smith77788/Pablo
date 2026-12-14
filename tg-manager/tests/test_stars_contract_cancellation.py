"""Contract cancellation must never choose a different provider charge."""
import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import asyncpg
import pytest

from bot.callbacks import SubCb
from bot.handlers import subscription as sh
from tests.test_subscription_stars_and_ton_rate import _Callback

DSN = os.getenv("INFRAGRAM_TEST_DSN")
UID = 9949001


def callback(uid=UID, chat_type="private", result=True):
    cb = _Callback()
    cb.from_user = SimpleNamespace(id=uid, is_bot=False)
    cb.message = Mock(spec=sh.Message, chat=SimpleNamespace(id=uid, type=chat_type),
                      business_connection_id=None)
    cb.message.edits = []
    async def edit(text, **kw):
        cb.message.edits.append((text, kw))
    cb.message.edit_text = edit
    cb.bot = SimpleNamespace(edit_user_star_subscription=AsyncMock(return_value=result))
    return cb


async def test_old_button_never_issues_provider_command_on_read_failure():
    cb = callback()
    db = SimpleNamespace(fetch=AsyncMock(side_effect=OSError("fixture unavailable")),
                         fetchrow=AsyncMock(side_effect=OSError("fixture unavailable")))
    await sh.cb_stars_cancel(cb, db)
    cb.bot.edit_user_star_subscription.assert_not_awaited()
    assert "Не удалось" in cb.message.edits[-1][0]


@pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")
async def test_owner_selection_and_concurrent_duplicate_are_charge_exact():
    async with asyncpg.create_pool(DSN) as db:
        await db.execute("DELETE FROM payments WHERE user_id IN ($1,$2)", UID, UID + 1)
        try:
            async def add(uid, key):
                return await db.fetchval("""
                    INSERT INTO payments (user_id, plan, period_months, currency, amount_crypto,
                           amount_usd, wallet_address, reference, tier, status, tx_hash, confirmed_at)
                    VALUES ($1,'paid',1,'XTR',777,15,$2,$3,'start','confirmed',$3,now())
                    RETURNING id""", uid, sh.STARS_SUB_WALLET, key)

            first = await add(UID, "fixture-stars-contract-first")
            latest = await add(UID, "fixture-stars-contract-latest")
            foreign = await add(UID + 1, "fixture-stars-contract-foreign")
            legacy = callback()
            await sh.cb_stars_cancel(legacy, db)
            legacy.bot.edit_user_star_subscription.assert_not_awaited()
            buttons = {
                SubCb.unpack(b.callback_data).plan for row in legacy.message.edits[-1][1]["reply_markup"].inline_keyboard
                for b in row if SubCb.unpack(b.callback_data).action == "stars_cancel_id"
            }
            keys = {first: "fixture-stars-contract-first", latest: "fixture-stars-contract-latest",
                    foreign: "fixture-stars-contract-foreign"}
            assert buttons == {sh._stars_contract_token(cid, keys[cid]) for cid in (first, latest)}

            async def exact(cb, cid):
                await sh.cb_stars_cancel_id(cb, SubCb(action="stars_cancel_id", plan=sh._stars_contract_token(cid, keys[cid])), db)

            no_access = [callback(chat_type="group"), callback(), callback(result=False)]
            await asyncio.gather(exact(no_access[0], first), exact(no_access[1], foreign), exact(no_access[2], latest))
            for cb in no_access[:2]:
                cb.bot.edit_user_star_subscription.assert_not_awaited()
            assert "Не удалось" in no_access[2].message.edits[-1][0]

            one, two = callback(), callback()
            await asyncio.gather(exact(one, first), exact(two, first))
            calls = sum((cb.bot.edit_user_star_subscription.await_args_list for cb in (one, two)), [])
            assert len(calls) == 1 and calls[0].kwargs == {
                "user_id": UID, "telegram_payment_charge_id": "fixture-stars-contract-first", "is_canceled": True}
            flags = await db.fetch(
                "SELECT id, recurring_canceled_at IS NOT NULL FROM payments WHERE id=ANY($1::int[]) ORDER BY id",
                [first, latest, foreign])
            assert [tuple(row) for row in flags] == [(first, True), (latest, False), (foreign, False)]
            all_text = " ".join(edit[0] for cb in (one, two) for edit in cb.message.edits)
            assert "по выбранной подписке" in all_text
            assert "больше звёзды списываться не будут" not in all_text
        finally:
            await db.execute("DELETE FROM payments WHERE user_id IN ($1,$2)", UID, UID + 1)


@pytest.mark.parametrize("failure", ["provider_exception", "provider_timeout", "local_write", "commit"])
async def test_ambiguous_failure_never_emits_a_success(failure, caplog):
    from contextlib import asynccontextmanager

    cb = callback()
    if failure == "provider_exception":
        cb.bot.edit_user_star_subscription.side_effect = OSError("mock provider error includes synthetic-charge")
    if failure == "provider_timeout":
        cb.bot.edit_user_star_subscription.side_effect = asyncio.TimeoutError("mock timeout")
    db = SimpleNamespace(fetch=AsyncMock(return_value=[]))

    @asynccontextmanager
    async def transaction():
        yield
        if failure == "commit":
            raise OSError("mock commit failure")

    @asynccontextmanager
    async def acquire(**kw):
        assert kw["timeout"] == 5
        yield SimpleNamespace(
            transaction=transaction, execute=AsyncMock(),
            fetchval=AsyncMock(side_effect=["synthetic-charge", None if failure == "local_write" else 2]),
        )

    db.acquire = acquire
    await sh.cb_stars_cancel_id(cb, SubCb(action="stars_cancel_id", plan=sh._stars_contract_token(2, "synthetic-charge")), db)
    cb.bot.edit_user_star_subscription.assert_awaited_once()
    message = cb.message.edits[-1][0]
    assert "Не удалось подтвердить отключение" in message
    assert "по выбранной подписке отключено" not in message
    assert "synthetic-charge" not in caplog.text


@pytest.mark.parametrize("uid, chat_id, business", [(1, 2, None), (1, 1, "fixture-business")])
async def test_private_owner_context_is_exact(uid, chat_id, business):
    cb = callback(uid)
    cb.message.chat.id = chat_id
    cb.message.business_connection_id = business
    await sh.cb_stars_cancel_id(cb, SubCb(action="stars_cancel_id", plan=sh._stars_contract_token(2, "synthetic-charge")), None)
    cb.bot.edit_user_star_subscription.assert_not_awaited()
    assert cb.answers and not cb.message.edits


@pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")
async def test_stale_control_cannot_cancel_recreated_payment_at_same_id():
    uid = UID + 10
    async with asyncpg.create_pool(DSN) as db:
        await db.execute("DELETE FROM payments WHERE user_id=$1", uid)
        try:
            async def insert(reference, charge, cid=None):
                return await db.fetchval("""
                    INSERT INTO payments (user_id, plan, period_months, currency, amount_crypto,
                           amount_usd, wallet_address, reference, tier, status, tx_hash, confirmed_at, id)
                    VALUES ($1,'paid',1,'XTR',777,15,$2,$3,'start','confirmed',$4,now(),
                            COALESCE($5, nextval('payments_id_seq')::int))
                    RETURNING id""", uid, sh.STARS_SUB_WALLET, reference, charge, cid)

            cid = await insert("fixture-restore-first", "fixture-restore-original-charge")
            view = callback(uid)
            await sh.cb_stars_cancel(view, db)
            data = view.message.edits[-1][1]["reply_markup"].inline_keyboard[0][0].callback_data
            assert len(data.encode()) <= 64 and "fixture-restore-original-charge" not in data

            await db.execute("DELETE FROM payments WHERE id=$1 AND user_id=$2", cid, uid)
            assert await insert("fixture-restore-second", "fixture-restore-replacement-charge", cid) == cid
            cb = callback(uid)
            await sh.cb_stars_cancel_id(cb, SubCb.unpack(data), db)
            cb.bot.edit_user_star_subscription.assert_not_awaited()
            assert await db.fetchval("SELECT recurring_canceled_at FROM payments WHERE id=$1", cid) is None
            assert "больше не доступна" in cb.message.edits[-1][0]
        finally:
            await db.execute("DELETE FROM payments WHERE user_id=$1", uid)


def test_maximum_id_contract_callback_fits_telegram_limit():
    data = SubCb(action="stars_cancel_id", plan=sh._stars_contract_token(2_147_483_647, "x" * 512)).pack()
    assert len(data.encode()) <= 64
