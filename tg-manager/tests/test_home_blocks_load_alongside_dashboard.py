"""Сводка и онбординг не ждут закрытые панели, открытые панели читаются отдельно."""
from tests.miniapp_source import js_function, miniapp_html


def test_start_keeps_visible_blocks_independent():
    home = js_function("loadHome")
    for call in ("loadOnboarding()", "loadSummary()"):
        assert home.count(call) == 1
        assert home.index(call) < home.index("refreshOpenHomePanels()")
    # Полоса Хранилища стоит В ЭТОМ списке намеренно: её контейнер лежит
    # ВНУТРИ секции проектов, поэтому её наполняет раскрытие секции, а не
    # старт главной (14.12.2026, решение канона — слияние двух веток).
    for call in ("loadHomeMetrics()", "loadHomeProjects()",
                 "loadOrganismPulse()", "vaultPromoHome()"):
        assert call not in home


def test_optional_panels_wait_for_open_disclosure():
    panels = js_function("refreshOpenHomePanels")
    for call in ("loadHomeMetrics()", "loadHomeProjects()",
                 "loadOrganismPulse()", "vaultPromoHome()"):
        assert panels.count(call) == 1
    assert "addEventListener('toggle'" in panels
    lazy = js_function("refreshHomePanel")
    assert lazy.index("!fold.open") < lazy.index("await loader()")


def test_a_panel_loader_writes_only_into_its_own_panel():
    """Почему эти вызовы нельзя звать со старта: их разметке негде показаться.

    Контейнеры ленивых грузчиков лежат ВНУТРИ свёрнутых `<details>`
    главной: прямой вызов со старта тратил бы запрос и писал разметку в
    невидимый блок, а при раскрытии секции тот же запрос уходил бы второй раз.
    Проверка структурная: списки выше легко пополнить, а причину — забыть.
    """
    html = miniapp_html()
    i = html.index('id="homeProjectsFold"')
    end = html.index("</details>", i)
    assert 'id="homeProjects"' in html[i:end], (
        "#homeProjects больше не внутри секции — пересмотрите, кто его грузит")
    assert 'id="vaultPromo"' in html[i:end], (
        "предложение Хранилища вынесли из секции — тогда его обязан грузить "
        "старт главной, а не раскрытие секции")
