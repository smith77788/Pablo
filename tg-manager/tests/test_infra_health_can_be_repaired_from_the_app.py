"""Оценку здоровья видно в мини-аппе, и самопочинку можно запустить оттуда.

РАЗРЫВ. Движок самовосстановления (`services/recovery_engine`) чинит аккаунты,
прокси, очередь и зависшие операции сам раз в пятнадцать минут. Бот показывал
его оценку здоровья 0–100 первой строкой «Здоровья инфраструктуры» и давал
кнопку «🔄 Запустить» — пройтись сейчас, не дожидаясь цикла. В мини-аппе не было
НИ ОДНОГО из двух: экран печатал находки детектора и журнал починок, то есть
владелец видел последствия, но не видел числа и не мог попросить движок
пройтись. Увидев оповещение, он мог только ждать.

Что проверяем:
  * у движка есть ПУБЛИЧНАЯ дверь ручного прогона, и обе поверхности зовут её,
    а не приватный `_recover_owner` (иначе `report_trigger` разъезжается и
    записи в `recovery_events` перестают отличать ручной прогон от фонового);
  * ручка запуска есть, скоупится по владельцу и держит замок, чтобы два тапа
    не дали двух прогонов;
  * обзор отдаёт оценку и её тренд;
  * экран печатает число, полоску и кнопку, и кнопка зовёт ручку.
"""
import re

from tests.miniapp_source import (api_function, api_routes, api_source,
                                  js_function, miniapp_html, py_function)


def test_the_engine_has_a_public_door_for_a_manual_run():
    fn = py_function("services/recovery_engine.py", "recover_now")
    assert "_recover_owner(" in fn
    assert 'report_trigger="manual"' in fn


def test_both_surfaces_call_that_door_and_not_the_private_one():
    bot = open("bot/handlers/infra_health_center.py", encoding="utf-8").read()
    assert "recovery_engine.recover_now(" in bot
    assert "_recover_owner(" not in bot
    assert "_rec.recover_now(" in api_function("infra_health_recover")


def test_the_route_exists_and_is_a_post():
    assert "/api/miniapp/infra_health/recover" in api_routes()
    assert ('app.router.add_post("/api/miniapp/infra_health/recover", '
            "infra_health_recover)") in api_source()


def test_the_run_is_scoped_and_locked():
    fn = api_function("infra_health_recover")
    assert "_get_uid(request)" in fn
    assert 'return _err("Unauthorized", 401)' in fn
    # Замок по владельцу: второй тап получает отказ, а не второй прогон.
    assert "pg_try_advisory_xact_lock" in fn
    assert "infra-recover:{uid}" in fn
    assert "409" in fn
    # Прогон идёт ПОД замком, а не после его снятия.
    lock = fn.index("pg_try_advisory_xact_lock")
    run = fn.index("recover_now(")
    assert lock < run


def test_the_answer_counts_honestly():
    fn = api_function("infra_health_recover")
    assert '"total": len(rows)' in fn
    assert '"counts": counts' in fn


def test_the_overview_gives_the_score_and_its_trend():
    fn = api_function("infra_health_overview")
    assert "system_health_snapshots" in fn
    assert "get_current_health(" in fn
    assert '"health": health' in fn
    # Снимок считаем только на первой странице журнала.
    assert "if not rec_offset:" in fn


def test_the_screen_prints_the_score_and_offers_the_repair():
    html = miniapp_html()
    assert 'id="ihScore"' in html
    fn = js_function("openInfraHealth")
    assert "d.health" in fn
    assert "txt('ihScore'" in fn
    assert "ihRecoverNow(this)" in fn
    # Оценка приходит только с первой страницей — «показать ещё» её не трёт.
    assert "if (!keep) {" in fn


def test_the_button_calls_the_route_and_asks_first():
    fn = js_function("ihRecoverNow")
    assert "askConfirm(" in fn
    assert "'/api/miniapp/infra_health/recover'" in fn
    assert "method:'POST'" in fn
    assert "openInfraHealth()" in fn


def test_the_screen_speaks_russian_about_the_score():
    for name in ("ihScoreWord", "ihRecoverNow"):
        fn = js_function(name)
        assert re.search(r"[А-Яа-я]", fn), name


def test_the_measurer_sees_a_known_healthy_route():
    # Пробник: ручка, которая в приложении точно есть.
    assert "/api/miniapp/infra_health" in api_routes()
    assert "infra_health_overview" in api_source()
