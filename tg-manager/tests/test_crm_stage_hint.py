"""Подсказка смены этапа: по фактам заказа, без ИИ; этап меняет человек."""
from pathlib import Path

from services.crm_next_step import stage_hint


def test_paid_order_suggests_won():
    h = stage_hint({"crm": {"stage": "proposal"}, "last_order": {"status": "confirmed", "paid": True}})
    assert h["stage"] == "won"
    assert stage_hint({"crm": {"stage": "contact"}, "last_order": {"status": "done", "paid": False}})["stage"] == "won"


def test_new_order_moves_lead_to_work():
    assert stage_hint({"crm": {"stage": "lead"}, "last_order": {"status": "new", "paid": False}})["stage"] == "negotiation"


def test_no_hint():
    assert stage_hint({"crm": {"stage": "won"}, "last_order": {"status": "done", "paid": True}}) is None
    assert stage_hint({"crm": {"stage": "proposal"}, "last_order": {"status": "cancelled", "paid": True}}) is None
    assert stage_hint({"crm": {"stage": "lead"}, "last_order": None}) is None
    assert stage_hint({"crm": {}}) is None


def test_hint_goes_to_brief():
    src = Path(__file__).parents[1].joinpath("services/crm_next_step.py").read_text()
    assert "Пора сменить этап на" in src and '"stage_hint": hint' in src
