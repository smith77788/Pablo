"""«Сегодня» в CRM мини-аппа (services/crm_today): что сделать сейчас.

Сверяется: группы идут по важности, в каждой не больше PER_GROUP имён и
счёт всех, пустые группы не показываются, каждая часть запроса держится
владельца, а строки экрана открывают карточку клиента.
"""
import os

from services import crm_today as ct

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_groups_in_order_capped_and_counted():
    rows = [{"g": "theirs_late", "contact_id": "c1", "name": "Оля", "what": "Оплатить 50 $"}]
    rows += [{"g": "ours_late", "contact_id": f"c{i}", "name": f"Клиент {i}", "what": "Выполнить"}
             for i in range(7)]
    out = ct.group(rows)
    assert [g["key"] for g in out] == ["ours_late", "theirs_late"]
    assert out[0]["n"] == 7 and len(out[0]["items"]) == ct.PER_GROUP


def test_empty_rows_give_nothing():
    assert ct.group([]) == []


def test_every_part_is_scoped_to_the_owner():
    parts = ct._SQL.split("UNION ALL")
    assert len(parts) == len(ct.GROUPS)
    for p in parts:
        assert "owner_id = $1" in p and "uc.owner_id = " in p


def test_rows_open_the_client_card():
    js = open(os.path.join(ROOT, "mini_app", "screens", "sales_autopilot.js"), encoding="utf-8").read()
    assert "openCrmClient(" in js and "Что сделать сейчас" in js
