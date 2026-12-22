"""Карта «действие бота → мини-апп» (эпик S3) строится и различает итоги.

Карта (deploy/scripts/bot_miniapp_parity.py) — список кандидатов на перенос
из бота в мини-апп. Проверяем, что она строится на текущем коде и что
сравнивает действия по сути, а не по имени функции:

* удаление сделки CRM в боте идёт через db.delete_crm_deal, а в мини-аппе —
  прямым DELETE в маршруте; карта должна считать его выведенным;
* шаблоны сообщений бота живут в message_templates, а мини-апп работает с
  asset_templates; удаление шаблона бота в мини-аппе не выведено — карта
  показывает «нет», хотя раздел «Шаблоны» в мини-аппе есть (пару по имени
  она не ищет); когда бот переходит на общую таблицу asset_templates
  (database/repos/templates.py), то же удаление уже считается выведенным;
* пауза «Адреса представителя» выведена через фасад sales_autopilot —
  карта засчитывает сервис на шаг глубже маршрута.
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


def test_same_name_without_same_storage_is_not_a_match(data):
    mod, d = data
    js = mod.miniapp_js()
    if "message_templates" in js:
        pytest.skip("шаблоны бота уже выведены в мини-апп")
    status = _row(d["rows"], "templates", "cb_template_delete")["status"]
    repo = os.path.join(ROOT, "database", "repos", "templates.py")
    if os.path.exists(repo) and "asset_templates" in open(repo, encoding="utf-8").read():
        # Бот перешёл на asset_templates (общая с мини-аппом таблица): хранилище
        # теперь одно, и удаление шаблона засчитывается по сути, а не по имени.
        assert status == "есть"
    else:
        assert status == "нет"


def test_a_service_behind_a_mini_app_facade_counts(data):
    _mod, d = data
    assert _row(d["rows"], "agent_address", "cb_pause")["status"] == "есть"


def test_the_markdown_lists_missing_actions(data):
    mod, d = data
    md = mod.to_md(d)
    assert "## Невыведенные и частично выведенные действия" in md
    assert "| Итог | Обработчиков |" in md
