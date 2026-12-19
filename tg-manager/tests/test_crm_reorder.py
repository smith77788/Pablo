"""«Как в прошлый раз»: прошлый заказ по сегодняшнему каталогу, без ИИ."""
from __future__ import annotations

import pathlib

from services import crm_reorder as R

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_phrases():
    for t in ("Как в прошлый раз, пожалуйста", "то же самое", "Повторите мой заказ", "повторить заказ"):
        assert R.wants_repeat(t), t
    for t in ("Как обычно, доставка завтра?", "А в прошлый раз было дешевле", "Сколько стоит?"):
        assert not R.wants_repeat(t), t


def test_rebuild_uses_todays_catalog():
    products = [{"name": "Кофе", "price_cents": 45000, "in_stock": True, "stock_qty": None},
                {"name": "Фильтры", "price_cents": 9000, "in_stock": True, "stock_qty": 1},
                {"name": "Сироп", "price_cents": 1000, "in_stock": False}]
    last = [{"name": "кофе", "qty": 2, "price_cents": 40000}, {"name": "Фильтры", "qty": 3},
            {"name": "Сироп", "qty": 1}, {"name": "Кружка", "qty": 1}, "мусор"]
    items, missing = R.rebuild(last, products)
    assert items == [{"name": "Кофе", "qty": 2, "price_cents": 45000}]
    assert missing == ["Фильтры", "Сироп", "Кружка"]
    text = R.reply_text(items, missing, "900.00 UAH")
    assert "Кофе ×2 — 900.00 UAH" in text and "Сейчас нет: Фильтры" in text and "номер телефона" in text
    assert "ничего нет в наличии" in R.reply_text([], ["Сироп"], "")


def test_hook_keeps_order_a_draft_and_skips_ai():
    src = (ROOT / "services/bot_sales_persona.py").read_text(encoding="utf-8")
    hook = src[src.index("# 1c) «Как в прошлый раз»"):src.index("# 2) Приём заказа")]
    assert "generate_reply" not in hook and "status=" not in hook
    assert "status NOT IN ('cancelled', 'new')" in R._LAST_SQL
