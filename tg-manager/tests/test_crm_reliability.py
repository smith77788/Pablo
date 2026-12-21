"""Надёжность клиента: факты из его заказов, без оценки и без ИИ."""
from datetime import datetime, timedelta, timezone
from pathlib import Path

from services import crm_reliability as rel
from services.crm_next_step import rule_brief

NOW = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)


def _o(days_ago, status="done", paid_after_h=None, invoice=False):
    created = NOW - timedelta(days=days_ago)
    return {"status": status, "created_at": created,
            "paid_at": created + timedelta(hours=paid_after_h) if paid_after_h is not None else None,
            "invoice_sent_at": created if invoice else None}


def test_pays_same_day():
    assert rel.line([_o(30, paid_after_h=2), _o(10, paid_after_h=5)], NOW) == \
        "Надёжность: 2 заказа, все оплачены в тот же день"
    assert "в тот же день — 1" in rel.line([_o(30, paid_after_h=2), _o(10, paid_after_h=50)], NOW)


def test_unpaid_invoice_and_cancellations():
    assert rel.line([_o(5, status="confirmed", invoice=True)], NOW) == "Надёжность: счёт от 15.12 ещё не оплачен"
    assert rel.line([_o(1, status="confirmed", invoice=True)], NOW) is None
    assert rel.line([_o(9, "cancelled"), _o(5, "cancelled"), _o(3, paid_after_h=1), _o(2)], NOW) == \
        "Надёжность: отменено 2 из 4 заказов"


def test_nothing_to_say():
    assert rel.line([], NOW) is None and rel.line([_o(3)], NOW) is None


def test_in_brief_and_wired():
    out = rule_brief({"crm": {}, "reliability": "Надёжность: счёт от 15.12 ещё не оплачен"}, NOW)
    assert "Надёжность: счёт от 15.12 ещё не оплачен" in out
    src = Path(rel.__file__).read_text()
    assert "anthropic" not in src
    assert "crm_reliability" in (Path(rel.__file__).parents[1] / "services/crm_next_step.py").read_text()


def test_plural():
    assert [rel._orders(n) for n in (1, 2, 5, 11, 21, 22)] == [
        "1 заказ", "2 заказа", "5 заказов", "11 заказов", "21 заказ", "22 заказа"]
