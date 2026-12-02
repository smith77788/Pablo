"""Один список аккаунтов: причины пульса встроены в штатные строки."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCREEN = (ROOT / "mini_app/screens/accounts_list.js").read_text(encoding="utf-8")
TABLE = (ROOT / "mini_app/screens/fleet_tools.js").read_text(encoding="utf-8")


def test_accounts_does_not_fetch_or_build_a_second_fleet_list():
    for duplicate in ("loadFleetPulse", "_fpRender", "_fpEnsure", "FP_ROWS", "fpList", "fpStats", "/fleet/pulse"):
        assert duplicate not in SCREEN
    assert "Пульс парка" not in SCREEN


def test_reasons_are_shared_by_mobile_and_desktop_rows():
    assert "accVerdictReason(a.verdict)" in SCREEN
    assert "accVerdictReason(a.verdict)" in TABLE
    assert "esc(a.verdict.reason)" in SCREEN and "esc(a.verdict.reason)" in TABLE


def test_ready_accounts_keep_their_operation_restriction_hint():
    helper = SCREEN[SCREEN.index("function accVerdictReason("):SCREEN.index("function accStatusOf(")]
    assert "verdict.reason !== 'готов к действиям'" in helper


def test_existing_careful_mode_does_not_depend_on_the_removed_list():
    assert "fsLoadCareful();" in SCREEN
    assert "const cb = _accSafetyEnsure();" in SCREEN
    assert "/api/miniapp/fleet/safety" in SCREEN
