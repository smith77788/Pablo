"""«Проверить все» аккаунты: скоуп и админский межтенантный случай.

Со скриншота: админ запустил «Проверить все», выбрало 6 (из 25) и упало 0/6.
Две связанные причины (класс admin cross-tenant vs owner-scoped):
  1. submit accounts_check для админа фильтровал is_active=TRUE → 6 из 25 (и
     противоречил обещанию кнопки «ошибочно отключённые будут восстановлены»);
  2. исполнитель _exec_check_accounts_health фильтровал WHERE a.owner_id=$1 —
     но админ владеет 0 из этих аккаунтов → owner=админ AND id IN(чужие) = 0 строк
     → падение 0/6.
Фикс: submit(admin) берёт ВСЕ аккаунты; исполнитель для чужих id проверяет актуальное право
на платформенный срез.

Уточнение (сентябрь 2026): «уже авторизованный на сервере список» — это
обещание двери, а двери расходятся. Проверка здоровья подключается к Telegram
настоящей сессией, поэтому исполнитель теперь отбрасывает чужие id сам, а
межтенантный режим включается признаком `cross_owner`, который ставит дверь
после проверки прав на платформенный срез. Обе половины этого контракта —
ниже, чтобы админский случай «0/6» не вернулся.
"""
from __future__ import annotations

import asyncio
import re

from services import op_worker
from tests.miniapp_source import api_source


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


class CapturePool:
    def __init__(self):
        self.fetch_sql = None
        self.fetch_args = None

    async def fetch(self, sql, *args):
        self.fetch_sql = sql
        self.fetch_args = args
        return []  # нам важен сам запрос; пусто → executor вернёт failed

    async def execute(self, *a, **k):
        return "UPDATE 0"

    async def fetchval(self, *a, **k):
        return 0


def test_executor_requires_current_grant_for_foreign_explicit_ids(monkeypatch):
    monkeypatch.delenv("ADMIN_IDS", raising=False)
    pool = CapturePool()
    # owner_id=999 (админ, владеет 0), account_ids принадлежат другим владельцам;
    # cross_owner ставит дверь после проверки прав на платформенный срез.
    _run(op_worker._exec_check_accounts_health(
        pool, None, 1, 999, {"account_ids": [11, 22, 33], "cross_owner": True}))
    assert pool.fetch_sql is not None
    assert "a.id = ANY($1" in pool.fetch_sql, pool.fetch_sql
    assert "a.owner_id=$2 OR $3::boolean OR EXISTS" in pool.fetch_sql
    assert "platform_admin_sessions" in pool.fetch_sql
    assert "s.expires_at > statement_timestamp()" in pool.fetch_sql
    assert pool.fetch_args == ([11, 22, 33], 999, False), pool.fetch_args


def test_executor_falls_back_to_owner_scope_without_ids():
    pool = CapturePool()
    _run(op_worker._exec_check_accounts_health(pool, None, 1, 42, {}))
    assert "a.owner_id=$1" in pool.fetch_sql, pool.fetch_sql
    assert pool.fetch_args == (42,), pool.fetch_args


def test_executor_scopes_explicit_ids_without_admin_flag():
    """Без признака платформенного среза чужие id отбрасываются."""
    pool = CapturePool()
    _run(op_worker._exec_check_accounts_health(
        pool, None, 1, 999, {"account_ids": [11, 22, 33]}))
    assert "a.owner_id=" in pool.fetch_sql, pool.fetch_sql
    assert 999 in pool.fetch_args, pool.fetch_args


def test_submit_admin_checks_all_accounts_not_only_active():
    src = api_source()
    m = re.search(r"async def accounts_check\(request.*?\n(.*?)\n    def _build_profile_params",
                  src, re.DOTALL)
    assert m, "accounts_check не найден"
    body = m.group(1)
    # админская ветка выбирает ВСЕ аккаунты (без is_active-фильтра)
    assert 'rows = await _safe_fetch(pool, "SELECT id FROM tg_accounts")' in body, body[:600]
    assert "is_active=TRUE" not in body, "«Проверить все» не должно фильтровать по is_active"


def test_admin_door_marks_cross_owner():
    """Дверь обязана отметить платформенный срез, иначе админ снова получит 0/N."""
    src = api_source()
    m = re.search(r"async def accounts_check\(request.*?\n(.*?)\n    def _build_profile_params",
                  src, re.DOTALL)
    assert m, "accounts_check не найден"
    body = m.group(1)
    assert 'cross_owner' in body, "админская ветка не ставит признак cross_owner"
    # Признак ставится ТОЛЬКО под проверкой прав, а не всем подряд.
    assert re.search(
        r'if admin:\s*\n(?:\s*#[^\n]*\n)*\s*_params\[.cross_owner.\] = True', body
    ), body[-800:]
