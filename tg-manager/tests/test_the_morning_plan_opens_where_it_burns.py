"""Кнопка утреннего плана ведёт туда, где горит.

План начинается со строки «🔴 Наши обещания, срок прошёл — 3», а кнопка под
ним вела в общую CRM: владелец читал про три штуки и искал их сам. Теперь
дверь выбирается по тому, что план и сказал, а мини-апп знает эти адреса
(docs/INTENT.md, пункт 3 — главный интерфейс мини-апп, и пункт 9).
"""
from pathlib import Path

from services.crm_morning_plan import plan_door
from tests.miniapp_source import miniapp_source

ROOT = Path(__file__).resolve().parents[1]
PLAN = (ROOT / "services" / "crm_morning_plan.py").read_text(encoding="utf-8")
UI = miniapp_source()


def test_дверь_выбирается_по_первой_строке_плана():
    # Обещания дороже всего: с них план и начинается.
    assert plan_door({"ours": (3, ["A"])}) == ("🤝 Открыть обещания", "#promises")
    assert plan_door({"theirs": (2, ["B"])}) == ("🤝 Открыть обещания", "#promises")
    # Обещаний нет, но кому-то обещано сообщить о товаре — ведём к ним.
    assert plan_door({"wish_groups": [{"item": "платье", "n": 2, "waiting": 1}]}) == (
        "🧾 Кому сообщить о товаре", "#wishes:waiting")
    # Спрос есть, а писать некому: отбор ждущих показался бы пустым.
    assert plan_door({"wish_groups": [{"item": "платье", "n": 2, "waiting": 0}]}) == (
        "🧾 Открыть желания", "#wishes")
    # Ни того, ни другого — прежняя дверь.
    assert plan_door({}) == ("💼 Открыть CRM", "#crm")
    assert plan_door({"ours": (0, []), "wish_groups": []}) == ("💼 Открыть CRM", "#crm")


def test_план_передаёт_кнопке_свои_данные():
    assert "_markup(data)" in PLAN, "иначе дверь выбиралась бы вслепую"
    assert "label, anchor = plan_door(data or {})" in PLAN


def test_мини_апп_знает_эти_адреса():
    # Адрес без обработчика — это «ссылка ведёт в никуда» вместо экрана.
    assert "if (k==='promises') return openPromises(" in UI
    assert "if (k==='wishes') return openPromises(" in UI
    # Отбор приходит параметром и проверяется, а не подставляется как есть.
    assert "prm === 'today' ? 'today' : null" in UI
    assert "prm === 'waiting' ? 'waiting' : 'wishes'" in UI
