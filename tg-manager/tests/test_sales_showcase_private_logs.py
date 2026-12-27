"""Storefront failure diagnostics must not carry private payloads."""
from __future__ import annotations

import logging

import pytest

from services import bot_api, bot_sales_persona as bsp, sales_showcase as show
from tests.test_sales_group import BOT, MAIN, OWN, _shop, pg


_PRIVATE = "SYNTHETIC_PRIVATE_EXCEPTION_PAYLOAD_0430"


def _safe_warning(caplog, expected: str) -> None:
    records = [r for r in caplog.records if r.name == show.__name__]
    assert len(records) == 1
    assert records[0].getMessage() == expected
    assert records[0].exc_info is None
    assert records[0].exc_text is None
    assert _PRIVATE not in caplog.text


@pg
def test_start_card_transaction_failure_keeps_old_receipt(monkeypatch, caplog):
    async def body(pool, persona, prod, press, sent, edits):
        link = f"p-{prod['id']}"
        assert await show.on_start(pool, None, "synthetic", BOT, 8, link)
        before = await pool.fetchrow(
            "SELECT * FROM sales_bot_cards WHERE bot_id=$1 AND chat_id=8", BOT)
        assert before and before["message_id"] == 1
        # A real PostgreSQL failure after the DELETE must roll back the prior receipt.
        await pool.execute(f"""
            CREATE FUNCTION showcase_private_fault() RETURNS trigger AS $$
            BEGIN RAISE EXCEPTION '{_PRIVATE}'; END;
            $$ LANGUAGE plpgsql;
            CREATE TRIGGER showcase_private_fault BEFORE INSERT ON sales_bot_cards
            FOR EACH ROW EXECUTE FUNCTION showcase_private_fault();
        """)
        try:
            await bsp.update_product(pool, prod["id"], OWN, price_cents=80000)
            caplog.clear()
            with caplog.at_level(logging.WARNING, logger=show.__name__):
                assert await show.on_start(pool, None, "synthetic", BOT, 8, link)
            after = await pool.fetchrow(
                "SELECT * FROM sales_bot_cards WHERE bot_id=$1 AND chat_id=8", BOT)
            assert after == before
            assert len(sent) == 2 and "800.00 RUB" in sent[-1]["text"] and not edits
            _safe_warning(caplog, "sales_showcase: карточка в личке не запомнена")
        finally:
            await pool.execute("DROP TRIGGER showcase_private_fault ON sales_bot_cards;"
                               "DROP FUNCTION showcase_private_fault()")
    _shop(monkeypatch, body)


@pg
@pytest.mark.parametrize("private_card", [False, True], ids=["inline", "private"])
def test_sweep_failed_edit_keeps_receipt_and_logs_only_fixed_warning(monkeypatch, caplog, private_card):
    async def body(pool, persona, prod, press, sent, edits):
        if private_card:
            assert await show.on_start(pool, None, "synthetic", BOT, 8, f"p-{prod['id']}")
            sql = "SELECT shown FROM sales_bot_cards WHERE bot_id=$1 AND chat_id=8"
            args = (BOT,)
        else:
            await show.remember_card(pool, await show.product(pool, prod["id"]), 8, "synthetic-inline")
            sql = "SELECT shown FROM sales_product_cards WHERE inline_message_id=$1"
            args = ("synthetic-inline",)
        before = await pool.fetchval(sql, *args)
        assert "1000.00 RUB" in before
        await bsp.update_product(pool, prod["id"], OWN, price_cents=80000)
        original = bot_api._call
        calls = []

        async def fail(http, token, method, **kw):
            calls.append((token, method, kw))
            raise RuntimeError(_PRIVATE)

        with monkeypatch.context() as m:
            m.setattr(bot_api, "_call", fail)
            caplog.clear()
            with caplog.at_level(logging.WARNING, logger=show.__name__):
                assert await show.run_sweep(pool, None) == 1
        assert await pool.fetchval(sql, *args) == before
        assert len(calls) == 1 and calls[0][1] == "editMessageText"
        assert "800.00 RUB" in calls[0][2]["text"]
        if private_card:
            assert calls[0][0] == "t-group"
            assert calls[0][2]["chat_id"] == 8 and calls[0][2]["message_id"] == 1
            expected = "sales_showcase: карточка в личке не обновлена"
        else:
            assert calls[0][0] == MAIN and calls[0][2]["inline_message_id"] == "synthetic-inline"
            expected = "sales_showcase: карточка не обновлена"
        assert bot_api._call is original and not edits
        # Existing next sweep can still update precisely the same card.
        assert await show.run_sweep(pool, None) == 1
        assert len(edits) == 1 and edits[0]["method"] == "editMessageText"
        assert "800.00 RUB" in await pool.fetchval(sql, *args)
        assert await show.run_sweep(pool, None) == 0
        _safe_warning(caplog, expected)
    _shop(monkeypatch, body)
