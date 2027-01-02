"""Регресс: trust_score хранится в 0..1, а UI показывает проценты 0..100.

Баг «уровень здоровья у всех аккаунтов одинаковый ~1%»: display-эндпоинты
отдавали сырой trust_score (0..1) как процент и/или сравнивали 0..1-значение с
порогами 40/70 (как будто 0..100) — все аккаунты падали в «bad» с avg≈1.
Фикс: везде на UI-путях ROUND(COALESCE(trust_score,1.0)*100) и пороги на 0..1.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess

import pytest
from tests.miniapp_source import api_function, api_source, miniapp_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _api() -> str:
    return api_source()


def test_display_endpoints_scale_trust_to_percent():
    src = _api()
    # список/деталь/экспорт аккаунтов отдают trust как проценты 0..100
    assert src.count("ROUND(COALESCE(trust_score, 1.0) * 100) AS trust_score") >= 4
    # старый баг: сырой 0..1 отдавался как процент (дефолт 100 при 0..1-данных)
    assert "COALESCE(trust_score, 100) AS trust_score" not in src


def test_accounts_health_aggregate_uses_correct_scale():
    src = _api()
    # Здоровье командного центра берётся из единого пульса (средний балл
    # 0..1), а на экран уходит процентами 0..100. Своего расчёта по trust_score
    # там больше нет: он не видел банов из restriction_events
    # (tests/test_health_tiles_match_the_pulse_postgres.py).
    seg = api_function("dashboard_visual")
    assert "get_account_health_summary(pool, uid)" in seg
    assert "float(_avg) * 100" in seg
    # старый баг 0..1 как проценты не вернулся
    assert "AVG(COALESCE(trust_score,50))" not in src
    assert "COALESCE(trust_score,50) >= 70" not in src


def test_frontend_zero_trust_not_treated_as_100():
    html = miniapp_source()
    # trust=0 (нулевой траст) не должен становиться 100 из-за `||100` (0 — falsy)
    assert "Math.round(a.trust_score||100)" not in html
    # Нет оценки — нет и процентов: null больше не рисуется как 100%.
    assert "Math.round(a.trust_score):100" not in html
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js needed to exercise the renderer helper")
    match = re.search(r"function accountTrustPercent\(account\) \{[^}]+\}", html)
    assert match
    assert html.count("accountTrustPercent(a)") >= 3  # список, карточка, таблица флота
    script = match.group() + """
        const shown = [0, 30.2, null, -1, 101, NaN, ''].map(
            trust_score => accountTrustPercent({trust_score}));
        console.log(JSON.stringify(shown));
    """
    assert json.loads(subprocess.check_output([node, "-e", script], text=True)) == [
        0, 30, None, None, None, None, None,
    ]
