"""Журнал маркетплейса писался с schema_v203 и не читался никем.

РАЗРЫВ. `provider_marketplace.audit` пишет в `mp_audit_log` на каждое
значимое событие: кто подал заявку, кто проверил, отклонил или приостановил
провайдера И ПОЧЕМУ (`meta.reason`), когда выдали и когда отозвали ключ API,
когда услугу добавили, включили, выключили. Таблица заведена schema_v203
вместе с индексами под чтение — и не читал её НИКТО: ни бот, ни мини-апп, ни
один фоновый цикл.

Следствие для человека. Провайдер видел в карточке только ТЕКУЩИЙ статус —
«Отклонён» — и не мог узнать ни когда это случилось, ни по какой причине,
хотя причина лежала в журнале с первого дня. Отказ без причины человек
прочитать не может, и единственное, что ему остаётся, — подать заявку
заново.

ЧТО СТАЛО. `audit_trail` / `audit_trail_count` у движка,
`GET /api/miniapp/mp/provider/{pid}/audit` и раздел «📜 История» в карточке
поставщика со страницами.

ЛОВУШКИ, ЗАКРЫТЫЕ ЗДЕСЬ.

1. У `mp_audit_log` своего owner_id НЕТ, и записи о своих услугах и ключах
   лежат под ИХ собственными id (entity_type='service'/'api_key'), а не под
   id провайдера. Поэтому принадлежность каждого id проверяется подзапросом
   к таблице этой сущности: иначе по id чужой услуги в журнал попадали бы
   чужие события.

2. `meta` — jsonb, а asyncpg отдаёт jsonb СТРОКОЙ. `meta.get("reason")` на
   строке упал бы, а перебор строки дал бы по символу — тот же класс, что
   считал символы телефона общим признаком дублей.

3. `action` — машинное слово («update_profile», «catalog_sync»). Печатать его
   человеку то же, что печатать имя столбца вместо названия поля: подписи
   считаются НА СЕРВЕРЕ одним списком.
"""
from __future__ import annotations

import asyncio
import os
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_function, api_routes  # noqa: E402

