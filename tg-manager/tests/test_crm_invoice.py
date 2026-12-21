"""Счёт по заказу файлом: готовит CRM, отправляет человек, без ИИ."""
import io
from pathlib import Path

from services import crm_invoice

ORDER = {"id": 42, "created_at": "2026-12-19 10:00:00+00", "customer_name": "Оля",
         "customer_username": "olya", "items": '[{"name": "Свеча", "qty": 2, "price_cents": 15000}]',
         "total_cents": 27000, "discount_cents": 3000, "currency": "uah",
         "company_name": "Свечная лавка", "payment_details": "Карта ПриватБанка, получатель Ольга"}


def test_lines():
    assert crm_invoice.lines(ORDER) == [("Свеча", 2, 15000, 30000)]
    assert crm_invoice.lines({"items": "oops"}) == []


def test_docx_has_items_total_and_payment():
    from docx import Document
    d = Document(io.BytesIO(crm_invoice.build_docx(ORDER)))
    text = "\n".join(p.text for p in d.paragraphs)
    cells = [c.text for r in d.tables[0].rows for c in r.cells]
    assert "Счёт № 42 от 2026-12-19" in text and "Свечная лавка" in text and "Оля (@olya)" in text
    assert "Скидка: 30.00 UAH" in text and "Итого к оплате: 270.00 UAH" in text
    assert "ПриватБанка" in text
    assert cells[4:] == ["Свеча", "2", "150.00", "300.00"]


def test_button_and_access_check():
    from services import sales_desk
    kb = sales_desk.markup(1, 2, "order", 42)
    assert any(b["text"] == "📄 Счёт" for row in kb["inline_keyboard"] for b in row)
    assert 'SalesOrderCb(action="inv"' in Path(sales_desk.__file__).read_text()
    src = Path(crm_invoice.__file__).read_text()
    assert "can_act" in src and "anthropic" not in src
    h = (Path(crm_invoice.__file__).parents[1] / "bot/handlers/crm_plan.py").read_text()
    assert 'F.action == "inv"' in h
