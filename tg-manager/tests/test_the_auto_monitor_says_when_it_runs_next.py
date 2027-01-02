"""Авто-мониторинг говорит, когда ближайшая проверка, и даёт открыть круг.

РАЗРЫВ. Включённый авто-мониторинг печатал только интервал: «✅ Вкл · каждые 12
часов». На вопрос «а сейчас-то когда?» это не отвечает — особенно сразу после
включения, когда владелец ждёт первую проверку и не понимает, работает ли она
вообще. Сервер при этом отдавал и время ближайшего круга (`next_run_at`), и id
самой операции (`op_id`): экран не читал ни того, ни другого, то есть круг
нельзя было ни дождаться осознанно, ни открыть.
"""
import re

_JS = "mini_app/screens/shield_check.js"


def _fn(name):
    src = open(_JS, encoding="utf-8").read()
    i = src.index(f"function {name}(")
    j = src.index("\n}", i)
    return src[i:j]


def test_the_server_gives_both():
    src = open("services/mini_app_monitor.py", encoding="utf-8").read()
    assert '"next_run_at"' in src
    assert '"op_id"' in src


def test_the_row_says_when_the_next_check_is():
    fn = _fn("_shMonRender")
    assert "it.next_run_at" in fn
    assert "ближайшая через" in fn
    # «Вот-вот» вместо «через 0 с»: округление до нуля читается как поломка.
    assert "ближайшая вот-вот" in fn
    assert "humanDur(" in fn


def test_the_row_opens_the_running_cycle():
    fn = _fn("_shMonRender")
    assert "it.op_id" in fn
    assert "openOpDetail(" in fn
    # Число — числом, а не как пришло: id уходит в onclick-строку.
    assert "String(Number(it.op_id))" in fn


def test_it_only_shows_that_for_an_enabled_monitor():
    fn = _fn("_shMonRender")
    assert "on && it.next_run_at" in fn
    assert "on && it.op_id" in fn


def test_it_is_russian():
    assert re.search(r"[А-Яа-я]", _fn("_shMonRender"))


def test_the_measurer_sees_a_known_healthy_field():
    # Пробник: поле, которое строка печатала и раньше.
    assert "it.interval_min" in _fn("_shMonRender")
