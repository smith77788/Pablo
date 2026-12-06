"""Сводка и онбординг не ждут закрытые панели, открытые панели читаются отдельно."""
from tests.miniapp_source import js_function


def test_start_keeps_visible_blocks_independent():
    home = js_function("loadHome")
    for call in ("loadOnboarding()", "loadSummary()"):
        assert home.count(call) == 1
        assert home.index(call) < home.index("refreshOpenHomePanels()")
    for call in ("loadHomeMetrics()", "loadHomeProjects()", "loadOrganismPulse()", "vaultPromoHome()"):
        assert call not in home


def test_optional_panels_wait_for_open_disclosure():
    panels = js_function("refreshOpenHomePanels")
    for call in ("loadHomeMetrics()", "loadHomeProjects()", "loadOrganismPulse()", "vaultPromoHome()"):
        assert panels.count(call) == 1
    assert "addEventListener('toggle'" in panels
    lazy = js_function("refreshHomePanel")
    assert lazy.index("!fold.open") < lazy.index("await loader()")
