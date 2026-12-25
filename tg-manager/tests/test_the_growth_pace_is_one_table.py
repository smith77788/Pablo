"""Темп агента роста — одна таблица, и экран обещает то, чем живёт операция.

Оценку длительности прогона показывают ДО запроса, в подтверждении («Займёт
примерно 1,5 – 3 ч»), поэтому на экране лежит копия таблицы темпов
(`GROWTH_PACE_MIN`, минуты) рядом с настоящей (`GROWTH_PACES`, секунды). Копия
законна, расхождение — нет: пауза после вступления и пауза между группами и
есть защита от спам-сигнатуры, и правка её на сервере без правки экрана значит,
что владельцу назвали время, которого операция не держит. Он по этому времени
решает, запускать ли сейчас.

Поэтому таблицы сверяются здесь, а итоговая оценка после запуска берётся
С СЕРВЕРА (`eta_min`/`eta_max` — их не читал ни один экран).
"""
import pathlib
import re

from services.growth_agent_settings import GROWTH_PACES, growth_eta_minutes

# Экраны вынесены в screens/*.js: читать один монолит значит ослепнуть
# после очередного выноса (tests/test_tests_do_not_pin_the_monolith.py).
from tests.miniapp_source import miniapp_everything  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _js_table() -> dict:
    src = miniapp_everything()
    m = re.search(r"const GROWTH_PACE_MIN = \{(.+?)\};", src)
    assert m, "таблица темпов на экране не найдена — проверьте мерку"
    out = {}
    for pm in re.finditer(
            r"(\w+)\s*:\s*\{jp:\[(\d+),(\d+)\],\s*bw:\[(\d+),(\d+)\]\}", m.group(1)):
        out[pm.group(1)] = {"join_to_post": (int(pm.group(2)), int(pm.group(3))),
                            "between": (int(pm.group(4)), int(pm.group(5)))}
    return out


def test_the_screen_knows_every_pace_the_server_has():
    assert set(_js_table()) == set(GROWTH_PACES)


def test_every_pause_matches_to_the_minute():
    js = _js_table()
    for pace, real in GROWTH_PACES.items():
        for key in ("join_to_post", "between"):
            lo, hi = real[key]
            assert js[pace][key] == (lo // 60, hi // 60), (
                f"{pace}/{key}: экран обещает {js[pace][key]} мин, "
                f"операция ждёт {(lo, hi)} с")


def test_the_measure_would_notice_a_drift():
    """Пробник самой мерки на заведомо расхождённом примере."""
    js = _js_table()
    drifted = dict(js["standard"])
    drifted["between"] = (1, 2)
    assert drifted != {k: (v[0] // 60, v[1] // 60)
                       for k, v in GROWTH_PACES["standard"].items()}


def test_the_launch_shows_the_servers_own_estimate():
    src = miniapp_everything()
    assert "r.eta_max" in src and "r.eta_min" in src
    assert "займёт ~" in src
    # И сервер её по-прежнему считает.
    assert growth_eta_minutes(5, "standard")[1] > 0
    assert growth_eta_minutes(0, "standard") == (0, 0)
