"""Утренний план CRM (services/crm_morning_plan).

Одно сообщение в 9 утра по поясу владельца: что горит в CRM и с кем. Пустой
план не приходит, второй за день — тоже; отключается кнопкой в сообщении.
"""
from __future__ import annotations

import pathlib

from services import crm_morning_plan as M

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_empty_plan_is_not_sent():
    assert M.plan_text({}) is None
    assert M.plan_text({"ours": (0, []), "cold": (0, [])}) is None


def test_plan_orders_by_cost_and_escapes_names():
    text = M.plan_text({"cold": (5, ["Оля", "Иван", "Пётр"]), "ours": (1, ["<b>Анна</b>"]),
                        "overdue": (2, ["Анна", "Пётр"])})
    lines = text.split("\n")
    assert lines[0] == "☀️ <b>План на сегодня в CRM</b>"
    assert lines[2].startswith("🔴 Наши обещания") and "&lt;b&gt;Анна" in lines[2]
    assert lines[3].startswith("⏰ Просроченные напоминания — 2")
    assert lines[4] == "🧊 Остывают, неделю без касаний — 5: Оля, Иван, Пётр и ещё 2"


def test_claim_is_once_a_day_in_the_morning_and_respects_opt_out():
    sql = M._CLAIM_SQL
    assert "COALESCE(mp.enabled, TRUE)" in sql and "WHERE crm_morning_plans.enabled" in sql
    assert ">= 9" in sql and "< 12" in sql
    assert "sent_on < EXCLUDED.sent_on" in sql, "два процесса пришлют план дважды"
    assert "notification_settings" in sql, "пояс — тот же, что у тихих часов"


def test_shared_conditions_with_slices():
    src = (ROOT / "services/crm_morning_plan.py").read_text(encoding="utf-8")
    assert "COLD_SQL" in src and "BROKEN_SQL" in src


def test_opt_out_button_has_a_handler_and_loop_starts():
    h = (ROOT / "bot/handlers/crm_plan.py").read_text(encoding="utf-8")
    assert "dp.include_router(crm_plan_handler.router)" in (ROOT / "main.py").read_text(encoding="utf-8")
    assert 'F.data.in_({"crmplan:off", "crmplan:on"})' in h
    assert '_resilient("crm_morning_plan", _crm_morning_plan.run, pool, bot)' in (
        ROOT / "main.py").read_text(encoding="utf-8")
    assert "if (k==='crm') return openCRM();" in (ROOT / "mini_app/index.html").read_text(encoding="utf-8")


def test_waiting_clients_come_right_after_our_promises():
    text = M.plan_text({"ours": (1, ["Анна"]), "waiting": (2, ["Оля", "Иван"]), "overdue": (1, ["Пётр"])})
    lines = text.split("\n")
    assert lines[3] == "💬 Ждут вашего ответа — 2: Оля, Иван"
    src = (ROOT / "services/crm_morning_plan.py").read_text(encoding="utf-8")
    block = src[src.index('out["waiting"]'):src.index('out["theirs"]')]
    assert "relay_messages" in block and "vault_messages" in block
    assert "inbox_messages" not in block and "bot_sales_dialogs" not in block
