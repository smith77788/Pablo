"""Отказ в закрытом разделе: один текст, одна запись, и запись доходит до базы.

Журнал нарушений доступа существовал только на бумаге. `security_violations`
(schema_v39, с тремя индексами — то есть он задумывался читаемым) не читал
никто, писать в него могла одна функция `db.log_security_violation`, и её не
звал НИ ОДИН путь продукта. Вдобавок эта функция упала бы при первом же вызове:
`details` уходил как `str(dict)` — питоновский repr с одинарными кавычками,
которого JSONB не принимает. То есть «кто и куда стучался» владелец платформы
узнать не мог никак, а механизм, который должен был это записывать, был ещё и
сломан — и проверка «работает ли код» этого не видит, потому что код не
исполнялся ни разу.

Отказов при этом было ПЯТЬ разных текстов, включая английское «Forbidden»
(владелец не читает по-английски, CLAUDE.md), и один из них жил в мёртвом
декораторе `security.require_admin`, которого не звал никто.

Здесь проверяется то, что владелец получает:

  * отказ один и тот же, по-русски, одной дверью;
  * отказ оставляет след, но его нельзя превратить в наполнение таблицы;
  * запись ДОХОДИТ до живого Postgres (прежняя версия упала бы);
  * отказ возвращается даже если журнал недоступен.
"""
from __future__ import annotations

import asyncio
import os
import re

import pytest

from tests.miniapp_source import api_source, miniapp_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
API = api_source()
HTML = miniapp_source()
DB = open(os.path.join(ROOT, "database", "db.py"), encoding="utf-8").read()

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
live = pytest.mark.skipif(not DSN, reason="нужен живой Poststgres: INFRAGRAM_TEST_DSN")


def _service_sources() -> dict[str, str]:
    import glob
    out = {}
    for f in sorted(glob.glob(os.path.join(ROOT, "services", "*.py")) + glob.glob(os.path.join(ROOT, "services", "op_drivers", "*.py"))):
        out[os.path.basename(f)] = open(f, encoding="utf-8").read()
    return out


def test_the_refusal_has_one_door():
    assert "async def deny_admin(" in API, "общей двери отказа нет"
    bad = []
    for name, src in _service_sources().items():
        for m in re.finditer(r"if not _is_admin\(uid\):\s*\n\s*return ([^\n]+)", src):
            ret = m.group(1).strip()
            if "deny_admin(" in ret:
                continue
            # `_wants_platform_scope` и `_body_wants_platform_scope` — ПРЕДИКАТЫ,
            # а не отказы: они отвечают «срез не платформенный» и ответ
            # владельцу не формируют. Мерка, которая их считает находкой, судит
            # не то, что проверяет.
            if ret in ("False", "True"):
                continue
            bad.append(f"{name}: {ret[:70]}")
    assert not bad, (
        "отказ администратору возвращается не общей дверью — текст и журнал "
        "разойдутся:\n  " + "\n  ".join(bad))


def test_no_english_refusal_is_left():
    # Ищем ОТКАЗ, а не слово: `api_docs.py` называет статусы REST по их
    # именам («Forbidden») и объясняет каждый по-русски — это документация
    # протокола, а не текст для владельца.
    for name, src in _service_sources().items():
        for form in ('{"error": "Forbidden"}', "{'error': 'Forbidden'}"):
            assert form not in src, f"{name}: английский отказ «Forbidden»"
    assert "def require_admin(" not in _service_sources()["security.py"], (
        "мёртвый декоратор с английским отказом вернулся")


def test_the_journal_write_is_json_not_a_python_repr():
    i = DB.index("async def log_security_violation(")
    body = DB[i:DB.index("\nasync def ", i + 10)]
    assert "json.dumps" in body or "_json.dumps" in body, (
        "details уходит питоновским repr — JSONB такой текст не принимает")
    assert "str(details or {})" not in body, "вернулся repr вместо JSON"
    assert "except Exception" in body, (
        "журнал бросает наверх — отказ не состоится из-за записи о нём")


def test_the_refusal_does_not_depend_on_the_journal():
    i = API.index("async def deny_admin(")
    body = API[i:API.index("\ndef ", i + 10)]
    # Запись обёрнута в свой try, а возврат отказа стоит ПОСЛЕ него.
    assert body.rindex("return _err(") > body.index("except Exception"), (
        "отказ возвращается внутри try — сбой журнала съест отказ")
    assert "_SEC_THROTTLE_S" in body, (
        "нет окна между записями — отказ станет способом набить таблицу")


def test_the_log_is_readable_and_admin_only():
    i = API.index("async def admin_security_log(")
    body = API[i:API.index("\n    async def ", i + 10)]
    assert "deny_admin(pool, request, uid" in body, (
        "сам журнал открыт не только владельцу платформы")
    assert "FROM security_violations" in body, "журнал по-прежнему никто не читает"
    assert "_page_meta" in body, "журнал выдаёт страницу за весь ответ"
    assert "_SEC_ATTEMPT_RU" in body, (
        "тип нарушения уходит ключом — владелец прочтёт unauthorized_admin_access")


def test_the_screen_shows_it():
    assert "openAdminSecurity()" in HTML, "нет плитки «Попытки доступа»"
    assert 'id="s-admin-security"' in HTML, "нет экрана журнала"
    i = HTML.index("async function openAdminSecurity(")
    body = HTML[i:HTML.index("\n// ", i)]
    assert "/api/miniapp/admin/security" in body, "экран не читает журнал"
    assert "attempt_ru" in body, "тип нарушения показывается ключом"
    assert "moreBtn(" in body, "журнал выдаёт страницу за весь ответ"


@live
def test_postgres_accepts_the_journal_row():
    """Прежняя версия здесь падала: repr словаря JSONB не принимает."""
    import asyncpg

    from database import db as _db

    uid = 991780

    async def run():
        conn = await asyncpg.connect(DSN)
        try:
            await conn.execute("DELETE FROM security_violations WHERE user_id=$1", uid)
            await _db.log_security_violation(
                conn, uid, "unauthorized_admin_access",
                {"section": "payouts", "path": "/api/miniapp/admin/payouts"},
                "203.0.113.7")
            row = await conn.fetchrow(
                "SELECT attempt_type, details, ip_address FROM security_violations "
                "WHERE user_id=$1", uid)
            return dict(row) if row else None
        finally:
            await conn.execute("DELETE FROM security_violations WHERE user_id=$1", uid)
            await conn.close()

    row = asyncio.run(run())
    assert row is not None, "запись в журнал не легла — JSONB не принял details"
    assert row["attempt_type"] == "unauthorized_admin_access"
    assert row["ip_address"] == "203.0.113.7"
    import json
    det = row["details"]
    det = json.loads(det) if isinstance(det, str) else det
    assert det.get("section") == "payouts", det


@live
def test_the_old_repr_would_have_been_rejected():
    """Контроль: именно прежняя форма записи и падала — проверка не на пустом."""
    import asyncpg

    async def run():
        conn = await asyncpg.connect(DSN)
        try:
            await conn.execute(
                "INSERT INTO security_violations (user_id, attempt_type, details) "
                "VALUES ($1, $2, $3::jsonb)",
                991781, "x", str({"section": "payouts"}))
            return None
        except Exception as exc:
            return type(exc).__name__
        finally:
            await conn.execute("DELETE FROM security_violations WHERE user_id=991781")
            await conn.close()

    err = asyncio.run(run())
    assert err is not None, (
        "repr словаря внезапно принимается — контроль ослеп, проверка выше "
        "больше ничего не доказывает")
