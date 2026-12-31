"""Ошибка загрузки ряда на «Дашборде» не должна сносить canvas графика.

Раньше catch писал errHtml во всю обёртку #dashChartWrap. Обёртка держит
<canvas id="dashChart"> и #dashSeriesEmpty, поэтому после одной сетевой
ошибки «Повторить» находило null и график не возвращался до перезапуска.
"""
import re
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "mini_app"
HTML = (APP / "index.html").read_text()
DASH = (APP / "screens/dashboard.js").read_text()


def _fn(name: str) -> str:
    start = DASH.index(f"async function {name}(")
    end = DASH.index("\n}\n", start)
    return DASH[start:end]


def test_wrapper_still_holds_canvas_and_empty_slot():
    start = HTML.index('id="dashChartWrap"')
    wrap = HTML[start:HTML.index("</div>\n", HTML.index('id="dashSeriesEmpty"', start))]
    assert 'id="dashChart"' in wrap
    assert 'id="dashSeriesEmpty"' in wrap


def test_error_path_never_overwrites_the_wrapper():
    body = _fn("loadDashboardSeries")
    assert not re.search(r"txt\(\s*'dashChartWrap'", body)
    assert "getElementById('dashChartWrap')" not in body
    catch = body[body.index("} catch"):]
    assert "errHtml(" in catch
    assert "box.innerHTML" in catch
