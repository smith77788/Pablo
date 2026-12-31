"""Из заказа можно попасть в переписку с покупателем.

Обратная дверь уже есть: в переписке видно заказы человека и его счёт. Назад
пути не было — оператор видел «#412 · Пётр» и, чтобы ответить, искал Петра в
очереди разговоров глазами.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SALES = (ROOT / "mini_app" / "screens" / "sales_manager.js").read_text("utf-8")
INBOX = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text("utf-8")


def test_кнопка_есть_только_когда_есть_номер_покупателя():
    assert "Number(o.customer_chat_id || 0)" in SALES
    i = SALES.index("Number(o.customer_chat_id || 0)")
    assert "spOrdChat(" in SALES[i:i + 400]
    body = SALES[SALES.index("function spOrdChat("):][:500]
    assert "if (!id) return;" in body


def test_дверь_ведёт_в_уже_существующую_переписку():
    body = SALES[SALES.index("function spOrdChat("):][:500]
    assert "openInboxWith(id, name || '')" in body
    assert "async function openInboxWith(peerId, name)" in INBOX


def test_непрогруженный_модуль_честно_называется():
    body = SALES[SALES.index("function spOrdChat("):][:500]
    assert "typeof openInboxWith !== 'function'" in body
    assert "ещё не загрузились" in body, (
        "молчаливый тап по кнопке читается как поломка")


def test_имя_покупателя_берётся_из_заказа_а_не_из_разметки():
    i = SALES.index("spOrdChat(' + Number(o.id) + ')")
    assert "JSON.stringify" not in SALES[i:i + 120], (
        "имя с кавычкой или апострофом иначе ломает разметку кнопки")
    body = SALES[SALES.index("function spOrdChat("):][:600]
    assert "SP_ORD_ROWS" in body and "String(o?.customer_name || '')" in body


def test_в_переписке_заказ_этого_человека_тоже_виден():
    # Пара дверей: из переписки в заказы и обратно.
    assert "_ibOrdersLine(d.orders)" in INBOX
