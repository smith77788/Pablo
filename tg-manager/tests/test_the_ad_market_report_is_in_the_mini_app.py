"""«Сколько стоит реклама в моей нише» мини-апп не отвечал.

РАЗРЫВ. `ad_intelligence.get_market_report` отвечает на вопрос, с которого
начинается закупка рекламы: сколько в нише стоит размещение В СРЕДНЕМ, какие
каналы в ней лучшие по качеству и кто в ней вообще покупает рекламу за
последний месяц. Дверь к отчёту была ОДНА, в боте
(`bot/handlers/ad_intelligence_hub.py`).

Экран разведки в мини-аппе показывал СПИСКИ — каналы, рекламодатели,
объявления, — то есть строки по одной, с ценой у каждой. Ни одной цифры ПО
НИШЕ там не было: «дорого или нормально» владелец сказать не мог, не пролистав
список глазами и не посчитав среднее в голове. А решение здесь — про деньги.

ЧТО СТАЛО. `GET /api/miniapp/ad_intel/market` и вкладка «📈 Рынок» на том же
экране: средняя цена по нише, лучшие площадки и кто в нише покупает за 30
дней. Ниши — чипами, из своих же строк.

ПОЧЕМУ СЧИТАЕТ ДВИЖОК. Средняя цена и топ по нише — его запросы. Второй их
источник расходился бы с ботом на первом же изменении формулы цены, а цена
здесь — то, по чему владелец решает, платить или нет.

ПОЧЕМУ НИШИ ИЗ СВОИХ СТРОК. Предложить нишу, которой нет ни в одном
просканированном канале, значит обещать пустой отчёт.
"""
from __future__ import annotations

import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_function, api_routes, miniapp_html  # noqa: E402

HTML = miniapp_html()
SCREEN = (ROOT / "mini_app" / "screens" / "ad_intel.js").read_text(encoding="utf-8")
ENGINE = (ROOT / "services" / "ad_intelligence.py").read_text(encoding="utf-8")
HANDLER = api_function("ad_intel_market")


def _market() -> str:
    i = SCREEN.index("async function adIntelMarketLoad(")
    return SCREEN[i:]


def test_the_door_exists():
    assert "/api/miniapp/ad_intel/market" in api_routes(), (
        "отчёт по рынку снова только в боте")


def test_the_report_is_computed_by_the_engine():
    assert "_ai.get_market_report(pool, uid, niche)" in HANDLER, (
        "отчёт считается не движком — второй источник цены, по которой "
        "владелец решает, платить или нет")
    assert "async def get_market_report(" in ENGINE
    assert "AVG(ad_price_est)" not in HANDLER, (
        "обработчик считает среднюю цену сам, минуя движок")


def test_the_niches_come_from_the_owners_own_rows():
    assert "FROM ad_placements, unnest(niches)" in HANDLER, (
        "ниши берутся не из своих строк — экран предложит нишу, по которой "
        "отчёт пуст")
    assert "WHERE owner_id=$1" in HANDLER, (
        "ниши собираются по всей таблице — это чужие каналы")


def test_the_niche_is_validated():
    assert "validate_string(request.query.get(\"niche\")" in HANDLER, (
        "ниша из адреса уходит в запрос без проверки длины")


def test_the_average_price_is_the_main_number():
    """Ради неё отчёт и открывают."""
    body = _market()
    assert "Средняя цена размещения" in body
    assert "d.avg_price" in body
    i = body.index("d.avg_price")
    j = body.index("Лучшие площадки") if "Лучшие площадки" in body else len(body)
    assert i < j, "средняя цена показана после списка каналов"


def test_an_empty_report_says_why_it_is_empty():
    body = _market()
    assert "По этой нише данных нет" in body, (
        "пустой отчёт показан пустотой")
    assert "Снимите фильтр" in body, (
        "не сказано, что пусто из-за фильтра по нише, а не из-за отсутствия "
        "каналов вовсе")
    assert "errHtml(" in body, "сбой запроса не отличается от «данных нет»"


def test_the_repeat_buyer_signal_is_explained():
    """Повтор — главный честный сигнал площадки (`placement_signals`)."""
    body = _market()
    assert "Вернувшийся рекламодатель" in body, (
        "список покупателей показан без того, почему он важен")


def test_the_tab_is_reachable_and_has_no_dead_controls():
    assert "data-tab=\"market\"" in HTML, "вкладки нет"
    assert 'id="adIntelMarket"' in HTML, "контейнера вкладки нет в разметке"
    i = SCREEN.index("function adIntelShowTab(")
    show = SCREEN[i:SCREEN.index("function adIntelTab(", i)]
    assert "market:'adIntelMarket'" in show, (
        "вкладка не переключается — её контейнер не показывается никогда")
    assert "tab === 'market' ? 'none'" in show, (
        "поле поиска осталось на вкладке-сводке: оно не применяется ни к "
        "чему, то есть предлагает действие, которое ничего не делает")
    assert "market: []" in SCREEN, (
        "у сводки список сортировок не пуст — select покажет чужие варианты")
    i = SCREEN.index("async function adIntelLoad(")
    assert "if (tab === 'market')" in SCREEN[i:i + 300], (
        "загрузка рынка не вызывается — вкладка пуста всегда")


def test_the_channels_in_the_report_open_their_card():
    body = _market()
    assert "openAdChannel(" in body, (
        "лучшие площадки не открываются — сводка стала чисто смотровой")
