"""Каналы уведомлений: пауза/включение прямо из списка. Чтобы временно заглушить
канал уведомлений, раньше надо было открыть его в редакторе, снять галочку
«Включён» и сохранить. Теперь на каждой строке маршрута есть кнопка ⏸/▶,
которая шлёт тот же маршрут с перевёрнутым флагом enabled в ту же ручку
сохранения (upsert по id) — без открытия редактора.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NR = (ROOT / "mini_app/screens/notify_routes.js").read_text(encoding="utf-8")


def _fn(name):
    m = re.search(r"\n(?:async )?function " + name + r"\([\s\S]*?\n}\n", NR)
    assert m, name
    return m.group(0)


def test_list_row_has_quick_toggle_button():
    body = _fn("_nrRenderList")
    assert "nrouteQuickToggle(" in body
    # кнопка не открывает редактор строки
    assert 'onclick="nrouteOpen(' in body
    assert 'aria-label=' in body
    assert '<div class="li tap" onclick' not in body
    # иконка зависит от текущего состояния
    assert "r.enabled ? '⏸' : '▶'" in body


def test_quick_toggle_flips_enabled_via_same_endpoint():
    body = _fn("nrouteQuickToggle")
    assert "_nrWrite('', 'POST'" in body
    assert "/api/miniapp/notify_routes'" in _fn("_nrWrite")
    assert "enabled: !r.enabled" in body
    assert "_nrLoad()" in body
