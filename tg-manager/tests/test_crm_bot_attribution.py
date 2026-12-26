"""«Что закрыл бот» (services/crm_bot_attribution).

Выигранная за 30 дней сделка считается закрытой ботом, если до выигрыша с
клиентом говорил бот-продавец и не отвечал человек (релей, Хранилище).
Бот и человек вместе — «бот помог», в «закрыл бот» не идёт.
"""
from __future__ import annotations

import pathlib

from services import crm_bot_attribution as A

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_summary_splits_bot_helped_and_human():
    rows = [{"bot": True, "human": False, "deal_value": 900, "currency": "uah"},
            {"bot": True, "human": False, "deal_value": 100, "currency": "UAH"},
            {"bot": True, "human": False, "deal_value": 20, "currency": "USD"},
            {"bot": True, "human": True, "deal_value": 500, "currency": "UAH"},
            {"bot": False, "human": True, "deal_value": 700, "currency": "UAH"}]
    out = A.summarize(rows)
    assert (out["won"], out["bot"], out["helped"]) == (5, 3, 1)
    assert out["bot_value_by_currency"] == {"UAH": 1000.0, "USD": 20.0}


def test_rule_uses_real_wins_and_human_replies_from_both_channels():
    sql = A.ATTR_SQL
    assert "to_stage = 'won'" in sql and "NOT COALESCE(h.backfilled, FALSE)" in sql
    assert "d.created_at <= w.won_at" in sql, "диалог, начатый после выигрыша, не закрывал сделку"
    assert "FROM relay_messages" in sql and "FROM vault_messages" in sql
    assert sql.count("direction = 'out'") == 2
    assert "inbox_messages" not in sql, "ответы аккаунтам флота не учитываются"


def test_pipeline_and_tile_show_it_without_a_new_button():
    eng = (ROOT / "services/contacts_hub/crm_engine.py").read_text(encoding="utf-8")
    # Счётчики сводки читаются разом (asyncio.gather), итог кладётся под ключ.
    assert "_won_by_bot(pool, owner_id)," in eng and "'won_by_bot_30d': by_bot," in eng
    js = (ROOT / "mini_app/screens/crm_clients.js").read_text(encoding="utf-8")
    receipt = (ROOT / "mini_app/screens/crm_pipeline_receipt.js").read_text(encoding="utf-8")
    assert "бот закрыл " in js and "parseCrmPipelineReceipt(d," in js
    assert "won_by_bot_30d" in receipt and "nat(by.bot)" in receipt
    assert "бот: не подтверждено" in js
