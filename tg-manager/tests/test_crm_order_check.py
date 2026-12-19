"""Проверка заказа перед отгрузкой: только пометка для человека."""
from __future__ import annotations

import pathlib

from services import crm_order_check as C

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_reasons():
    hist = [10000] * 12
    assert C.reasons(50000, hist, 0, 1, False) == ["первый заказ клиента, сумма ×5 от обычной"]
    assert C.reasons(50000, hist, 2, 1, False) == []          # не первый
    assert C.reasons(50000, hist[:5], 0, 1, False) == []      # мало истории
    assert C.reasons(10000, hist, 0, 3, True) == [
        "заказов от этого клиента за сутки: 3", "этот телефон уже был у отменённого заказа другого клиента"]
    assert C.note([]) == "" and C.note(["x"]) == "⚠️ Проверьте перед отгрузкой: x."
    assert C.digits("+38 (050) 123-45-67") == "380501234567"


def test_only_a_note_on_the_order_message():
    src = (ROOT / "services/crm_order_check.py").read_text(encoding="utf-8")
    assert "UPDATE" not in src and "ai_gateway" not in src
    persona = (ROOT / "services/bot_sales_persona.py").read_text(encoding="utf-8")
    assert 'order_summary += "\\n" + flag' in persona
