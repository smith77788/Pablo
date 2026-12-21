"""Честная цена с печатью: цена выбрана до ставки клиента и не зависит от неё."""
import hashlib

from services import blind_price as bp


def test_цена_в_пределах_и_целая():
    for _ in range(200):
        p, salt, h = bp.draw_sealed(7_050, 10_000)
        assert 7_100 <= p <= 10_000 and p % 100 == 0
        assert h == hashlib.sha256(f"{p}:{salt}".encode()).hexdigest()


def test_минимум_выше_прайса_даёт_прайс():
    assert bp.draw_sealed(12_000, 10_000)[0] == 10_000


def test_сделка_по_запечатанной_цене():
    assert bp.evaluate_sealed(9_000, 8_000) == {"matched": True, "price_cents": 8_000}
    assert bp.evaluate_sealed(7_999, 8_000)["matched"] is False


def test_печать_и_ключ_в_текстах():
    p, salt, h = bp.draw_sealed(5_000, 10_000)
    assert h[:16] in bp.sealed_intro_text("Чай", 10_000, "USD", h)
    assert salt in bp.sealed_match_text("Чай", p, "USD", salt)
