"""В журнале самопочинок владельцу не показывают английский код.

НАХОДКА. Движок самовосстановления пишет в `recovery_events` коды действий —
`cooldown`, `resume`, `fail`, `report_unavailable`. Словарь на экране знал
лишь часть из них, а остальное показывал «как есть»: владелец, который по
требованию проекта НЕ понимает английского, читал в журнале «resume» и
«fail». Слова теперь лежат рядом с кодами, а этот сторож падает, как только
появится код без слов.

Сторож смотрит ИСХОДНИК движка, а не живую базу: код, который ещё ни разу не
сработал, всё равно однажды попадёт владельцу на экран.

Замыслы 3, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "services" / "recovery_engine.py"
SRC = ENGINE.read_text("utf-8")


def _codes() -> set[str]:
    """Коды действий из исходника: аргументы action= и SQL-вставки журнала."""
    found: set[str] = set()
    tree = ast.parse(SRC)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            for kw in node.keywords:
                if kw.arg == "action" and isinstance(kw.value, ast.Constant) \
                        and isinstance(kw.value.value, str):
                    found.add(kw.value.value)
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) \
                and isinstance(node.value.value, str):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id.endswith("action_name"):
                    found.add(node.value.value)
    # Коды, которые вставляет сам SQL: 'report_unfinished' в строке INSERT.
    for m in re.finditer(r"r\.action='([a-z_]+)'", SRC):
        found.add(m.group(1))
    return {c for c in found if c}


def test_est_chto_proveryat():
    codes = _codes()
    assert len(codes) >= 5, f"сторож перестал находить коды: {codes}"
    assert "report_unfinished" in codes


def test_u_kazhdogo_koda_est_russkie_slova():
    from services import recovery_engine as rec
    missing = sorted(c for c in _codes() if c not in rec.ACTION_RU)
    assert not missing, ("эти коды самопочинок владелец увидит по-английски: "
                         + ", ".join(missing))


def test_slova_ne_na_latinice():
    from services import recovery_engine as rec
    bad = sorted(k for k, v in list(rec.ACTION_RU.items()) + list(rec.TYPE_RU.items())
                 if re.search(r"[A-Za-z]", v))
    assert not bad, f"слова для владельца с латиницей: {bad}"


def test_neizvestnyi_kod_govorit_pravdu_a_ne_molchit():
    from services import recovery_engine as rec
    out = rec.action_ru("teleport_the_proxy")
    assert "неизвестное действие" in out and "teleport_the_proxy" in out
    assert rec.action_ru("") == "действие не записано"
    assert rec.type_ru("") == "узел"


def test_vidy_uzlov_tozhe_perevedeny():
    from services import recovery_engine as rec
    kinds = set(re.findall(r'recovery_type="([a-z_]+)"', SRC))
    kinds |= set(re.findall(r"recovery_type='([a-z_]+)'", SRC))
    missing = sorted(k for k in kinds if k not in rec.TYPE_RU)
    assert not missing, f"вид узла без слов: {missing}"
