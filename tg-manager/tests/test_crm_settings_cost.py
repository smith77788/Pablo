"""Настройки CRM и убыточные клиенты (services/crm_settings, crm_client_cost)."""
from __future__ import annotations

import pathlib

from services import crm_client_cost as C
from services import crm_settings as S

ROOT = pathlib.Path(__file__).resolve().parents[1]
SET = {"minute_cost": 10.0, "minute_cost_currency": "UAH", "minutes_per_reply": 2.0}


def test_settings_input_is_checked():
    assert S.clean({"reply_target_min": "30", "minute_cost": "", "minute_cost_currency": "uah"}) == (
        {"reply_target_min": 30, "minute_cost": None, "minute_cost_currency": "UAH"}, None)
    assert S.clean({"reply_target_min": 0})[1]
    assert S.clean({"reply_target_min": "abc"})[1]
    assert S.clean({"minute_cost": -1})[1]
    assert S.clean({"minute_cost_currency": "гривна"})[1]
    assert S.clean({"minutes_per_reply": 0})[1]
    assert S.clean({"morning_plan": 0}) == ({"morning_plan": False}, None)


def test_no_price_no_estimate():
    assert C.compute(40, {"minute_cost": None}, {"stage": "won", "deal_value": 10}, "UAH") is None
    assert C.compute(0, SET, None, "UAH") is None


def test_losing_rules():
    # 40 ответов × 2 мин × 10 = 800
    won_small = C.compute(40, SET, {"stage": "won", "deal_value": 500, "currency": "UAH"}, "UAH")
    assert won_small["cost"] == 800 and won_small["losing"] and won_small["revenue"] == 500
    assert not C.compute(40, SET, {"stage": "won", "deal_value": 5000, "currency": "UAH"}, "UAH")["losing"]
    assert C.compute(5, SET, {"stage": "lost", "deal_value": 5000, "currency": "UAH"}, "UAH")["losing"]
    assert not C.compute(5, SET, None, "UAH")["losing"], "пара ответов без сделки — ещё не убыток"
    assert C.compute(10, SET, None, "UAH")["losing"]
    other = C.compute(40, SET, {"stage": "won", "deal_value": 10, "currency": "USD"}, "UAH")
    assert other["comparable"] is False and not other["losing"], "гривны с долларами не сравниваются"


def test_cost_counts_only_human_replies():
    sql = C._REPLIES_SQL
    assert "relay_messages" in sql and "vault_messages" in sql and sql.count("direction = 'out'") == 2
    assert "bot_sales_dialogs" not in sql and "inbox_messages" not in sql


def test_screen_keeps_the_button_count():
    js = (ROOT / "mini_app/screens/crm_clients.js").read_text(encoding="utf-8")
    assert "Выгрузить CSV</button>" not in js, "выгрузка ушла в меню «⋯»"
    assert "crmAct('more')" in js and "Настройки CRM" in js
    assert "if (!e || !e.losing) return '';" in js
    s = (ROOT / "services/mini_app_uch.py").read_text(encoding="utf-8")
    assert '"/api/miniapp/uch/crm/settings", uch_crm_settings' in s
    assert 'eco and eco.get("losing")' in (ROOT / "services/crm_card.py").read_text(encoding="utf-8")
