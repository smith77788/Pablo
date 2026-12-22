"""Отказ аккаунту (флуд, PeerFlood, нет прав) — не упавшая цель инвайта.

Находка Q в сквозном сценарии (COORDINATION.md, 22.12 15:40 UTC, пункт 1):
движок инвайта сообщает об отказе аккаунту строкой «account error: flood wait
600s», и исполнитель писал её в журнал с целью «account error». Карточка
операции считала её второй упавшей целью («Ошибка 2» при одной настоящей),
а повтор по упавшим целям пробовал пригласить пользователя «account error».

Теперь такая строка пишется со служебной целью 'account_error', а служебные
цели (operation_bus.SERVICE_TARGETS) не считаются ни в ошибках, ни в повторе.
Заодно в список вошли 'reconcile' и 'overflow' — строки о сверке админов и
переходе в канал резерва, которые исполнитель пишет как шаги, а не как цели.
"""
from __future__ import annotations

import os
import re

from services import operation_bus as ob

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def _worker() -> str:
    with open(os.path.join(ROOT, "services", "op_worker.py"), encoding="utf-8") as f:
        return re.sub(r"[\"']\s*\n\s*[fFrRbB]?[\"']", "", f.read())


def test_account_refusals_get_a_service_target():
    src = _worker()
    assert 'elif _raw.startswith("account error"):' in src
    assert '_tgt, _msg = "account_error"' in src
    assert "account_error" in ob.SERVICE_TARGETS


def test_every_literal_target_the_worker_writes_is_a_service_target():
    """Строки с целью-литералом — шаги работы, а не люди: каждая из них
    обязана быть в SERVICE_TARGETS, иначе её посчитают целью."""
    literal = re.compile(
        r"INSERT INTO operation_log\s*\(\s*op_id,\s*step_num,\s*target[^)]*\)\s*"
        r"VALUES\s*\(\s*\$1\s*,\s*[^,]+,\s*'([^']+)'", re.I)
    found = set(literal.findall(_worker()))
    assert {"reconcile", "overflow", "promote"} <= found, found
    assert found <= set(ob.SERVICE_TARGETS), found - set(ob.SERVICE_TARGETS)


def test_the_sql_fragment_excludes_the_account_row():
    assert "'account_error'" in ob.REAL_TARGET_SQL
    assert ob.REAL_TARGET_SQL.startswith(" AND target NOT IN (")
