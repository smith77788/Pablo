"""Владелец видит, что у НЕГО чаще всего срывается, а не только по одной штуке.

РАЗРЫВ. Движок группировки сбоев (`services/error_digest`) в продукте был:
он сводит сорвавшиеся операции в группы «вид операции + причина», очищая
причину от номеров, имён и ссылок, и сортирует по тому, что задело больше
людей. Но его единственная дверь (`top_failures`) считала по ВСЕЙ платформе и
жила в админке. Владелец читал причину поштучно, в карточке операции, —
поэтому «одна и та же беда третий день подряд» и «три разные беды по разу»
выглядели для него одинаково, и чинил он то, что попалось на глаза последним.

Что проверяем: дверь со срезом владельца есть и скоупится ЗАПРОСОМ; ручка
есть, литеральный путь зарегистрирован до шаблонного; экран её зовёт, печатает
долю от завершившихся и ведёт из группы в журнал.
"""
import re

from tests.miniapp_source import (api_routes, api_source, js_function,
                                  miniapp_html, py_function)

_OPS = "services/mini_app_operations.py"


def test_the_engine_has_an_owner_scoped_door():
    fn = py_function("services/error_digest.py", "owner_failures")
    # Скоуп держит сам запрос, а не проверка до него.
    for q in ("WHERE owner_id = $1", "status = 'failed'"):
        assert q in fn, q
    assert fn.count("owner_id = $1") >= 2, "оба запроса обязаны брать владельца"
    assert "group_failures(" in fn
    # users_hit в своём срезе смысла не имеет (докстринг не в счёт).
    body = fn.split('"""')[-1]
    assert "users_hit" not in body


def test_the_route_exists_and_comes_before_the_templated_one():
    assert "/api/miniapp/operations/failures" in api_routes()
    src = open(_OPS, encoding="utf-8").read()
    lit = src.index('add_get("/api/miniapp/operations/failures"')
    tmpl = src.index('"/api/miniapp/operations/{op_id}/cleanup"')
    assert lit < tmpl, "литеральный путь обязан стоять до шаблонного"


def test_the_handler_is_scoped_and_validates_the_period():
    src = open(_OPS, encoding="utf-8").read()
    fn = src[src.index("async def operations_failures"):
             src.index("async def retry_operation")]
    assert "_get_uid(request)" in fn
    assert 'return _err("Unauthorized", 401)' in fn
    assert "validate_integer(" in fn and "max_val=90" in fn
    assert "owner_failures(" in fn and "pool, uid" in fn


def test_the_screen_asks_for_it_and_shows_the_share():
    html = miniapp_html()
    assert 'id="opsFailures"' in html
    assert 'id="opsFailBody"' in html
    # Раскрытие блока, а не запрос на каждом входе в журнал.
    assert "if(this.open) loadOpsFailures()" in html
    fn = js_function("loadOpsFailures")
    assert "'/api/miniapp/operations/failures?days='" in fn
    # «120 сбоев» без доли не прочитать: это процент или половина.
    assert "от завершившихся" in fn
    assert "opsFailOpen(" in fn


def test_a_group_leads_back_to_the_journal():
    fn = js_function("opsFailOpen")
    assert "opsGo('failed')" in fn
    assert "onOpsType(" in fn


def test_the_screen_speaks_russian():
    for name in ("loadOpsFailures", "opsFailOpen"):
        assert re.search(r"[А-Яа-я]", js_function(name)), name


def test_the_measurer_sees_a_known_healthy_route():
    assert "/api/miniapp/operations/clear" in api_routes()
    assert "operations_retry_failed" in api_source()
