"""Кампанию повествования можно ЗАВЕРШИТЬ из приложения, а не только из бота.

РАЗРЫВ. В мини-аппе кампанию можно было создать, приостановить и
возобновить — но не отменить. Отмена (`narrative_engine.cancel_campaign`)
жила только в боте (`bot/handlers/narrative_hub.py`), и единственным
способом остановить кампанию навсегда оставалась ВЕЧНАЯ ПАУЗА: статус
'paused' держит и кампанию, и её неотправленные посты в очереди. Владелец
работает в мини-аппе, значит умение, доступное лишь в боте, для него почти
не существует.

Отмена необратима (из 'cancelled' движок обратно не поднимает) и снимает с
очереди все неотправленные посты, поэтому подтверждение называет цену —
сколько постов ещё не ушло.

Попутно: счётчик постов печатался как `_NARRD_PAGE.total` без проверки, то
есть мог сказать «Посты (undefined)» — общий конверт страницы total класть
не обязан. Теперь считает общая дверь `totalOf`.
"""
from __future__ import annotations

import re

from tests.miniapp_source import api_function, api_routes, js_function, py_function


def test_the_route_exists_and_refuses_an_unknown_campaign():
    assert "/api/miniapp/narrative/{campaign_id}/cancel" in api_routes(), (
        "ручки отмены нет — завершить кампанию можно только из бота")
    body = api_function("narrative_campaign_cancel")
    assert "cancel_campaign" in body, "ручка зовёт не движок отмены"
    assert "404" in body, (
        "отказ по несуществующей кампании отвечает не «не найдена»")
    assert re.search(r"[А-Яа-яЁё]", body), "текст отказа не на русском"


def test_the_engine_really_cancels_the_pending_posts():
    """Самопроверка: цена действия — именно снятые с очереди посты."""
    body = py_function("services/narrative_engine.py", "cancel_campaign")
    assert body, "движок отмены не найден"
    assert "narrative_posts" in body and "cancelled" in body, (
        "движок больше не снимает неотправленные посты — подтверждение на "
        "экране обещает не то")


def test_the_screen_asks_before_an_irreversible_end():
    body = js_function("cancelNarrative")
    assert body, "кнопки отмены на экране нет"
    assert "askConfirm(" in body, (
        "необратимое завершение без подтверждения: вернуть кампанию нельзя")
    assert "Неотправленных постов" in body, (
        "подтверждение не называет цену — сколько постов снимется с очереди")
    assert "/cancel" in body, "кнопка зовёт не ту ручку"


def test_the_detail_screen_offers_the_button():
    body = js_function("openNarrativeDetail")
    assert "cancelNarrative(" in body, (
        "действие есть, двери к нему на экране нет")
    assert "posts_total" in body, (
        "в подтверждение не передаётся число неотправленных постов")


def test_the_post_counter_does_not_print_undefined():
    body = js_function("openNarrativeDetail")
    code = re.sub(r"//[^\n]*", "", body)
    assert "_NARRD_PAGE.total" not in code, (
        "счётчик постов снова печатает total без проверки — конверт страницы "
        "не обязан его класть")
    assert "totalOf(" in code, "счётчик не ходит через общую дверь totalOf"
