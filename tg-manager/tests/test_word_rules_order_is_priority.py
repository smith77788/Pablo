"""Порядок правил словами — это приоритет, и им можно управлять.

`word_rules.route_order` отдаёт заказ ПЕРВОМУ подошедшему правилу. Значит
широкое правило, записанное раньше, забирает заказы у всех следующих, более
узких. Владелец этого не видел (экран показывал плоский список без номеров) и
переставить правила не мог: только стереть все и набрать заново в нужном
порядке. Проверяем перестановку, честное слово о перекрытом правиле и то, что
«перекрыто» утверждается ТОЛЬКО когда это доказуемо.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from services import word_rules as wr

ROOT = Path(__file__).resolve().parents[1]


def _rule(user_id: int, *, city: str = "", min_cents=None, big: bool = False) -> dict:
    return {"user_id": user_id, "city": city, "min_cents": min_cents, "big": big}


def test_broader_city_rule_covers_the_narrow_one() -> None:
    broad = _rule(1, city="киев")
    narrow = _rule(2, city="киев", min_cents=500000)
    assert wr.covers(broad, narrow) is True
    assert wr.covers(narrow, broad) is False


def test_other_city_does_not_cover() -> None:
    assert wr.covers(_rule(1, city="львов"), _rule(2, city="киев")) is False
    # Правило без города шире любого городского.
    assert wr.covers(_rule(1, min_cents=100), _rule(2, city="киев", min_cents=500)) is True


def test_big_and_a_number_are_never_compared() -> None:
    """Порог «крупных» плывёт по данным владельца — утверждать нечего."""
    assert wr.covers(_rule(1, big=True), _rule(2, min_cents=500000)) is False
    assert wr.covers(_rule(1, min_cents=1), _rule(2, big=True)) is False
    assert wr.covers(_rule(1, big=True), _rule(2, big=True)) is True


def test_a_rule_without_conditions_covers_nothing() -> None:
    assert wr.covers(_rule(1), _rule(2, city="киев")) is False


def test_shadowed_rule_is_named_by_its_place() -> None:
    rules = [_rule(1, city="киев"), _rule(2, city="киев", min_cents=500000),
             _rule(3, city="львов")]
    assert wr.shadows(rules) == [None, 0, None]
    words = wr.shadow_words(0)
    assert "№1" in words and "не сработает" in words


def test_same_recipient_is_not_a_finding() -> None:
    """Перекрытие своим же получателем заказ никуда не уводит."""
    rules = [_rule(7, city="киев"), _rule(7, city="киев", min_cents=500000)]
    assert wr.shadows(rules) == [None, None]


def test_the_screen_text_numbers_the_rules_and_warns() -> None:
    rules = [_rule(1, city="киев"), _rule(2, city="киев", min_cents=500000)]
    text = wr.screen_text(rules)
    assert "порядок это приоритет" in text
    assert "1. " in text and "2. " in text
    assert "№1 выше забирает" in text


def test_move_swaps_neighbours_and_stops_at_the_edge() -> None:
    saved: dict[str, list] = {}

    async def _run() -> None:
        store = [_rule(1, city="киев"), _rule(2, city="львов"), _rule(3, big=True)]

        async def _load(pool, owner_id):
            return list(store)

        async def _save(pool, owner_id, rules):
            store[:] = list(rules)
            saved["last"] = list(rules)

        wr_load, wr_save = wr.load, wr.save
        wr.load, wr.save = _load, _save
        try:
            assert await wr.move(None, 7, 0, up=True) is None      # уже первое
            assert await wr.move(None, 7, 2, up=False) is None     # уже последнее
            assert await wr.move(None, 7, 9, up=True) is None      # такого номера нет
            assert saved == {}                                     # ничего не записано
            assert await wr.move(None, 7, 1, up=True) == 0
            assert [r["user_id"] for r in store] == [2, 1, 3]
            assert await wr.move(None, 7, 1, up=False) == 2
            assert [r["user_id"] for r in store] == [2, 3, 1]
        finally:
            wr.load, wr.save = wr_load, wr_save

    asyncio.run(_run())


def test_the_route_and_the_screen_are_wired() -> None:
    api = (ROOT / "services" / "mini_app_word_rules.py").read_text(encoding="utf-8")
    assert '"/api/miniapp/word_rules/{index}/move"' in api
    assert '"shadowed_by"' in api and '"order_note"' in api
    assert '"can_up"' in api and '"can_down"' in api
    screen = (ROOT / "mini_app" / "screens" / "sales_manager.js").read_text(encoding="utf-8")
    assert "spRuleMove" in screen
    assert "'/api/miniapp/word_rules/' + Number(index) + '/move'" in screen
    assert "shadow_words" in screen and "order_note" in screen


@pytest.mark.parametrize("direction", ["up", "down"])
def test_the_screen_sends_only_known_directions(direction: str) -> None:
    screen = (ROOT / "mini_app" / "screens" / "sales_manager.js").read_text(encoding="utf-8")
    assert f"'{direction}'" in screen
