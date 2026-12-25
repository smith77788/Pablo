"""Эргономика мини-аппа в настоящем браузере: зона нажатия и переполнение.

`tests/test_miniapp_tap_targets.py` читает таблицу стилей и ловит объявленный
размер. Но размер чаще получается из ВЁРСТКИ: строка легенды кольца в командном
центре — это `display:flex` с шрифтом 12px и отступом снаружи, и её высота
выходила 23 пикселя, хотя клик по ней открывает срез списка аккаунтов. В
объявленных стилях такого не видно.

Измеритель `deploy/scripts/check_tap_targets.mjs` это и мерит — и его не звал
НИКТО: ни тест, ни workflow. Поэтому девять зон ниже тридцати пикселей
(восемь строк командного центра и «Вставить шаблон» в массовой публикации)
прожили незамеченными. Приговор инструмента, который никто не запускает,
ничего не значит, поэтому он теперь под тестом.

ЧЕГО ЭТОТ ТЕСТ НЕ ДАЁТ. В CI он ПРОПУСКАЕТСЯ: в `.github/workflows/tests.yml`
нет ни Chromium, ни установки Playwright, и `skipif` ниже честно это
отрабатывает — ровно так же, как сосед `test_screen_modules_walk.py`. То есть
защита тут локальная: она держит руки того, кто правит мини-апп у себя, а не
рубеж в прогоне. Добавлять браузер в четыре шарда CI — решение с ценой за
пределами этой правки; пока его нет, запуск браузерных проверок перед пушем
записан в CLAUDE.md как часть цепочки.
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy" / "scripts" / "check_tap_targets.mjs"
_CHROME = (os.getenv("CHROME_BIN", ""),
           "/opt/pw-browsers/chromium-1194/chrome-linux/chrome",
           "/opt/pw-browsers/chromium/chrome-linux/chrome")
_PW = (os.getenv("PLAYWRIGHT_JS", ""),
       "/opt/node22/lib/node_modules/playwright/index.mjs")


def _missing() -> str | None:
    if not shutil.which("node"):
        return "нет node"
    if not any(p and pathlib.Path(p).exists() for p in _CHROME):
        return "нет Chromium (задайте CHROME_BIN)"
    if not any(p and pathlib.Path(p).exists() for p in _PW):
        return "нет Playwright (задайте PLAYWRIGHT_JS)"
    return None


pytestmark = pytest.mark.skipif(_missing() is not None, reason=str(_missing()))


def _run() -> dict:
    proc = subprocess.run(["node", str(SCRIPT)], cwd=str(ROOT),
                          capture_output=True, text=True, timeout=900)
    line = next((ln for ln in reversed(proc.stdout.splitlines())
                 if ln.startswith("JSON ")), None)
    assert line, f"измеритель не отдал итог: {proc.stdout[-500:]} {proc.stderr[-500:]}"
    return json.loads(line[5:])


def test_no_tap_zone_is_too_small_and_nothing_overflows():
    res = _run()
    # Знаменатель: без него «находок нет» не отличить от «ни один экран не
    # открылся». Открывашек без аргументов в приложении больше двухсот.
    assert res["ran"] >= 200, (
        f"обойдено всего {res['ran']} экранов из {res['opens']} — "
        "измеритель не доехал, и «находок нет» ничего не означает"
    )
    assert not res["errors"], f"сбои JS при обходе экранов: {res['errors']}"
    # Адреса переполнений лежат в своём списке. Раньше сообщение печатало
    # `worst` — агрегат МЕЛКИХ ЗОН, и при двух настоящих переполнениях
    # («📚 Библиотека» + «+ Создать» в шапке «Шаблонов», правый край 376px)
    # падение выглядело как «элементы вылезли за 360px: []». Пустой список
    # вместо адреса — это измеритель, по которому нечего чинить (14.12.2026).
    assert res["over"] == 0, f"элементы вылезли за 360px: {res.get('worst_over', [])[:6]}"
    assert res["taps"] == 0, (
        f"зоны нажатия ниже 30 пикселей (обойдено {res['ran']}): {res['worst'][:8]}"
    )


def test_the_measure_waits_longer_than_the_button_finishes_moving():
    """Мерить кнопку на полпути перехода — значит мерить собственный тайминг.

    Живой случай 14.12.2026: проверка выдавала то 0 «мелких зон», то 6, то 9 —
    между прогонами, в которых к вёрстке никто не прикасался. У кнопок при этом
    объявлен `min-height:30px` и высота ровно тридцать. Разгадка в том, что у
    `.chip` стоит `transition:all .2s`, а мерка срабатывала через 120 мс после
    открытия экрана: кнопка ещё ехала, высота была 29,6, строгий порог
    (`height < 30`) считал это находкой, а округление в отчёте печатало ту же
    кнопку как `h=30` — число, противоречащее собственной находке.

    Проверка причинная, а не по числу: пауза обязана быть ДЛИННЕЕ самого
    долгого перехода у кнопок. Ослаблять порог вместо паузы нельзя — запас
    спрятал бы и настоящую кнопку в 29 пикселей.

    Этот тест, в отличие от соседа выше, браузера не требует и в CI работает.
    """
    import re

    script = SCRIPT.read_text(encoding="utf-8")
    m = re.search(r"await sleep\((\d+)\);\s*\n\s*measure\('fn:'", script)
    assert m, "в обходе открывашек больше нет паузы перед меркой"
    waits_ms = int(m.group(1))

    css = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")
    longest_s = 0.0
    for rule in re.finditer(r"\.(?:chip|btn|lf-chip)[^{}]*\{([^}]*)\}", css):
        for dur in re.finditer(r"transition:[^;}]*?([\d.]+)s", rule.group(1)):
            longest_s = max(longest_s, float(dur.group(1)))
    assert longest_s > 0, (
        "в стилях кнопок не нашлось ни одного перехода — разбор сломан, и "
        "проверка паузы стала пустой")

    assert waits_ms > longest_s * 1000, (
        f"мерка ждёт {waits_ms} мс, а кнопка едет {longest_s * 1000:.0f} мс: "
        "высота меряется на полпути, и число «мелких зон» снова будет гулять "
        "от прогона к прогону без единой правки в вёрстке")
