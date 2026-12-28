"""Сторож функционального генома: ни одна возможность не исчезает молча.

Правило владельца (миссия 25.12.2026): упрощать взаимодействие, а не
функциональность; без его прямого разрешения не удалять модули, функции,
точки входа и не прятать функции без понятного способа их найти.

Реестр `functional_genome.json` собран из кода (`deploy/scripts/functional_genome.py`).
Здесь он сверяется с кодом на каждом прогоне:

* возможность из реестра не пропала из кода;
* в неё по-прежнему можно войти из видимых разделов, и не глубже, чем было
  (+1 шаг на перестановку). Свёрнутый по умолчанию блок главной видимым
  корнем не считается — туда 06.12.2026 и спряталось Хранилище;
* ручки API, к которым ходит её экран, зарегистрированы;
* новая плитка, вкладка, кнопка или команда записана в реестр.

Как чинить красное:
* случайная потеря — вернуть дверь или ручку;
* осознанное слияние или удаление с разрешения владельца — пометить запись
  `"retired": "<почему, кто разрешил, чем заменено>"` и пересобрать:
  python deploy/scripts/functional_genome.py --write
* дверь осознанно глубже, вход только изнутри, ИИ только локальный — поле
  `"accepted": "<почему, кто разрешил>"` у записи и пересборка (разрешение
  разовое, уходит в accepted_log). Пересборка без пометки потерю не сотрёт.
* новая возможность — просто пересобрать той же командой.
"""
from __future__ import annotations

import importlib.util
import pathlib
import sys

import pytest

_PATH = pathlib.Path(__file__).resolve().parents[1] / "deploy" / "scripts" / "functional_genome.py"
_spec = importlib.util.spec_from_file_location("functional_genome", _PATH)
fg = importlib.util.module_from_spec(_spec)
sys.modules["functional_genome"] = fg
_spec.loader.exec_module(fg)


@pytest.fixture(scope="module")
def state():
    src = fg.Source()
    return fg.load(), fg.scan(), src.depths()


def test_the_scanner_sees_the_product(state):
    """Самопроверка: слепой сканер сделал бы все проверки ниже зелёными зря."""
    _, cur, depths = state
    kinds = {}
    for f in cur["features"].values():
        kinds[f["kind"]] = kinds.get(f["kind"], 0) + 1
    assert kinds.get("catalogue_tile", 0) > 60, kinds
    assert kinds.get("module_tab", 0) > 30, kinds
    assert kinds.get("bot_command", 0) > 50, kinds
    assert len(depths) > 300, "обход от видимых разделов почти ничего не нашёл"
    vault = cur["features"].get("tile:Хранилище")
    assert vault and vault["depth"] == 0 and "/api/miniapp/vault/dialogs" in vault["api"]


def test_nothing_recorded_was_lost(state):
    rec, cur, depths = state
    d = fg.diff(rec, cur, depths)
    assert not d["lost"], (
        "возможности пропали — вернуть или пометить retired с разрешением владельца "
        "(пересборка --write потерю не сотрёт):\n  "
        + "\n  ".join(d["lost"]))


def test_nothing_recorded_was_buried(state):
    rec, cur, depths = state
    d = fg.diff(rec, cur, depths)
    assert not d["buried"], (
        "до возможностей стало дальше идти из видимых разделов — так пропало "
        "Хранилище. Вернуть дверь или записать разрешение владельца полем "
        "\"accepted\": \"<почему, кто разрешил>\":\n  " + "\n  ".join(d["buried"]))


def test_every_recorded_route_is_still_served(state):
    rec, cur, depths = state
    d = fg.diff(rec, cur, depths)
    assert not d["no_api"], "экран ходит в ручку, которой нет:\n  " + "\n  ".join(d["no_api"])


def test_the_registry_is_complete(state):
    rec, cur, depths = state
    d = fg.diff(rec, cur, depths)
    assert not d["unrecorded"], (
        "новые возможности не записаны в геном — python deploy/scripts/functional_genome.py "
        "--write:\n  " + "\n  ".join(d["unrecorded"]))
    assert not d["bad_retired"], "\n".join(d["bad_retired"])


def test_the_guard_catches_the_vault_regression(state):
    """Тот самый случай 06.12.2026: плитку убрали в свёрнутый блок, а открывашка
    осталась доступна только через условные подсказки — на 2 шага глубже."""
    _, _, depths = state
    old = {"features": {"home:Хранилище": {"kind": "home_tile", "title": "Хранилище",
                                            "opener": "openVault", "depth": 0}}}
    hidden = dict(depths, openVault=2)
    assert fg.diff(old, {"features": {}}, hidden)["buried"], "спрятанную функцию не заметили"
    moved = dict(depths, openVault=1)
    assert not fg.diff(old, {"features": {}}, moved)["buried"], (
        "дверь переехала в «Разделы» рядом — это не потеря")
    gone = {k: v for k, v in depths.items() if k != "openVault"}
    assert fg.diff(old, {"features": {}}, gone)["lost"], "недоступную функцию не заметили"
