"""Регрессия: форма «Настройки ресурсов» гео-сети должна быть компактной.

Жалоба владельца на экран «Создать гео-сеть · 2 из 2 · Настройки ресурсов»:
«неудобно, непрактично и некомпактно». Две главные настройки — тип актива и
сколько ресурсов на город — стояли в разных местах длинной колонки, а
«Ресурсов на город» занимал отдельную строку во всю ширину.

Тест закрепляет компактную группировку: поля gpAssetType и gpPerCity стоят
рядом (в одной строке), и gpPerCity не задублирован отдельной строкой ниже.
"""
from __future__ import annotations

import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def test_asset_type_and_per_city_share_one_row():
    html = _read("mini_app/index.html")
    a = html.index('id="gpAssetType"')
    c = html.index('id="gpPerCity"')
    # Оба поля — в одном компактном блоке, а не на расстоянии пол-формы.
    assert abs(c - a) < 900, "gpPerCity не стоит рядом с gpAssetType (форма не компактна)"


def test_per_city_is_not_duplicated():
    html = _read("mini_app/index.html")
    assert html.count('id="gpPerCity"') == 1, "gpPerCity задублирован"


def test_per_city_still_updates_city_count():
    # Контракт экрана: смена числа пересчитывает охват городов.
    html = _read("mini_app/index.html")
    i = html.index('id="gpPerCity"')
    assert "gpUpdateCityCount()" in html[i:i + 200]
