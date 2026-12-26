"""Разбор чужого КП (план 4.2): строки «товар — цена», сверка с каталогом, без ИИ."""
from pathlib import Path

from services import crm_offer_compare as oc

_CAT = [{"name": "Торт Наполеон", "price_cents": 40000, "currency": "UAH"},
        {"name": "Эклер ванильный", "price_cents": 9000, "currency": "UAH"}]


def test_parse_lines_with_prices():
    text = "Предложение:\n- Торт Наполеон 1 кг — 450 грн\n• Эклеры ванильные: 85\nДоставка бесплатно\nИтого 1 250,50"
    rows = oc.parse(text)
    assert ("Торт Наполеон 1 кг", 450.0) in rows
    assert any(n.startswith("Эклеры") and p == 85.0 for n, p in rows)
    assert ("Итого", 1250.5) in rows and len(rows) == 3


def test_match_needs_half_the_words():
    assert oc.match("Торт Наполеон 1 кг", _CAT)["name"] == "Торт Наполеон"
    assert oc.match("Шоколадный торт", _CAT) is None


def test_compare_drafts_only_where_we_win():
    r = oc.compare("Торт Наполеон — 450 грн\nЭклер ванильный — 80 грн\nМакаронс 30", _CAT)
    assert r["found"] == 3 and r["matched"] == 2 and r["cheaper"] == 1
    assert "Торт Наполеон у нас 400 UAH" in r["draft"] and "80" not in r["draft"]
    assert oc.compare("ничего с ценой нет", _CAT) == {"rows": [], "draft": None, "found": 0, "matched": 0, "cheaper": 0}


def test_route_and_card_button():
    root = Path(__file__).resolve().parents[1]
    assert '"/api/miniapp/crm/tools/offer", offer' in (root / "services" / "mini_app_crm_tools.py").read_text(encoding="utf-8")
    js = (root / "mini_app" / "screens" / "crm_clients.js").read_text(encoding="utf-8")
    assert "crmAct('offer',this)" in js and "Сравнить с чужим КП" in js
