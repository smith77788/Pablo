"""Предохранитель скидки: потолок владельца для менеджеров и подсказок CRM."""
from datetime import datetime, timezone
from pathlib import Path

from services import crm_discount_guard as dg
from services.crm_next_step import build_prompt


def test_over_ceiling_and_promos():
    assert dg.over("Сделаем скидку 20% для вас", 10, []) == [20]
    assert dg.over("По промокоду SALE15 будет 15%", 10, [15]) == []
    assert dg.over("Скидка 5%", 10, []) == []
    assert dg.over("Жирность 45%", 10, []) == []


def test_no_ceiling_means_off():
    assert dg.over("скидка 50%", None, []) == [] and dg.prompt_line(None) is None


def test_warning_text():
    w = dg.warning("дам 25% скидки", 10, [])
    assert w and "25%" in w[0] and "потолка 10%" in w[0]


def test_prompt_carries_ceiling():
    ctx = {"name": "Оля", "crm": {}, "discount_rule": dg.prompt_line(12)}
    system, user = build_prompt(ctx, datetime(2026, 12, 19, tzinfo=timezone.utc))
    assert "больше 12%" in system + user


def test_wired_into_presend_and_next_step():
    root = Path(dg.__file__).parents[1]
    assert "crm_discount_guard" in (root / "services/crm_presend.py").read_text()
    assert "crm_discount_guard" in (root / "services/crm_next_step.py").read_text()


def test_busy_needs_history_and_a_real_rise():
    assert dg.busy(12, 7) and not dg.busy(8, 7)          # 1.5× обычного
    assert not dg.busy(4, 2)                              # меньше 5 — не загрузка
    assert not dg.busy(9, 1)                              # без истории правило молчит


def test_load_warning_only_for_discounts_when_busy():
    w = dg.load_warning("Дадим 5% скидки", 12, 7, [])
    assert w and "12 за неделю" in w[0] and "около 7" in w[0]
    assert dg.load_warning("Дадим 5% скидки", 6, 7, []) == []
    assert dg.load_warning("Жирность 45%", 12, 7, []) == []
    assert dg.load_warning("По промокоду будет 15%", 12, 7, [15]) == []


def test_load_prompt_line():
    assert "не предлагать" in dg.load_prompt_line(12, 7) and dg.load_prompt_line(6, 7) is None


def test_load_is_wired_into_presend_and_next_step():
    root = Path(__file__).resolve().parents[1] / "services"
    assert "dg.load_warning(" in (root / "crm_presend.py").read_text(encoding="utf-8")
    assert "load_prompt_line(" in (root / "crm_next_step.py").read_text(encoding="utf-8")
