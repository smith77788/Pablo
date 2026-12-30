"""Напоминание по сделке видно и закрывается в мини-аппе, а не только в боте.

Экран «Напоминания» собирал ТОЛЬКО напоминания по контактам
(`contacts_hub.crm_engine`). Напоминание по простой сделке приходило в
Telegram с кнопками «Завтра / Через неделю / Снять», а на экране его не было
вовсе — владелец, который ведёт сделки, читал там «Напоминаний нет».
docs/INTENT.md: замыслы 3 и 8.
"""
from __future__ import annotations

from pathlib import Path

from services import crm_reminder_actions as ra
from tests.miniapp_source import api_function, api_routes

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "app_contact_groups.js").read_text("utf-8")


def _js_fn(name: str) -> str:
    """Тело функции по балансу скобок, а не окном фиксированной длины."""
    i = JS.index(name)
    start = JS.index("{", i)
    depth = 0
    for j in range(start, len(JS)):
        if JS[j] == "{":
            depth += 1
        elif JS[j] == "}":
            depth -= 1
            if depth == 0:
                return JS[i:j + 1]
    raise AssertionError(f"не нашёл конец функции {name}")


def test_дверь_действия_по_сделке_заведена() -> None:
    assert "/api/miniapp/uch/deal/{did}/reminder" in api_routes()


def test_список_напоминаний_отдаёт_и_сделки() -> None:
    body = api_function("uch_reminders")
    assert "deals_due(" in body, "сделки по-прежнему не читаются"
    assert "'deals'" in body or '"deals"' in body


def test_сбой_по_сделкам_не_отнимает_список_по_контактам() -> None:
    body = api_function("uch_reminders")
    tail = body[body.index("deals_due("):]
    assert "except Exception" in tail
    # И не выдаётся за тишину: экран обязан узнать о сбое.
    assert "deals_failed" in body


def test_действие_идёт_общими_функциями_а_не_своим_sql() -> None:
    body = api_function("uch_deal_reminder")
    assert "_ra.snooze(pool, uid, \"d\", did, days)" in body
    assert "_ra.clear(pool, uid, \"d\", did)" in body
    assert "UPDATE" not in body.upper().replace("UPDATE_", ""), (
        "ручка завела свой запрос — правила сроков разойдутся с ботом")


def test_перенос_проверяет_число_и_потолок() -> None:
    body = api_function("uch_deal_reminder")
    assert "isinstance(days, int)" in body
    assert "isinstance(days, bool)" in body, "True прошёл бы как 1 день"
    assert "MAX_DEFER_DAYS" in body


def test_снятое_напоминание_не_выдают_за_успех() -> None:
    body = api_function("uch_deal_reminder")
    assert body.count("Напоминание уже снято или перенесено") == 2, (
        "и снятие, и перенос обязаны отличать «нечего менять» от успеха")


def test_запрос_сделок_берёт_только_своего_владельца() -> None:
    assert "d.owner_id = $1" in ra._DEALS_DUE_SQL
    assert "d.next_reminder_at IS NOT NULL" in ra._DEALS_DUE_SQL
    # Старые сверху: просроченное важнее ближайшего.
    assert "ORDER BY d.next_reminder_at" in ra._DEALS_DUE_SQL
    assert "LIMIT $2" in ra._DEALS_DUE_SQL, "без потолка экран утонет в импорте"


def test_потолок_выборки_нельзя_обойти_параметром() -> None:
    assert ra.DEALS_CAP == 100


def test_пустой_экран_не_врёт_когда_есть_сделки() -> None:
    fn = _js_fn("async function openUchReminders()")
    assert "!REM_DEALS.length" in fn, "«Напоминаний нет» рисуется поверх сделок"
    assert "REM_DEALS_FAILED" in fn


def test_сбой_по_сделкам_подписан_а_не_спрятан() -> None:
    fn = _js_fn("function _remDealsHtml()")
    assert "Не удалось прочитать напоминания по сделкам" in fn
    assert "Повторить" in fn


def test_сумма_сделки_подписана_валютой() -> None:
    fn = _js_fn("function _remDealRow(")
    assert "r.currency" in fn, "сумма без валюты — повод сложить разное"
