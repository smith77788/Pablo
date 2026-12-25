"""«Заказ оплачен» — один набор состояний на весь продукт.

РАЗРЫВ. Набор (`confirmed`, `shipping`, `done`) был записан заново в каждом
месте: двумя константами, одним приватным кортежем и литералами в SQL. И они
разошлись — сводка менеджера (`bot_sales_persona.persona_stats`) считала
подтверждённые заказы по трём состояниям, а выручку по валютам брала ТОЛЬКО
из `confirmed`. У владельца, чьи заказы уехали в «в пути», экран писал
конверсию 15% и выручку ноль: работающий менеджер выглядел бесплатным.

ЧТО ДЕРЖИТ ЭТОТ ТЕСТ. Определение набора одно (services/order_status.py), на
него смотрят все известные двери, и в сводке менеджера счёт заказов и счёт
денег спрашивают ОДНО И ТО ЖЕ.
"""
from __future__ import annotations

import re
from pathlib import Path

from services import cohorts, money_funnel, sales_funnel
from services.order_status import IN_SQL, PAID

ROOT = Path(__file__).resolve().parents[1]


def test_everyone_looks_at_the_same_door():
    assert cohorts.PAID_ORDER_STATUSES is PAID
    assert money_funnel.PAID_ORDER_STATUSES is PAID
    assert sales_funnel._DONE is PAID


def test_nobody_declares_the_set_again_in_python():
    """Свой кортеж — это будущее расхождение, а не копия."""
    guilty = []
    for path in (ROOT / "services").glob("*.py"):
        if path.name == "order_status.py":
            continue
        src = path.read_text(encoding="utf-8")
        for m in re.finditer(r"=\s*\(\s*[\"']confirmed[\"']\s*,\s*[\"']shipping[\"']", src):
            guilty.append(f"{path.name}:{src.count(chr(10), 0, m.start()) + 1}")
    assert not guilty, f"набор объявлен заново: {guilty}"


def test_the_manager_counts_money_for_every_paid_order():
    src = (ROOT / "services" / "bot_sales_persona.py").read_text(encoding="utf-8")
    m = re.search(r"async def persona_stats\(.*?(?=\nasync def |\Z)", src, re.S)
    assert m, "persona_stats не найдена"
    body = m.group(0)
    assert "status='confirmed'" not in body and 'status="confirmed"' not in body, (
        "выручка снова считается только по confirmed — заказы «в пути» и "
        "«выполнен» в неё не попадут, и экран напишет выручку ноль при "
        "ненулевой конверсии")
    assert body.count("_PAID_IN") >= 3, (
        "счёт заказов и счёт денег спрашивают разное")


def test_the_sql_list_matches_the_tuple():
    assert IN_SQL == "('confirmed','shipping','done')", IN_SQL
    for st in PAID:
        assert f"'{st}'" in IN_SQL
