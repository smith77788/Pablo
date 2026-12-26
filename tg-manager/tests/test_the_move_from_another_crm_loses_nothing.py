"""Переезд с другой CRM: разбор, дубли и перенос (изобретение №29).

Границы, которые здесь стерегутся:

  * столбец, который разбор не понял, так и остаётся непонятым и в поле наугад
    не пишется; его значения уходят в примечание, чтобы ничего не потерялось;
  * непонятая стадия кладётся в «Лид» и считается отдельно, а не выдумывается;
  * суммы складываются ПО ВАЛЮТАМ и не смешиваются;
  * дубли сливаются и показаны числом, а при слиянии пустое поле заполняется
    из второй строки — данные не теряются;
  * перенос идемпотентен: тот же файл второй раз не удваивает сделки;
  * до нажатия в CRM не появляется ничего.
"""
from __future__ import annotations

import asyncio
import os
import pathlib

import pytest

from services import crm_import as ci

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 7_923_777
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None

AMO = (
    "Название сделки;Контакт;Телефон;Этап сделки;Бюджет;Примечание;Менеджер\n"
    "Кухня под ключ;Иван Петров;+380671234567;Успешно реализовано;12 500,00 ₴;срочно;Оля\n"
    "Кухня под ключ;Иван Петров;380671234567;Успешно реализовано;;;Оля\n"
    "Шкаф;Мария;+380931112233;Переговоры;8 000 ₴;;Пётр\n"
    "Стол;Олег;;Какой-то свой этап;1 200 ₴;;Оля\n"
)


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def test_столбцы_разбираются_а_непонятое_остаётся_непонятым():
    rows = ci.sniff(AMO.encode("utf-8"))
    plan = ci.parse(rows)
    assert plan["fields"] == ["contact", "notes", "phone", "stage", "title", "value"]
    assert plan["unknown"] == ["Менеджер"], (
        f"непонятый столбец обязан остаться непонятым: {plan['unknown']}")
    first = plan["deals"][0]
    assert "Менеджер: Оля" in ci.notes_of(first), "значение не должно потеряться"
    assert first["title"] == "Кухня под ключ" and first["stage"] == "won"


def test_непонятая_стадия_не_выдумывается():
    plan = ci.parse(ci.sniff(AMO.encode("utf-8")))
    assert plan["stage_unknown"] == 1
    table = {d["title"]: d["stage"] for d in plan["deals"]}
    assert table["Стол"] == "", "непонятую стадию в поле не пишем"
    assert ci.stage_of("Закрыто и не реализовано") == "lost"
    assert ci.stage_of("негодная стадия") == ""


def test_деньги_и_валюты_не_смешиваются():
    assert ci.money("12 500,00 ₴") == (12500.0, "UAH")
    assert ci.money("12,500.50 $") == (12500.5, "USD")
    assert ci.money("8000") == (8000.0, ""), "валюта без признака не угадывается"
    assert ci.money("нет") == (None, "")
    mixed = [{"value": 100.0, "currency": "UAH"}, {"value": 50.0, "currency": "USD"},
             {"value": 25.0, "currency": "UAH"}, {"value": None, "currency": "UAH"}]
    assert ci.sums(mixed) == {"UAH": 125.0, "USD": 50.0}


def test_дубли_сливаются_и_ничего_не_теряют():
    plan = ci.parse(ci.sniff(AMO.encode("utf-8")))
    assert plan["rows"] == 4 and plan["duplicates"] == 1
    kitchen = [d for d in plan["deals"] if d["title"] == "Кухня под ключ"]
    assert len(kitchen) == 1, "один телефон — одна сделка"
    assert kitchen[0]["value"] == 12500.0, "сумма из первой строки сохранена"
    assert ci.dedup_key({"phone": "+38 (067) 123-45-67"}) == ci.dedup_key(
        {"phone": "380671234567"}), "телефон в любом написании — тот же человек"
    assert ci.dedup_key({"contact": "Мария", "title": "Шкаф"}) != ci.dedup_key(
        {"contact": "Мария", "title": "Стол"})


def test_файл_не_из_crm_отклоняется_понятно():
    with pytest.raises(ci.BadExport) as err:
        ci.parse(ci.sniff("Дата;Погода\n01.01;дождь\n".encode("utf-8")))
    assert "amoCRM" in err.value.reason
    with pytest.raises(ci.BadExport):
        ci.parse(ci.sniff("Название сделки;Контакт\n".encode("utf-8")))
    assert ci.sniff("Название,Контакт\nСтол,Олег\n".encode("utf-8"))[0] == [
        "Название", "Контакт"], "запятая как разделитель тоже понимается"


def test_экран_говорит_что_ещё_ничего_не_перенесено():
    plan = ci.parse(ci.sniff(AMO.encode("utf-8")))
    text = ci.plan_text(plan)
    assert "ещё ничего не перенесено" in text
    assert "Дублей слил: 1" in text
    assert "UAH" in text and "Стадию не понял у 1" in text
    assert "Менеджер" in text and "уйдут в примечание" in text
    assert ci.parse_cb("ci:go:4") == ("go", 4) and ci.parse_cb("ci:go:x") == ("", 0)


def test_дверь_заведена_в_проде():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "crm_import_handler.router" in main
    handler = (ROOT / "bot" / "handlers" / "crm_import.py").read_text(encoding="utf-8")
    assert 'Command("move")' in handler


# --- живой Postgres --------------------------------------------------------

@pytest.fixture(scope="module")
def pool():
    if not DSN:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    import asyncpg

    async def _mk():
        return await asyncpg.create_pool(DSN, min_size=1, max_size=2)

    try:
        p = _run(_mk())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    yield p
    _run(p.execute("DELETE FROM crm_deals WHERE owner_id=$1", OWNER))
    _run(p.close())


def test_перенос_не_удваивает_и_только_добавляет(pool):
    _run(pool.execute("DELETE FROM crm_deals WHERE owner_id=$1", OWNER))
    _run(pool.execute(
        "INSERT INTO crm_deals(owner_id, title, contact, stage, value)"
        " VALUES($1,'Шкаф','Мария','won',999)", OWNER))
    plan = ci.parse(ci.sniff(AMO.encode("utf-8")))
    first = _run(ci.apply(pool, OWNER, plan["deals"]))
    assert first["added"] == 2 and first["skipped"] == 1, (
        f"уже бывшая сделка не создаётся второй раз: {first}")
    again = _run(ci.apply(pool, OWNER, plan["deals"]))
    assert again["added"] == 0 and again["skipped"] == 3, (
        f"тот же файл второй раз ничего не добавляет: {again}")
    rows = _run(pool.fetch(
        "SELECT title, stage, value, notes FROM crm_deals WHERE owner_id=$1 "
        "ORDER BY title", OWNER))
    table = {r["title"]: r for r in rows}
    assert float(table["Шкаф"]["value"]) == 999.0, "прежняя сделка не перезаписана"
    assert table["Кухня под ключ"]["stage"] == "won"
    assert table["Стол"]["stage"] == "lead", "непонятая стадия — «Лид»"
    assert "Менеджер: Оля" in (table["Стол"]["notes"] or "")
    assert ci.done_text(first).startswith("✅ Перенёс сделок: 2")
