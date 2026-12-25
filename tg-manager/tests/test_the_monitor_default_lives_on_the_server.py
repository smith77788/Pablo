"""Интервал авто-мониторинга по умолчанию — один, и он серверный.

`/monitor/status` отдавал `default_interval_min` с самого начала, и его не читал
ни один экран: вместо него на экране «Защита» лежали две свои константы `720` —
в начальном значении списка и в `shMonToggle`. Сервер подставляет свой default
при включении без явного интервала, поэтому правка там расходилась бы с тем, что
владелец видит выбранным: экран обещает «каждые 12 часов», а круг встаёт на
другой интервал, и узнать об этом негде — расписание не показывает, кто его
задал.
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _js() -> str:
    return (ROOT / "mini_app" / "screens" / "shield_check.js").read_text(encoding="utf-8")


def test_the_server_still_publishes_its_default():
    src = (ROOT / "services" / "mini_app_monitor.py").read_text(encoding="utf-8")
    assert '"default_interval_min": _DEFAULT_INTERVAL_MIN' in src
    # И им же подставляет при включении без явного интервала.
    assert 'int(body.get("interval_min") or _DEFAULT_INTERVAL_MIN)' in src


def test_the_screen_takes_the_default_from_the_answer():
    js = _js()
    assert "mon.default_interval_min" in js
    assert "_SH_MON_DEFAULT" in js
    # Включение берёт тот же default, а не свою цифру.
    toggle = js[js.index("async function shMonToggle"):]
    toggle = toggle[: toggle.index("\n}")]
    assert "let interval = _SH_MON_DEFAULT" in toggle


def test_no_second_default_is_left_in_the_screen():
    """Единственные 720 на экране — пункт списка и начальное значение.

    Список интервалов — это подписи для человека, а не правило; правило одно и
    приходит с сервера.
    """
    js = _js()
    hits = [ln for ln in js.splitlines()
            if re.search(r"\b720\b", ln) and not ln.strip().startswith("//")]
    assert len(hits) == 3, hits
    assert any("каждые 12 часов" in ln for ln in hits), "пункт списка"
    assert any("_SH_MON_DEFAULT = 720" in ln for ln in hits), "начальное значение"
    assert any("Number(dflt) > 0 ? Number(dflt) : 720" in ln for ln in hits), (
        "последний рубеж, когда ответ сервера не пришёл вовсе")
