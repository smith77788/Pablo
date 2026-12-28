"""«Проверка номеров» снова открывается из «Разделов».

РАЗРЫВ (28.06.2026 — 26.12.2026). Экран проверки номеров (есть ли номера в
Telegram и чьи это аккаунты) и его ручка работали, а единственную строку,
которая его открывала, удалила правка цен подписки (021563584). Полгода
функция была в коде и недостижима из мини-аппа. Нашёл её геном, когда
научился проходить через вкладки нижней панели и окна: поле ввода номеров
осталось без пути из видимых разделов.
"""
from __future__ import annotations

import importlib.util
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
_PATH = ROOT / "deploy" / "scripts" / "functional_genome.py"
_spec = importlib.util.spec_from_file_location("functional_genome_phone", _PATH)
fg = importlib.util.module_from_spec(_spec)
sys.modules["functional_genome_phone"] = fg
_spec.loader.exec_module(fg)


def test_the_tile_is_in_the_catalogue_and_reaches_the_screen():
    cur = fg.scan()["features"]
    tile = cur["tile:Проверка номеров"]
    assert tile["entry"] == "openPhoneChecker()" and tile["where"] == "Разделы → Аудитория"
    assert tile["depth"] == 0 and "s-phonechecker" in tile["screens"]
    assert cur["control:phoneCheckInput"].get("depth") is not None, "поле номеров достижимо"


def test_the_search_finds_it_by_plain_words():
    html = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")
    words = html.split("'Проверка номеров':'", 1)[1].split("'", 1)[0]
    for w in ("телефон", "номер", "телеграм"):
        assert w in words


def test_fields_of_a_window_belong_to_the_window():
    """Поле окна настроек не приписывается экрану, который стоит перед окном."""
    cur = fg.scan()["features"]
    assert cur["control:vsetDel"]["where"] == "mo-vault-settings"
    assert cur["control:bs-text"]["where"] == "mo-bc-schedule"
    assert cur["control:bs-text"].get("depth") is not None, "окно расписания рассылки достижимо"
