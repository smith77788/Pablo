"""Проверка SEO из мини-аппа не пропадает и показывает ход дела.

Разбор `/api/miniapp/seo/analyze` считал баллы и забывал их: владелец правил
описание, запускал разбор снова и не мог сказать, стало ли лучше. Экран бота
«История SEO-проверок» при этом читает таблицу `seo_score_history`, куда
писал только сам бот, — то есть у главного интерфейса (docs/INTENT.md,
замысел 3) истории не было вовсе, а отчёта по операции (замысел 7) и истории
как части готовой функции (замысел 8) не хватало обоим.

Здесь сторожа на три вещи: проверка записывается только для объекта
владельца, история отдаётся отдельной ручкой, и экран её показывает.
"""
from __future__ import annotations

from pathlib import Path

from tests.miniapp_source import api_routes

ROOT = Path(__file__).resolve().parents[1]
GROWTH = (ROOT / "services" / "mini_app_growth.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "app_bot_tools.js").read_text("utf-8")


def _fn(src: str, name: str) -> str:
    """Тело функции от её имени до конца — по отступу, а не по окну длины."""
    i = src.index(name)
    start = src.index("\n", i) + 1
    indent = len(src[:i].rsplit("\n", 1)[-1])
    out = []
    for line in src[start:].splitlines():
        if line.strip() and len(line) - len(line.lstrip()) <= indent:
            break
        out.append(line)
    return "\n".join(out)


def _js_fn(name: str) -> str:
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


def test_ручка_истории_зарегистрирована() -> None:
    assert '"/api/miniapp/seo/history"' in GROWTH
    assert "seo_history" in GROWTH


def test_маршрут_виден_владельцу_в_общем_снимке() -> None:
    assert "/api/miniapp/seo/history" in api_routes()


def test_разбор_пишет_проверку_в_ту_же_таблицу_что_читает_бот() -> None:
    body = _fn(GROWTH, "async def seo_analyze(")
    assert "save_seo_score" in body
    assert "_seo_entity(" in body


def test_история_читается_тем_же_помощником_что_в_боте() -> None:
    body = _fn(GROWTH, "async def seo_history(")
    assert "get_seo_score_history" in body


def test_объект_сверяется_с_владельцем() -> None:
    body = _fn(GROWTH, "async def _seo_entity(")
    assert "get_bot(pool, ent_id, uid" in body
    assert "owner_id=$2" in body
    assert 'kind not in ("bot", "channel")' in body


def test_чужой_или_неизвестный_объект_не_пишется() -> None:
    body = _fn(GROWTH, "async def _seo_entity(")
    # На каждой ветке, где объект не найден, возвращается None.
    assert body.count("return None") >= 4


def test_история_без_объекта_отвечает_честным_отказом() -> None:
    body = _fn(GROWTH, "async def seo_history(")
    assert "404" in body
    assert "Unauthorized" in body


def test_неудачная_запись_не_роняет_разбор() -> None:
    body = _fn(GROWTH, "async def seo_analyze(")
    assert "except Exception" in body
    assert '"saved"' in body


def test_экран_шлёт_объект_вместе_с_разбором() -> None:
    body = _js_fn("async function runSeoAnalyze(")
    assert "payload.entity_type" in body
    assert "payload.entity_id" in body


def test_экран_говорит_записалась_ли_проверка() -> None:
    body = _js_fn("async function runSeoAnalyze(")
    assert "d.saved" in body
    assert "В историю записать не удалось" in body


def test_экран_показывает_историю_и_ход_дела() -> None:
    body = _js_fn("async function loadSeoHistory(")
    assert "/api/miniapp/seo/history" in body
    assert "_seoTrend(" in body
    trend = _js_fn("function _seoTrend(")
    assert "без перемен" in trend


def test_выбор_объекта_не_живёт_в_странице_первого_открытия() -> None:
    page = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert "seoEntBox" not in page
    assert "seoHistory" not in page
    assert "_seoMount()" in _js_fn("function openSeoObj(")
