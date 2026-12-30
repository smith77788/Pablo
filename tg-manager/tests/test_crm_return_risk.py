"""Риск возврата по переписке (services/crm_return_risk): без ИИ, клиентам ничего."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from services import crm_morning_plan as M
from services import crm_return_risk as R

ROOT = Path(R.__file__).resolve().parents[1]


@pytest.mark.parametrize("text", [
    "А если не подойдёт?", "а если размер не подойдет", "Можно вернуть, если что?",
    "Как у вас с возвратом?", "Я не уверена в размере", "Честно, сомневаюсь",
    "вдруг не налезет", "Если не понравится — что делать?", "Обмен возможен?",
    "можно будет поменять потом?", "А можно поменять?", "Вы вернёте деньги?",
    "Якщо не підійде, можна повернути?", "Чи є повернення?", "Is there a refund?",
    "Can I return it?", "ВОЗВРАТ",
])
def test_doubt_phrases_match(text):
    assert R.doubts(text)


@pytest.mark.parametrize("text", [
    "Вернусь к вам позже", "Хочу вернуться к этому вопросу", "Беру, спасибо!",
    "Не сомневаюсь, оформляйте", "Адрес: ул. Ленина 5", "Обменяться контактами?",
    "Turn left at the corner", "", None, 42,
])
def test_other_phrases_do_not_match(text):
    assert not R.doubts(text)


def _order(**kw):
    base = {"id": 1, "bot_id": 10, "customer_chat_id": 100, "status": "new",
            "customer_name": "Оля", "customer_username": "olya"}
    base.update(kw)
    return base


def _dialog(history, **kw):
    base = {"bot_id": 10, "customer_chat_id": 100, "history": history}
    base.update(kw)
    return base


def test_only_client_messages_count():
    bot_said = [{"role": "user", "content": "Беру синюю"},
                {"role": "assistant", "content": "Если не подойдёт — вернём деньги"}]
    assert R.flagged([_order()], [_dialog(bot_said)]) == []
    client_said = bot_said + [{"role": "user", "content": "А можно вернуть?"}]
    got = R.flagged([_order()], [_dialog(client_said)])
    assert [(x["order_id"], x["name"]) for x in got] == [(1, "Оля")]
    # Цитата — СЛОВА клиента: по ней владелец понимает, о чём речь, и может
    # открыть переписку (bot_id/chat_id добавлены для экрана мини-аппа).
    assert got[0]["quote"] == "А можно вернуть?"
    assert (got[0]["bot_id"], got[0]["chat_id"]) == (10, 100)


def test_history_as_json_string_and_dialog_of_other_client():
    hist = json.dumps([{"role": "user", "content": "сомневаюсь насчёт цвета"}])
    assert R.flagged([_order()], [_dialog(hist)])
    assert R.flagged([_order()], [_dialog(json.dumps(hist))]), "дважды закодированная строка"
    assert R.flagged([_order()], [_dialog(hist, customer_chat_id=999)]) == []
    assert R.flagged([_order()], [_dialog("не json")]) == []


def test_only_open_orders_and_one_line_per_client():
    hist = [{"role": "user", "content": "а если не подойдёт?"}]
    for status in ("done", "cancelled", "handoff"):
        assert R.flagged([_order(status=status)], [_dialog(hist)]) == []
    two = [_order(id=2, status="confirmed"), _order(id=1)]
    got = R.flagged(two, [_dialog(hist)])
    assert [(x["order_id"], x["name"], x["status"]) for x in got] == [
        (2, "Оля", "confirmed")]


def test_name_fallbacks():
    hist = [{"role": "user", "content": "возврат есть?"}]
    assert R.flagged([_order(customer_name="")], [_dialog(hist)])[0]["name"] == "@olya"
    assert R.flagged([_order(customer_name=" ", customer_username="")],
                     [_dialog(hist)])[0]["name"] == "без имени"


def test_loader_reads_only_open_recent_orders_of_owner():
    calls = []

    class Pool:
        async def fetch(self, sql, *args):
            calls.append((sql, args))
            if "FROM bot_sales_orders\n" in sql:
                return [_order()]
            return [_dialog([{"role": "user", "content": "не уверен"}])]

    got = asyncio.run(R.for_owner(Pool(), 7))
    assert [(x["order_id"], x["name"]) for x in got] == [(1, "Оля")]
    for sql, args in calls:
        assert args == (7,) and "owner_id = $1" in sql
        assert "status IN ('new', 'confirmed')" in sql and "INTERVAL '7 days'" in sql


def test_morning_plan_line_and_wiring():
    text = M.plan_text({"return_risk": (4, ["<i>Оля</i>", "@ivan", "без имени"])})
    assert "↩️ Могут вернуть заказ — 4: &lt;i&gt;Оля&lt;/i&gt;, @ivan, без имени и ещё 1" in text
    src = (ROOT / "services/crm_morning_plan.py").read_text(encoding="utf-8")
    assert "crm_return_risk.for_owner" in src and 'out["return_risk"]' in src
    mod = Path(R.__file__).read_text(encoding="utf-8")
    assert "anthropic" not in mod and "send_message" not in mod
