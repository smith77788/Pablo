"""«Сделки на автопилоте» (services/sales_autopilot): одно место вместо четырёх.

Сверяется: переключатель говорит, почему не работает (нет продавца, нет
скидки, ждёт администратора), имена колонок не собираются из ввода, экран
и плитка на месте, а старые переключатели ушли из длинной формы продавца.
"""
import asyncio
import os

import pytest

from services import sales_autopilot as ap

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*p):
    return open(os.path.join(ROOT, *p), encoding="utf-8").read()


def test_switch_explains_why_it_does_not_work():
    assert "бот-продавец" in ap.switch_view("pacts", [], True)["note"]
    blind = ap.switch_view("blind", [{"blind_price_enabled": True, "discount_max_percent": 0}], True)
    assert "макс. скидка" in blind["note"] and not blind["works"]
    waiting = ap.switch_view("pacts", [{"pact_autopropose_enabled": True}], False)
    assert waiting["on"] and "администратора" in waiting["note"] and not waiting["works"]
    ok = ap.switch_view("profile", [{"client_profile_enabled": True}], True)
    assert ok["works"] and ok["note"] is None


def test_on_only_when_every_seller_has_it():
    two = [{"pact_autopropose_enabled": True}, {"pact_autopropose_enabled": False}]
    assert ap.switch_view("pacts", two, True)["on"] is False


def test_unknown_key_never_reaches_sql():
    with pytest.raises(ValueError):
        asyncio.run(ap.set_switch(None, 1, "is_active; drop", True))
    assert set(ap._SET_SQL) == set(ap.SWITCHES)
    for key, sql in ap._SET_SQL.items():
        assert ap.SWITCHES[key][0] in sql and "WHERE owner_id = $1" in sql


def test_screen_tile_and_route_are_wired():
    html = _read("mini_app", "index.html")
    assert 'src="screens/sales_autopilot.js"' in html
    js = _read("mini_app", "screens", "sales_autopilot.js")
    assert "/api/miniapp/sales/autopilot" in js and "function openAutopilot" in js
    snap = _read("tests", "miniapp_routes_snapshot.txt")
    assert "POST /api/miniapp/sales/autopilot" in snap


def test_switches_left_the_long_seller_form():
    sm = _read("mini_app", "screens", "sales_manager.js")
    assert "k: 'blind_price_enabled'" not in sm and "k: 'pact_autopropose_enabled'" not in sm


def test_card_does_not_show_agreed_pact_twice():
    js = _read("mini_app", "screens", "crm_clients.js")
    assert "p.status !== 'agreed'" in js


def test_everything_lives_in_the_crm_miniapp():
    html = _read("mini_app", "index.html")
    crm = html[html.index("  crm: {"):html.index("  },", html.index("  crm: {"))]
    assert "openAutopilot()" in crm
    js = _read("mini_app", "screens", "sales_autopilot.js")
    assert 'data-module="crm" data-tab="autopilot"' in js
    # Адрес представителя создаётся и ставится на паузу прямо здесь, без /agent.
    assert "/api/miniapp/sales/agent-address" in js and "apPause" in js
    snap = _read("tests", "miniapp_routes_snapshot.txt")
    assert "POST /api/miniapp/sales/agent-address/{aid}/pause" in snap


def test_slug_candidates_are_valid_and_distinct():
    c = ap.candidate_slugs("Кофейня Анны", "кофе")
    assert len(c) == len(set(c)) >= 2


def test_agent_form_lists_required_consent():
    req = [p for p in ap.agent_purposes() if p["required"]]
    assert [p["key"] for p in req] == ["serve"]


def test_prices_preset_needs_prices(monkeypatch):
    from services import agent_address as aa

    async def none(pool, owner_id):
        return []

    monkeypatch.setattr(ap, "_prices", none)
    with pytest.raises(aa.AddressError):
        asyncio.run(ap.create_agent(None, 1, name="Анна", about="", preset="prices", purposes=["serve"]))


def test_screen_uses_app_components_and_is_configurable():
    js = _read("mini_app", "screens", "sales_autopilot.js")
    # Родные строки списка и переключатели приложения, а не голые галочки.
    assert 'class="toggle ' in js and 'type="checkbox"' not in js.split("function _apAgentForm")[0]
    assert "UI.stats(" in js and "UI.ok(" in js
    # Лента «Сегодня» настраивается: скрытые группы запоминаются.
    assert "saveFormPrefs('crm_today'" in js and "apTodayCfg" in js
    # Весь код экрана ленивый: на верхнем уровне только функции.
    top = [ln for ln in js.splitlines() if ln and not ln.startswith((" ", "}", "//", "async function", "function"))]
    assert top == [], top
