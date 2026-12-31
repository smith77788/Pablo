"""Менеджера можно назначить любому аккаунту парка, а не первым двумстам.

Форма менеджера читала аккаунты одним запросом с потолком 200 и ORDER BY id, а
искала клиентским фильтром по загруженному. Значит, аккаунт №201 назначить было
нельзя, и экран об этом молчал. Хуже: если менеджер уже привязан к аккаунту за
краем окна, его галочки в форме не было — сохранение снимало привязку молча.
Замыслы 1, 8 и 12 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ACS = (ROOT / "services" / "account_sales.py").read_text(encoding="utf-8")
SALES = (ROOT / "services" / "mini_app_sales.py").read_text(encoding="utf-8")
JS = (ROOT / "mini_app" / "screens" / "sales_manager.js").read_text(encoding="utf-8")


def test_the_page_says_how_many_there_are() -> None:
    import services.account_sales as acs
    assert hasattr(acs, "accounts_page")
    body = ACS[ACS.index("async def accounts_page"):ACS.index("async def accounts_for_owner")]
    assert "COUNT(*)" in body
    assert '"total": total' in body
    assert '"has_more"' in body


def test_the_search_runs_in_the_statement() -> None:
    body = ACS[ACS.index("async def accounts_page"):ACS.index("async def accounts_for_owner")]
    assert "a.phone ILIKE" in body and "a.username ILIKE" in body and "a.first_name ILIKE" in body


def test_the_bound_accounts_are_never_dropped() -> None:
    body = ACS[ACS.index("async def accounts_page"):ACS.index("async def accounts_for_owner")]
    assert "include_ids" in body
    assert "a.id = ANY($2::bigint[])" in body
    assert "a.owner_id=$1" in body, "догрузка привязанных обязана остаться в своём парке"


def test_the_old_call_still_works() -> None:
    body = ACS[ACS.index("async def accounts_for_owner"):ACS.index("def status_lines")]
    assert 'await accounts_page(pool, owner_id))["items"]' in body


def test_the_route_is_registered() -> None:
    assert 'app.router.add_get("/api/miniapp/sales/accounts", sp_accounts)' in SALES
    assert '"accounts_total": page["total"]' in SALES
    assert '"accounts_has_more": page["has_more"]' in SALES


def test_the_form_searches_the_whole_fleet() -> None:
    assert "async function spAccLoad" in JS
    body = JS[JS.index("async function spAccLoad"):JS.index("async function _spAccNeed")]
    assert "'/api/miniapp/sales/accounts?ids='" in body
    assert "encodeURIComponent(q" in body
    # Отмеченное не теряется при перерисовке списка.
    assert "_spCheck('spAcc', on);" in body
    assert "Ничего не нашлось" in body


def test_the_form_says_the_list_is_cut() -> None:
    i = JS.index("function _spAccountSection")
    body = JS[i:JS.index("function _spChk")]
    assert "Показано ' + num(accs.length) + ' из ' + num(window._spAccTotal)" in body
    assert "поиск идёт по всему парку" in body


def test_the_editor_loads_the_bound_accounts() -> None:
    assert "await _spAccNeed((d.targets || {}).account_ids ||" in JS
    body = JS[JS.index("async function _spAccNeed"):JS.index("function _spPickSum")]
    assert "if (!want.some(i => !have.has(i))) return;" in body
