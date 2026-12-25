"""Живой обход модулей с вкладками в настоящем браузере.

Разметку и реестр SCREEN_MODULES проверяет `test_merged_modules.py`, но
вкладка ломается и там, где текстом не видно: экран, собранный из JS, не
нарисовал полоску; open-функция открыла не тот экран; переключение
положило вкладку поверх, и «назад» перебирает их по одной. Скрипт
`deploy/scripts/screen_modules_walk.mjs` нажимает каждую вкладку каждого
модуля и сверяет стек, шапку и подсветку.
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy" / "scripts" / "screen_modules_walk.mjs"
_CHROME = (os.getenv("CHROME_BIN", ""), "/opt/pw-browsers/chromium-1194/chrome-linux/chrome",
           "/opt/pw-browsers/chromium/chrome-linux/chrome")
_PW = (os.getenv("PLAYWRIGHT_JS", ""), "/opt/node22/lib/node_modules/playwright/index.mjs")


def _missing() -> str | None:
    if not shutil.which("node"):
        return "нет node"
    if not any(p and pathlib.Path(p).exists() for p in _CHROME):
        return "нет Chromium (задайте CHROME_BIN)"
    if not any(p and pathlib.Path(p).exists() for p in _PW):
        return "нет Playwright (задайте PLAYWRIGHT_JS)"
    return None


pytestmark = pytest.mark.skipif(_missing() is not None, reason=str(_missing()))


def _first(paths: tuple[str, ...]) -> str:
    return next(p for p in paths if p and pathlib.Path(p).exists())


def test_every_module_tab_opens_its_screen_and_does_not_stack():
    # Скрипту передаём найденные пути: иначе без экспортированных
    # PLAYWRIGHT_JS/CHROME_BIN проверка «не пропускать» прошла бы, а сам
    # обход упал бы на импорте playwright.
    env = {**os.environ, "PLAYWRIGHT_JS": _first(_PW), "CHROME_BIN": _first(_CHROME),
           "PYTHON": sys.executable}
    proc = subprocess.run(["node", str(SCRIPT)], cwd=str(ROOT), env=env,
                          capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, proc.stderr[-1600:]
    out = proc.stdout.strip()
    assert out, f"обход ничего не вернул: {proc.stderr[-800:]}"
    res = json.loads(out.splitlines()[-1])
    assert set(res["factoryModuleLoads"]) == {320, 390}, res
    assert not res["errors"], f"сбои JS при переключении вкладок: {res['errors'][:5]}"
    # Самопроверка сравнения подписей. Шапка экрана не равна подписи модуля
    # побуквенно: modernizeChrome снимает ведущий эмодзи, и строгое сравнение
    # объявляло сломанными 46 исправных вкладок из 48 (14.12.2026). Теперь
    # сравнение идёт по тому же правилу, а правило проверяется на заведомо
    # здоровой и заведомо чужой паре — иначе «находок нет» означало бы только,
    # что сравнение всегда истинно.
    check = res.get("self_check") or {}
    assert check.get("same") and check.get("diff"), (
        f"сравнение подписей слепо: {check}")
    # Экраны, подгружающие свой ES-модуль из /miniapp/…, по file:// не
    # открываются вовсе — это ограничение стенда, а не поведение вкладки.
    # Держим его отдельным списком и под замком: новая недостижимая вкладка
    # обязана быть замечена, а не растворена среди настоящих находок.
    # 14.12.2026, слияние с канонной веткой: список опустел. Вкладки фабрики
    # каналов и групп раньше тянули свой ES-модуль по `/miniapp/…`, какого
    # адреса по file:// нет; канонная ветка их переписала, и обход теперь
    # доезжает до обеих. Замок опускается до пустого списка тем же коммитом —
    # иначе он перестанет замечать НОВУЮ недостижимую вкладку.
    assert [(u["mod"], u["key"]) for u in res.get("unreachable", [])] == [], (
        "список вкладок, недостижимых по file://, изменился: "
        + json.dumps(res.get("unreachable"), ensure_ascii=False))
    assert not res["bad"], "вкладки ведут себя не так:\n" + json.dumps(res["bad"], ensure_ascii=False, indent=1)
