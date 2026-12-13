"""Сводка и онбординг не ждут закрытые панели, открытые панели читаются отдельно."""
from tests.miniapp_source import js_function, miniapp_html


def test_start_keeps_visible_blocks_independent():
    home = js_function("loadHome")
    # Полоса Хранилища стоит ЗДЕСЬ намеренно: её контейнер — на самом экране,
    # а не внутри свёрнутой секции, поэтому её наполняет старт главной.
    for call in ("loadOnboarding()", "loadSummary()", "vaultPromoHome()"):
        assert home.count(call) == 1
        assert home.index(call) < home.index("refreshOpenHomePanels()")
    for call in ("loadHomeMetrics()", "loadHomeProjects()", "loadOrganismPulse()"):
        assert call not in home


def test_optional_panels_wait_for_open_disclosure():
    panels = js_function("refreshOpenHomePanels")
    for call in ("loadHomeMetrics()", "loadHomeProjects()", "loadOrganismPulse()"):
        assert panels.count(call) == 1
    assert "vaultPromoHome()" not in panels, (
        "полоса Хранилища грузилась бы дважды: её контейнер не внутри секции")
    assert "addEventListener('toggle'" in panels
    lazy = js_function("refreshHomePanel")
    assert lazy.index("!fold.open") < lazy.index("await loader()")


def test_a_panel_loader_writes_only_into_its_own_panel():
    """Почему эти вызовы нельзя звать со старта: их разметке негде показаться.

    Контейнеры ленивых грузчиков лежат ВНУТРИ свёрнутых `<details>`
    главной: прямой вызов со старта тратил бы запрос и писал разметку в
    невидимый блок, а при раскрытии секции тот же запрос уходил бы второй раз.
    И обратное: полоса-ПРЕДЛОЖЕНИЕ обязана быть СНАРУЖИ, иначе «место на
    главной» видно только тому, кто раскроет секцию, — ровно так полоса
    «подключите Хранилище» и жила. Проверка структурная: списки выше легко
    пополнить, а причину — забыть.
    """
    html = miniapp_html()
    i = html.index('id="homeProjectsFold"')
    end = html.index("</details>", i)
    assert 'id="homeProjects"' in html[i:end], (
        "#homeProjects больше не внутри секции — пересмотрите, кто его грузит")
    assert 'id="vaultPromo"' not in html[i:end], (
        "предложение Хранилища снова внутри свёрнутой секции — его не увидит "
        "никто, кто её не раскрыл")
    assert html.index('id="vaultPromo"') < i, (
        "полоса-предложение обязана стоять до секции, а не после неё")
