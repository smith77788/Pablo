"""«Куда вложить бюджет» есть на экране, а не только в боте.

Разведка рекламы умела считать ROI и отбирать каналы под бюджет —
`ad_intelligence.get_recommendations`, и её звал ТОЛЬКО бот
(`bot/handlers/ad_intelligence_hub.py`). На экране мини-аппа были сортировки
«по качеству» и «сначала дешёвые» ПО ОТДЕЛЬНОСТИ: наверху оказывались и
дорогой хороший канал, и дешёвый никакой, а вопрос «куда вложить сто тысяч»
владелец считал в голове по странице из тридцати строк.

Сделано не вторым списком, а двумя добавками к живому: сортировка `roi`
(качество на рубль, та же формула, что у рекомендаций) и потолок цены
`budget` — в том же `list_channels`, значит с тем же поиском, нишами,
страницами и выгрузкой.

Отдельно закреплено: канал без оценки цены в бюджетный срез НЕ попадает —
обещать «влезает в бюджет» там, где цены нет, значит врать; и потолок
прижимается к int4, иначе `?budget=99999999999999` давал пятисотку вместо
пустого среза.
"""
from __future__ import annotations

import inspect
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AI = (ROOT / "services" / "ad_intelligence.py").read_text(encoding="utf-8")
JS = (ROOT / "mini_app" / "screens" / "ad_intel.js").read_text(encoding="utf-8")


def test_roi_sort_exists_and_comes_from_the_closed_list():
    from services.ad_intelligence import CHANNEL_SORTS

    assert "roi" in CHANNEL_SORTS
    expr = CHANNEL_SORTS["roi"]
    # качество делится на цену — иначе это не выгода, а просто качество
    assert "quality_score /" in expr
    assert "ad_price_rub" in expr and "ad_price_est" in expr
    # ноль в делителе невозможен
    assert "GREATEST(" in expr and ", 1)" in expr
    assert "DESC" in expr


def test_the_budget_is_a_parameter_of_the_live_list():
    from services.ad_intelligence import list_channels

    assert "budget_rub" in inspect.signature(list_channels).parameters


def test_unpriced_channels_stay_out_of_a_budget_slice():
    m = re.search(r"async def list_channels\(.*?\n(.*?)\n(?:async def |def )", AI,
                  re.DOTALL)
    assert m, "list_channels не найдена"
    body = m.group(1)
    assert "COALESCE(NULLIF(ad_price_rub, 0), ad_price_est, 0) > 0" in body, (
        "канал без оценки цены снова попадает в срез «влезает в бюджет»")
    assert "min(int(budget_rub), 2_000_000_000)" in body, (
        "потолок не прижат к int4 — большое число уронит связывание")
    # фильтр уходит параметром, а не склейкой строки
    assert "args.append(min(int(budget_rub)" in body


def test_the_route_passes_the_budget_through():
    # Источник ручки — через общую дверь: привязка к пути монолита ослепла бы
    # при первом же выносе блока разведки в свой модуль.
    from tests.miniapp_source import api_function

    body = api_function("ad_intel_channels")
    assert 'budget_rub=_q_int(request, "budget", 0)' in body


def test_the_screen_offers_the_budget_and_the_roi_sort():
    assert "['roi','💡 Выгоднее на рубль']" in JS
    assert "ADI_BUDGETS" in JS and "до 100 000 ₽" in JS
    # свой потолок спрашивается, а не только готовые ступени
    assert "adIntelBudgetAsk" in JS and "askPrompt(" in JS
    # уходит в запрос
    assert "p.set('budget'" in JS
    # введя бюджет, владелец получает именно ответ на свой вопрос
    m = re.search(r"function adIntelSetFilter\([^)]*\)\s*\{(.*?)\n\}", JS, re.DOTALL)
    assert m
    assert "_adi.sort = 'roi'" in m.group(1), (
        "бюджет сузил список, но сортировка осталась по качеству")


def test_the_budget_is_clamped_on_the_screen_too():
    m = re.search(r"async function adIntelBudgetAsk\(\)\s*\{(.*?)\n\}", JS, re.DOTALL)
    assert m
    body = m.group(1)
    assert "2000000000" in body
    assert "Math.max(0" in body
    # отмена ввода НЕ сбрасывает фильтр в ноль
    assert "if (v === null) return;" in body
