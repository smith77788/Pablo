"""Печать «цена сверена с прайсом» (services/sales_seal.py)."""
import os

from services import sales_seal as ss

P = {"currency": "UAH", "disclose_prices": True}
PROD = [{"name": "Капучино", "price_cents": 7000, "currency": "UAH", "is_active": True}]


def test_печать_только_когда_цена_сошлась():
    assert ss.seal_line("Капучино стоит 70 грн", P, PROD, [], []) == ss.SEAL
    assert ss.seal_line("Капучино стоит 95 грн", P, PROD, [], []) is None
    assert ss.seal_line("Капучино очень вкусный", P, PROD, [], []) is None


def test_выключатели():
    assert ss.seal_line("Капучино стоит 70 грн", {**P, "price_seal": False}, PROD, [], []) is None
    assert ss.seal_line("Капучино стоит 70 грн", {**P, "disclose_prices": False}, PROD, [], []) is None
    assert ss.seal_line("Капучино 70 грн\n\n" + ss.SEAL, P, PROD, [], []) is None


def test_проводка():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = open(os.path.join(root, "services", "bot_sales_persona.py"), encoding="utf-8").read()
    assert "sales_seal.seal_line(" in src and '"price_seal"' in src
