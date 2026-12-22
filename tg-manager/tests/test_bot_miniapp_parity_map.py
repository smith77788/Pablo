"""Карта «действие бота → мини-апп» (эпик S3) строится и различает итоги.

Карта (deploy/scripts/bot_miniapp_parity.py) — список кандидатов на перенос
из бота в мини-апп. Проверяем, что она строится на текущем коде и что
сравнивает действия по сути, а не по имени функции:

* удаление сделки CRM в боте идёт через db.delete_crm_deal, а в мини-аппе —
  прямым DELETE в маршруте; карта должна считать его выведенным;
* «Адрес агента» в мини-апп не выведен совсем (ни маршрута, ни экрана) —
  пока это так, карта показывает его как «нет», а не находит пару по имени.
"""
from __future__ import annotations

import importlib.util
import os
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


@pytest.fixture(scope="module")
def data():
    spec = importlib.util.spec_from_file_location(
        "bot_miniapp_parity", os.path.join(ROOT, "deploy", "scripts", "bot_miniapp_parity.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclass читает модуль по имени
    spec.loader.exec_module(mod)
    return mod, mod.build()


def _row(rows, module, handler):
    for r in rows:
        if r["module"] == module and r["handler"] == handler:
            return r
    raise AssertionError(f"{module}.{handler} нет в карте")


def test_the_map_reads_every_bot_handler_and_route(data):
    _mod, d = data
    assert d["routes"] > 1000 and d["routes_used"] > 1000
    assert len(d["rows"]) > 1500
    assert {r["status"] for r in d["rows"]} <= {"есть", "частично", "нет", "меню"}


def test_the_same_database_effect_counts_as_the_same_action(data):
    _mod, d = data
    assert _row(d["rows"], "crm", "cb_deal_delete")["status"] == "есть"


def test_a_feature_without_any_screen_is_reported_missing(data):
    mod, d = data
    js = mod.miniapp_js()
    if "agent_address" in js or "/api/miniapp/agent_addr" in js or "/api/miniapp/agent/address" in js:
        pytest.skip("адрес агента уже выведен в мини-апп")
    assert _row(d["rows"], "agent_address", "cb_pause")["status"] == "нет"


def test_the_markdown_lists_missing_actions(data):
    mod, d = data
    md = mod.to_md(d)
    assert "## Невыведенные и частично выведенные действия" in md
    assert "| Итог | Обработчиков |" in md