ENGINE = (ROOT / "services" / "provider_marketplace.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "mp_market.js").read_text(encoding="utf-8")
HANDLER = api_function("mp_provider_audit")

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
live = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")


def test_the_door_exists():
    assert "/api/miniapp/mp/provider/{pid}/audit" in api_routes(), (
        "журнал снова никем не читается")


def test_the_engine_has_the_reader_and_the_total():
    assert "async def audit_trail(" in ENGINE, "у движка нет чтения журнала"
    assert "async def audit_trail_count(" in ENGINE, (
        "итога нет — экран назвал бы итогом свою страницу")
    assert "_mp.audit_trail(pool, pid" in HANDLER
    assert "_mp.audit_trail_count(pool, pid)" in HANDLER


def test_the_handler_checks_ownership_before_reading():
    assert "_mp_owned_provider(uid, pid)" in HANDLER, (
        "идентификатор провайдера из адреса не проверен — журнал отдадут по "
        "чужому id")
    assert "404" in HANDLER


def test_foreign_services_and_keys_cannot_leak_into_the_trail():
    """Записи о услугах и ключах лежат под ИХ id, а не под id провайдера."""
    i = ENGINE.index("async def audit_trail(")
    body = ENGINE[i:ENGINE.index("async def audit_trail_count(", i)]
    assert "SELECT id FROM mp_services WHERE provider_id=$1" in body, (
        "события услуг берутся по их id без проверки, чья это услуга")
    assert "SELECT id FROM mp_provider_api_keys WHERE provider_id=$1" in body, (
        "события ключей берутся по их id без проверки, чей это ключ")
    assert "entity_type='provider' AND entity_id=$1" in body


def test_the_trail_is_paged_with_a_tiebreaker():
    i = ENGINE.index("async def audit_trail(")
    body = ENGINE[i:ENGINE.index("async def audit_trail_count(", i)]
    assert "LIMIT $2 OFFSET $3" in body, "журнал не листается"
    assert "ORDER BY created_at DESC, id DESC" in body, (
        "у событий одной операции created_at совпадает — страницы "
        "перемешаются")
    assert "moreBtn(MP_AUDIT.length, MP_AUDIT_TOTAL" in SCREEN


def test_the_jsonb_meta_is_parsed_not_iterated():
    i = ENGINE.index("async def audit_trail(")
    body = ENGINE[i:ENGINE.index("async def audit_trail_count(", i)]
    assert "isinstance(meta, str)" in body, (
        "jsonb приходит СТРОКОЙ: .get по строке упадёт, а перебор даст "
        "по символу")
    assert "_json.loads(meta)" in body


def test_the_labels_come_from_the_server():
    assert "AUDIT_ACTIONS_RU" in ENGINE and "AUDIT_ENTITIES_RU" in ENGINE
    assert '"⚪ Событие"' in ENGINE, "неизвестное событие уйдёт машинным словом"
    # Каждое действие, которое пишет движок, обязано иметь подпись.
    import re
    written = set(re.findall(r'audit\(pool,\s*"[a-z_]+",\s*[^,]+,\s*"([a-z_]+)"',
                             ENGINE))
    i = ENGINE.index("AUDIT_ACTIONS_RU")
    decl = ENGINE[i:ENGINE.index("AUDIT_ENTITIES_RU", i)]
    for a in written:
        assert f'"{a}"' in decl, f"событие {a} пишется, но подписи у него нет"
    assert "e.action_label" in SCREEN and "e.entity_label" in SCREEN
    # Смотрим ТОЛЬКО отрисовку журнала: те же строки ('verified', 'rejected')
    # законно стоят в другом месте экрана как аргументы админских кнопок,
    # и измеритель, который читает весь файл, краснеет на здоровом коде.
    j = SCREEN.index("async function mpAuditLoad(")
    render = SCREEN[j:SCREEN.index("function _mpAdmin(", j)]
    for raw in ("'update_profile'", "'catalog_sync'", "'verified'", "'issue'"):
        assert raw not in render, (
            "экран сам переводит событие — разойдётся с ботом")


def test_the_reason_is_the_point_of_the_trail():
    assert '"reason"' in ENGINE
    i = SCREEN.index("async function mpAuditLoad(")
    body = SCREEN[i:SCREEN.index("function _mpAdmin(", i)]
    assert "e.reason" in body, (
        "причина отказа не показывается — а отказ без причины человек "
        "прочитать не может")
    assert "errHtml(" in body, "сбой запроса не отличается от «событий нет»"


def test_the_section_is_in_the_card_and_loads_with_it():
    assert 'id="mpAudit"' in SCREEN, "раздела нет в карточке"
    i = SCREEN.index("async function mpOpenProvider(")
    body = SCREEN[i:i + 700]
    assert "mpAuditLoad(" in body, (
        "история не грузится при открытии карточки — раздел пуст всегда")


@live
def test_postgres_runs_the_trail_queries():
    """Текст запроса Postgres может отбить целиком — подзапросы и порядок."""
    import asyncpg

    uid, other = 991830, 991831

    async def run():
        import json as _json
        conn = await asyncpg.connect(DSN)
        try:
            pid = await conn.fetchval(
                "INSERT INTO mp_providers(owner_id, name, slug, category)"
                " VALUES($1,$2,$3,$4) RETURNING id",
                uid, "Мой поставщик", f"mine-{uid}", "other")
            opid = await conn.fetchval(
                "INSERT INTO mp_providers(owner_id, name, slug, category)"
                " VALUES($1,$2,$3,$4) RETURNING id",
                other, "Чужой", f"other-{other}", "other")
            sid = await conn.fetchval(
                "INSERT INTO mp_services(provider_id, title, category)"
                " VALUES($1,$2,$3) RETURNING id", pid, "Моя услуга", "other")
            osid = await conn.fetchval(
                "INSERT INTO mp_services(provider_id, title, category)"
                " VALUES($1,$2,$3) RETURNING id", opid, "Чужая услуга", "other")
            # Три события одной операцией: created_at у них совпадает.
            from datetime import datetime as _dt, timezone as _tz
            same = _dt(2026, 11, 30, 12, tzinfo=_tz.utc)
            for act in ("register", "rejected", "verified"):
                await conn.execute(
                    "INSERT INTO mp_audit_log(entity_type, entity_id, action,"
                    " actor_id, meta, created_at)"
                    " VALUES('provider',$1,$2,$3,$4::jsonb,$5)",
                    pid, act, uid, _json.dumps({"reason": "нет документов"}), same)
            await conn.execute(
                "INSERT INTO mp_audit_log(entity_type, entity_id, action,"
                " actor_id, meta) VALUES('service',$1,'create',$2,'{}'::jsonb)",
                sid, uid)
            await conn.execute(
                "INSERT INTO mp_audit_log(entity_type, entity_id, action,"
                " actor_id, meta) VALUES('service',$1,'create',$2,'{}'::jsonb)",
                osid, other)
            from services import provider_marketplace as mp
            page1 = await mp.audit_trail(conn, pid, limit=2, offset=0)
            page2 = await mp.audit_trail(conn, pid, limit=2, offset=2)
            total = await mp.audit_trail_count(conn, pid)
            return page1, page2, total
        finally:
            await conn.execute(
                "DELETE FROM mp_audit_log WHERE actor_id=ANY($1::bigint[])",
                [uid, other])
            await conn.execute(
                "DELETE FROM mp_services WHERE provider_id IN"
                " (SELECT id FROM mp_providers WHERE owner_id=ANY($1::bigint[]))",
                [uid, other])
            await conn.execute(
                "DELETE FROM mp_providers WHERE owner_id=ANY($1::bigint[])",
                [uid, other])
            await conn.close()

    page1, page2, total = asyncio.run(run())
    assert total == 4, f"итог считает чужие события: {total}"
    rows = page1 + page2
    assert len(rows) == 4, f"страницы потеряли событие: {len(rows)}"
    assert len({(r["entity_type"], r["entity_id"], r["action"]) for r in rows}) == 4, (
        "страницы повторили событие при равном created_at")
    assert all(not r["action_label"].startswith("⚪") for r in rows), (
        "у события нет русской подписи")
    assert any(r["reason"] == "нет документов" for r in rows), (
        "причина не разобралась — meta пришла строкой и не распарсилась")
