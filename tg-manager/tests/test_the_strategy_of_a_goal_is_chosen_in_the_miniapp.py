"""Стратегию цели выбирают в мини-аппе, и прогноз считают честно.

Выбор стратегии (безопасная / сбалансированная / быстрая / масштабируемая)
жил только в боте (`cb_intent_strategy`). Мини-апп всегда записывал
«сбалансированную» и прогноза не показывал вовсе: настройка с реальным
влиянием на срок и риск для владельца не существовала (docs/INTENT.md,
замыслы 3 и 8).
"""
from __future__ import annotations

from pathlib import Path

from services import intent_planner as ip
from tests.miniapp_source import api_function, api_routes

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "growth_plan.js").read_text("utf-8")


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


def test_дверь_смены_стратегии_заведена() -> None:
    assert "/api/miniapp/intent/{iid}/strategy" in api_routes()


def test_чужая_цель_не_меняется() -> None:
    body = api_function("intent_strategy")
    # update_intent_strategy о чужой строке молчит — владельца обязан
    # проверить сам запрос get_intent, иначе «сохранено» будет неправдой.
    assert "db.get_intent(pool, iid, uid)" in body
    assert body.index("db.get_intent") < body.index("update_intent_strategy(pool")
    assert '_err("Цель не найдена", 404)' in body


def test_неизвестная_стратегия_не_записывается() -> None:
    body = api_function("intent_strategy")
    assert "_ip.STRATEGY_LABELS" in body, "список стратегий продублирован в ручке"
    assert body.index("STRATEGY_LABELS") < body.index("update_intent_strategy(pool")


def test_прогноз_пересчитывает_движок_а_не_ручка() -> None:
    body = api_function("intent_strategy")
    assert "_ip.forecast_execution(plan, strategy)" in body


def test_при_сборке_плана_прогноз_уже_есть() -> None:
    """Пустой прогноз в карточке читался бы как «нечего прогнозировать»."""
    body = api_function("intent_plan")
    assert "forecast_execution(plan, DEFAULT_STRATEGY)" in body


def test_карточка_отдаёт_стратегию_прогноз_и_выбор() -> None:
    body = api_function("intent_detail")
    assert '"strategy": row["strategy"]' in body
    assert '"forecast"' in body
    assert "_strategy_choices()" in body


def test_подписи_стратегий_берутся_из_движка() -> None:
    src = api_function("_strategy_choices")
    assert "STRATEGY_LABELS" in src and "STRATEGY_DESCRIPTIONS" in src
    # Копии списка в JS быть не должно: она разойдётся с движком.
    for key in ip.STRATEGY_LABELS:
        assert f"'{key}'" not in JS, f"ключ стратегии {key} вшит в экран"


def test_пустой_прогноз_не_рисуется_нулями() -> None:
    fn = _js_fn("function _ihForecastHtml(")
    assert "duration_minutes == null" in fn, "нули выглядели бы расчётом"


def test_после_смены_карточка_перечитывается_с_сервера() -> None:
    fn = _js_fn("async function setIntentStrategy(")
    assert "openIntentDetail(id)" in fn
    # Свой прогноз на экране считать нельзя — его считает движок.
    assert "risk_score" not in fn and "duration_minutes" not in fn


def test_сбой_сохранения_виден_и_возвращает_правду() -> None:
    fn = _js_fn("async function setIntentStrategy(")
    catch = fn[fn.index("} catch"):]
    assert "Стратегия не сохранена" in catch
    assert "openIntentDetail(id)" in catch, (
        "после сбоя чип остался бы выбранным, хотя в базе прежняя стратегия")
