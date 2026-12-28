"""Регрессия (класс бага): запросы к platform_users по несуществующим колонкам.

platform_users НЕ имеет колонки created_at — реальное имя registered_at
(schema_v39). bot/handlers/admin.py в fallback-поиске владельца (когда ADMIN_IDS
пуст и нет сессионных админов) сортировал `ORDER BY created_at` → запрос падал
`column "created_at" does not exist`, и админ вообще не определялся. Исправлено
на COALESCE(registered_at, first_seen).

(admin_users/admin_user_detail в mini_app_api покрыты test_admin_users_columns.py.)
"""
from __future__ import annotations

import inspect
import re

from bot.handlers import admin as admin_mod
from services import mini_app_api
from tests.miniapp_source import api_source


def test_mini_app_no_bare_platform_users_created_at_alias():
    """Ни один запрос в mini_app_api не должен обращаться к pu.created_at /
    pu.last_active_at на platform_users (алиас pu) — таких колонок нет
    (реальные registered_at/last_seen). Носитель бага — team_members (экран
    «Команда» отдавал 500). Допустим только явный алиас `... AS created_at`."""
    src = api_source()
    bad = re.findall(r"pu\.(?:created_at|last_active_at)\b", src)
    assert not bad, (
        "platform_users (алиас pu) не имеет created_at/last_active_at — "
        f"используйте registered_at/last_seen с алиасом. Найдено: {bad}"
    )


def test_team_members_aliases_platform_users_columns():
    src = api_source()
    m = re.search(r"async def team_members\(.*?\n(.*?)app\.router", src, re.DOTALL)
    if not m:
        m = re.search(r"async def team_members\(.*?\n(.*?)async def ", src, re.DOTALL)
    assert m, "team_members handler not found"
    body = m.group(1)
    assert "registered_at AS created_at" in body, (
        "team_members должен алиасить registered_at AS created_at"
    )
    assert "last_seen AS last_active_at" in body, (
        "team_members должен алиасить last_seen AS last_active_at"
    )


def test_admin_py_never_reads_a_column_platform_users_lacks():
    """Главная половина проверки: ни один запрос к platform_users в admin.py
    не сортирует и не фильтрует по `created_at` — такой колонки нет, и запрос
    падает целиком (`column "created_at" does not exist`), то есть админ не
    определяется вовсе."""
    src = inspect.getsource(admin_mod)
    for m in re.finditer(r"FROM platform_users[^\"]*", src):
        assert "created_at" not in m.group(0), (
            "platform_users не имеет created_at — используйте registered_at"
        )


def test_the_admin_fallback_is_gone_or_uses_the_real_column():
    """Вторая половина была прибита к КОНКРЕТНОМУ запросу, которого в коде
    больше нет: fallback-поиск владельца (`platform_users WHERE current_plan
    IS NOT NULL`) из admin.py убран, админ определяется только по ADMIN_IDS и
    сессионным админам. Измеритель всё это время краснел на отсутствии
    искомого, то есть проверял своё прошлое, а не нынешний код.

    Теперь проверка двусторонняя: если запрос вернётся — он обязан
    сортироваться по настоящей колонке; если его нет — обязан остаться живым
    тот путь, который его заменил.
    """
    src = inspect.getsource(admin_mod)
    fb = re.search(r"platform_users WHERE current_plan IS NOT NULL[\s\S]{0,160}", src)
    if fb:
        assert "registered_at" in fb.group(0), (
            "fallback-запрос владельца должен сортироваться по registered_at")
        return
    assert 'os.getenv("ADMIN_IDS"' in src, (
        "fallback-запрос убран, а замены ему нет: админ не определяется ничем")
