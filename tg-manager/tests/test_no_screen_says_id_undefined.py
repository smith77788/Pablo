"""Ни один экран не пишет «ID undefined».

Разговор, лид или участник могут прийти без числового номера (старые записи,
разобранная аудитория без id). Запасным именем было 'ID ' + номер, и при
отсутствующем номере человек читал «ID undefined» — то есть поломку, а не
безымянного собеседника.

Общего помощника для этого завести негде: он жил бы в index.html, которому
расти нельзя, а вызов функции из соседнего модуля ленивая нарезка не
гарантирует. Поэтому проверка сторожит КАЖДОЕ место поимённо.
"""
from __future__ import annotations

import re
from pathlib import Path

SCREENS = Path(__file__).resolve().parents[1] / "mini_app" / "screens"

# Каждое место, где номер служит запасным именем: файл и поле номера.
PLACES = (
    ("crm_inbox.js", "peer_user_id"),
    ("app_campaigns.js", "peer_user_id"),
    ("invite.js", "peer_user_id"),
    ("lead_desk.js", "tg_user_id"),
    ("sales_manager.js", "user_id"),
    ("app_complaints_audience.js", "tg_user_id"),
    ("app_contacts.js", "id"),
)


def _src(name: str) -> str:
    return (SCREENS / name).read_text("utf-8")


def test_запасное_имя_нигде_не_печатает_сырой_номер():
    bad = []
    for name, _field in PLACES:
        src = _src(name)
        # 'ID ' + x — только после проверки, что x вообще есть. Проверку видно
        # по Number(...) в той же строке или строкой выше.
        for m in re.finditer(r"'ID '\s*\+\s*([A-Za-z_][\w.]*)", src):
            line_start = src.rfind("\n", 0, m.start()) + 1
            window = src[max(0, line_start - 200):m.end()]
            if "Number(" not in window:
                bad.append(f"{name}: {m.group(0)}")
    assert not bad, (
        "сырой номер в запасном имени: при отсутствующем номере экран "
        f"напишет «ID undefined» — {bad}")


def test_у_каждого_места_есть_честное_запасное_имя():
    for name, _field in PLACES:
        assert "Без имени" in _src(name), name


def test_список_мест_не_отстал_от_кода():
    # Новое место с тем же запасным именем обязано попасть в список выше,
    # иначе проверка станет зелёной ни о чём.
    seen = {p.name for p in SCREENS.glob("*.js")
            if re.search(r"'ID '\s*\+", p.read_text("utf-8"))}
    assert seen <= {n for n, _ in PLACES}, (
        f"эти экраны тоже печатают номер запасным именем: {seen - {n for n, _ in PLACES}}")
