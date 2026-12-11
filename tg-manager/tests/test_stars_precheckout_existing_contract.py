"""Pre-charge visibility of local recurring contracts; never issue real payment requests."""
from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import asyncpg
import pytest

from bot.handlers import subscription as sh

DSN = os.getenv("INFRAGRAM_TEST_DSN")
UID = 99_049_134


@pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")
@pytest.mark.parametrize("case", [
    "same_owner_confirmed_origin", "foreign_owner", "cancelled_origin", "renewal_receipt",
    "missing_charge", "missing_confirmation", "pending_origin", "one_time_invoice", "card_invoice",
])
async def test_precheckout_partitions_exact_paid_recurring_origins(case):
    async with asyncpg.create_pool(DSN) as pool:
        try:
            uid = UID + 1 if case == "foreign_owner" else UID
            status = "pending" if case == "pending_origin" else "confirmed"
            charge = None if case in {"pending_origin", "missing_charge"} else "stars-fixture-charge"
            origin = "PAY-FSTA02" if case == "renewal_receipt" else None
            wallet, currency = {
                "one_time_invoice": (sh._STARS_WALLET, sh.STARS_CURRENCY),
                "card_invoice": (sh.CARD_WALLET, "USD"),
            }.get(case, (sh.STARS_SUB_WALLET, sh.STARS_CURRENCY))
            await pool.execute("""
                INSERT INTO payments (user_id,plan,currency,amount_crypto,amount_usd,wallet_address,
                                      reference,status,tx_hash,recurring_of,recurring_canceled_at,confirmed_at)
                VALUES ($1,'paid','XTR',750,15,$2,'PAY-FSTA01',$3,$4,$5,
                        CASE WHEN $6 THEN now() END, CASE WHEN $7 THEN now() END)
            """, uid, sh.STARS_SUB_WALLET, status, charge, origin, case == "cancelled_origin", status == "confirmed" and case != "missing_confirmation")
            await pool.execute("""
                INSERT INTO payments (user_id,plan,currency,amount_crypto,amount_usd,wallet_address,reference)
                VALUES ($1,'paid',$2,750,15,$3,'PAY-FSTA02')
            """, UID, currency, wallet)
            query = SimpleNamespace(
                from_user=SimpleNamespace(id=UID),
                invoice_payload=f"{UID}:paid:1:PAY-FSTA02",
                currency=currency, total_amount=750, answer=AsyncMock())
            await sh.on_stars_pre_checkout(query, pool)
            query.answer.assert_awaited_once()
            outcome = query.answer.await_args.kwargs
            if case == "same_owner_confirmed_origin":
                assert outcome["ok"] is False
                assert "По данным Infragram" in outcome["error_message"]
                assert "Мои звёзды" in outcome["error_message"]
            else:
                assert outcome == {"ok": True}
            assert await pool.fetchval("SELECT status FROM payments WHERE reference='PAY-FSTA02'") == "pending"
        finally:
            await pool.execute("DELETE FROM payments WHERE user_id=ANY($1::bigint[])", [UID, UID + 1])
