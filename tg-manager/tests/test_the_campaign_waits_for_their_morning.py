"""Рассылка пишет в последнюю очередь тем, у кого сейчас ночь.

Тихие часы кампании считались по гео аккаунта-ОТПРАВИТЕЛЯ: для адресата в
другом поясе это не значит ничего, а сообщение в три ночи по его часам — это
отписка и жалоба, а не продажа. Своё время человек показал сам, когда писал
нам.
"""
from __future__ import annotations

from pathlib import Path

from services import peer_night

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "services" / "dm_engine.py").read_text("utf-8")


def _t(uid):
    return {"user_id": uid, "username": f"u{uid}"}


def test_ночные_уходят_в_конец_а_не_из_рассылки():
    targets = [_t(1), _t(2), _t(3), _t(4)]
    got = peer_night.order_awake_first(targets, {2, 4})
    assert [t["user_id"] for t in got] == [1, 3, 2, 4]
    assert len(got) == len(targets), (
        "выбрасывать человека из рассылки мы не вправе — только двигать")


def test_порядок_внутри_частей_сохраняется():
    targets = [_t(i) for i in range(1, 7)]
    got = peer_night.order_awake_first(targets, {1, 2})
    assert [t["user_id"] for t in got] == [3, 4, 5, 6, 1, 2], (
        "на порядок опираются дедуп и возобновление прогона")


def test_без_известной_ночи_ничего_не_меняется():
    targets = [_t(1), _t(2)]
    assert peer_night.order_awake_first(targets, set()) == targets
    assert peer_night.order_awake_first(targets, None) == targets
    assert peer_night.order_awake_first([], {1}) == []


def test_цель_без_номера_считается_бодрствующей():
    targets = [{"username": "no_id"}, _t(5)]
    got = peer_night.order_awake_first(targets, {5})
    assert got[0] is targets[0], "про неё мы не знаем ничего и не двигаем её"


def _func_src(name: str) -> str:
    """Границы функции по ast: окно фиксированной длины промахивается молча,
    и отрицательная проверка внутри него выключается сама собой
    (tests/test_no_silently_disabled_guards.py)."""
    import ast

    tree = ast.parse(SRC)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return "\n".join(SRC.splitlines()[node.lineno - 1:node.end_lineno])
    raise AssertionError("функция " + name + " из services/dm_engine.py исчезла")


def test_кампания_двигает_а_не_ждёт_и_не_выбрасывает():
    body = _func_src("run_campaign")
    assert "_night_n = 0" in body
    assert "peer_night" in body and "order_awake_first" in body
    assert "if _quiet_hours:" in body, (
        "владелец, выключивший тихие часы, выключил их целиком")
    # Если ночь у ВСЕХ — двигать некого, и ждать до утра кампания не должна:
    # у неё уже есть своё ночное ожидание по гео отправителя.
    assert "len(_night) < len(targets)" in body
    assert "log_exc_swallow" in body, "упавший расчёт не должен ронять рассылку"
    i = body.index("_night_n = 0")
    assert "sleep" not in body[i:body.index("order_awake_first") + 400].lower(), (
        "ночь двигает очередь, но не усыпляет кампанию")


def test_отчёт_называет_отложенных():
    assert "Писали в конце очереди (у них была ночь)" in SRC
    i = SRC.index("Писали в конце очереди")
    assert "if _night_n else" in SRC[i:i + 200], (
        "ноль отложенных — строки нет вовсе: пустая строка в отчёте это шум")
