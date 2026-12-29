"""Код страны по номеру: СНГ не должен падать в «другое».

Разбор по регионам (telegram_radar_aggregator, сегменты `phone_region`) берёт
страну из `_CALLING_CODES`. В таблице было 20 кодов, и Узбекистана среди них
не было: узбекские номера попадали в «другое», и разбор молчал ровно на том
рынке, ради которого он и нужен. Проверка держит СНГ на месте.
"""
from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def codes(monkeypatch_env=None):
    from services.account_manager import _CALLING_CODES
    return list(_CALLING_CODES)


@pytest.mark.parametrize("phone,iso", [
    ("+998991112233", "UZ"),
    ("+996770112233", "KG"),
    ("+992900112233", "TJ"),
    ("+993650112233", "TM"),
    ("+994501112233", "AZ"),
    ("+995551112233", "GE"),
    ("+374911112233", "AM"),
    ("+373601112233", "MD"),
    ("+77011112233", "KZ"),
    ("+79161112233", "RU"),
    ("+380671112233", "UA"),
])
def test_номер_узнаёт_свою_страну(phone, iso):
    from services.account_manager import _CALLING_CODES
    digits = "".join(ch for ch in phone if ch.isdigit())
    got = next((i for p, i in _CALLING_CODES if digits.startswith(p)), None)
    assert got == iso, f"{phone} определился как {got}"


def test_длинный_код_выигрывает_у_короткого(codes):
    # 998 и 7 оба начинаются не одинаково, а вот 77 (KZ) и 7 (RU) — да:
    # таблица обязана быть отсортирована от длинного к короткому.
    lens = [len(p) for p, _ in codes]
    assert lens == sorted(lens, reverse=True), (
        "короткий код встал раньше длинного — KZ определится как RU")


def test_коды_не_повторяются(codes):
    seen = [p for p, _ in codes]
    assert len(seen) == len(set(seen)), "один префикс дважды — страна зависит от порядка"
