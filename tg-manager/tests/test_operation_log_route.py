"""Регрессия: мёртвая кнопка «📋 Лог» в деталях операции.

Фронт (openOpDetail в mini_app/index.html) зовёт
`/api/miniapp/operation/{id}/log` с `.catch(()=>({logs:[]}))`, но маршрут не
был зарегистрирован в mini_app_api.py — 404 молча проглатывался, секция лога
ВСЕГДА была пустой. Тест фиксирует: маршрут зарегистрирован, хендлер читает
operation_log и скоупит доступ по owner_id (иначе утечка чужого лога по id).
"""
from __future__ import annotations

import re

from tests.miniapp_source import api_source


def test_operation_log_route_registered():
    src = api_source()
    assert re.search(
        r'add_get\(\s*["\']/api/miniapp/operation/\{op_id\}/log["\']\s*,\s*operation_log',
        src,
    ), "маршрут /api/miniapp/operation/{op_id}/log должен быть зарегистрирован"


def test_operation_log_handler_scopes_by_owner():
    src = api_source()
    m = re.search(r"async def operation_log\(.*?\n(.*?)async def ", src, re.DOTALL)
    assert m, "handler operation_log not found"
    body = m.group(1)
    # В одном снимке страница и счётчики читаются через один CTE владельца.
    # Реальный отказ чужому владельцу проверяет test_operation_detail_identity_postgres.
    assert "operation_queue WHERE id=$1 AND owner_id=$2" in body, (
        "operation_log должен проверять владение операцией по owner_id"
    )
    assert re.search(
        r"FROM operation_log\s+WHERE op_id=\(SELECT id FROM owned WHERE journal_pruned IS NOT TRUE\)",
        body,
    ), (
        "страница и счётчики должны читать только сохранённый журнал операции владельца"
    )
