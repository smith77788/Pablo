"""Поднять флот: переподключённые аккаунты должны сразу работать.

Переимпорт/переподключение обновляли session_str и is_active, но НЕ снимали
операционные блокировки, унаследованные от сожжённой сессии (in_operation,
cooldown_until, обнулённый trust_score) → аккаунт молча исключался из операций
(«переподключил, а флот не работает»). Фикс: add_tg_account чистит блокировки
при ON CONFLICT + ручной эндпоинт «Поднять флот» для уже переподключённого флота.
"""
from __future__ import annotations

import os
from tests.miniapp_source import api_function, api_source
from tests.miniapp_source import miniapp_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_reimport_clears_operational_blockers():
    src = open(os.path.join(ROOT, "database", "repos", "accounts.py"), encoding="utf-8").read()
    # Все входы пишут аккаунт через upsert_tg_account (add_tg_account — обёртка).
    i = src.index("async def upsert_tg_account")
    j = src.find("\nasync def ", i + 1)  # тело до конца функции, а не фикс-окно
    body = src[i:j if j > 0 else None]
    # ON CONFLICT-ветка переимпорта снимает ВСЕ блокировки прошлой сессии
    assert "in_operation=FALSE" in body
    assert "cooldown_until=NULL" in body
    assert "trust_score=GREATEST(COALESCE(tg_accounts.trust_score, 1.0), 1.0)" in body


def test_revive_endpoint_and_route_exist():
    api = api_source()
    assert "async def accounts_revive" in api
    assert '"/api/miniapp/accounts/revive"' in api
    body = api_function("accounts_revive")
    # снимает блокировки только у аккаунтов С сессией, оптимистично активирует
    assert "session_str IS NOT NULL" in body
    assert "in_operation=FALSE" in body
    assert "cooldown_until=NULL" in body
    assert "release_accounts" in body   # снимаем и in-memory lock op_worker
    # снимаем cf_relay_url с аккаунтов на мёртвом CF-воркере (иначе таймаут на релей)
    assert "SET cf_relay_url=NULL" in body and "cf_worker_pool" in body
    # ...но НЕ у тех, которыми прямо сейчас работает операция: оба источника
    # правды о занятости (аренда в БД и память арбитра) обязаны спрашиваться.
    # 14.12.2026: проверка занятости вынесена в общую дверь `_revive_busy`,
    # потому что её же спрашивает предпросмотр подъёма — иначе предпросмотр
    # считал бы занятых, а подъём их пропускал. Поэтому признак ищем и в
    # ручке, и в двери, которую она зовёт.
    busy_door = api_function("_revive_busy") if "_revive_busy(" in body else ""
    assert "accounts_busy_now" in (body + busy_door), (
        "ручка не спрашивает память арбитра — поднимет аккаунт под живым коннектом")
    assert "op_lease_until IS NULL OR op_lease_until < now()" in body, (
        "в UPDATE нет защиты по аренде: снимок занятости устаревает между "
        "SELECT и UPDATE, защищать обязан сам запрос")


def test_revive_button_wired_in_ui():
    html = miniapp_source()
    assert "onclick=\"reviveFleet()\"" in html
    assert "async function reviveFleet" in html
    assert "/api/miniapp/accounts/revive" in html
