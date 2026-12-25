"""Шаблоны и отчёты Instagram: настоящие owner-фильтры и ограничения PostgreSQL."""
from __future__ import annotations

import os
import uuid
from pathlib import Path

import asyncpg
import pytest
from services import instagram_templates as templates
from services.instagram import InstagramError
from services.instagram_campaign import _UNCERTAIN
from services.mini_app_instagram_campaigns import campaign_report, list_campaigns


@pytest.fixture
async def pool(monkeypatch):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("Нужна временная PostgreSQL: INFRAGRAM_TEST_DSN")
    schema = "ig_templates_" + uuid.uuid4().hex
    conn = await asyncpg.connect(dsn)
    await conn.execute(f'CREATE SCHEMA "{schema}"')
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=3, server_settings={"search_path": schema})
    root = Path(__file__).parents[1]
    # v389 добавлен к набору: отчёт кампании называет собеседника по имени из
    # `instagram_threads` (раньше в колонке «Диалог» стоял внутренний номер, по
    # которому нельзя понять, кому ушло). Без этого файла стенд падал на
    # отсутствующей таблице — то есть мерил состав фикстуры, а не код
    # (14.12.2026).
    for name in ("schema_v27.sql", "schema_v126.sql", "schema_v389_instagram.sql",
                 "schema_v392_instagram_templates.sql"):
        await pool.execute((root / name).read_text())
    await pool.execute("ALTER TABLE operation_queue ADD COLUMN scheduled_for TIMESTAMPTZ")
    await pool.execute("ALTER TABLE operation_queue ADD COLUMN pause_requested BOOLEAN NOT NULL DEFAULT FALSE")
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", "template-postgres-test-only")
    try:
        yield pool
    finally:
        await pool.close()
        await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
        await conn.close()


@pytest.mark.asyncio
async def test_template_crud_owner_isolation_duplicate_names_and_encryption(pool):
    first = await templates.save_template(pool, 42, "Приветствие", "Здравствуйте, {name}")
    second = await templates.save_template(pool, 43, "Приветствие", "Другой текст")
    assert [row["id"] for row in await templates.list_templates(pool, 42)] == [first["id"]]
    assert (await pool.fetchval("SELECT text_enc FROM instagram_templates WHERE id=$1", first["id"])).startswith("ENC:")
    with pytest.raises(InstagramError) as exc:
        await templates.get_template(pool, 43, first["id"])
    assert exc.value.status == 404
    with pytest.raises(InstagramError):
        await templates.save_template(pool, 43, "Чужая правка", "Текст", first["id"])
    with pytest.raises(InstagramError):
        await templates.delete_template(pool, 43, first["id"])
    with pytest.raises(InstagramError) as duplicate:
        await templates.save_template(pool, 42, "ПРИВЕТСТВИЕ", "Другой текст")
    assert duplicate.value.status == 409
    changed = await templates.save_template(pool, 42, "Ответ", "Спасибо, {username}", first["id"])
    assert changed["variables"] == ["username"]
    await templates.delete_template(pool, 42, first["id"])
    assert await templates.list_templates(pool, 42) == []
    assert (await templates.get_template(pool, 43, second["id"]))["text"] == "Другой текст"


@pytest.mark.asyncio
async def test_reports_count_actual_journal_once_and_hide_other_owners(pool):
    op_id = await pool.fetchval("INSERT INTO operation_queue(owner_id,op_type,status,total_items) "
                               "VALUES(42,'instagram_campaign','partial',5) RETURNING id")
    other = await pool.fetchval("INSERT INTO operation_queue(owner_id,op_type,status,total_items) "
                               "VALUES(43,'instagram_campaign','done',1) RETURNING id")
    await pool.fetchval("INSERT INTO operation_queue(owner_id,op_type,status,total_items) "
                       "VALUES(42,'mass_publish','done',1) RETURNING id")
    for target, state, message in (("instagram:1", "error", "Первая попытка"),
                                   ("instagram:1", "ok", "Отправлено"),
                                   ("instagram:2", "error", _UNCERTAIN + "Проверьте Direct"),
                                   ("instagram:3", "skip", "Окно закрыто"),
                                   ("instagram:4", "error", "Нет доступа")):
        await pool.execute("INSERT INTO operation_log(op_id,step_num,target,status,message) VALUES($1,1,$2,$3,$4)",
                           op_id, target, state, message)
    report = await campaign_report(pool, 42, op_id)
    assert report["counts"] == {"sent": 1, "failed": 1, "skipped": 1, "uncertain": 1}
    assert report["campaign"]["remaining"] == 1
    assert len(report["targets"]) == 4
    history = await list_campaigns(pool, 42)
    assert history["total"] == 1 and history["campaigns"][0]["id"] == op_id
    assert history["campaigns"][0]["counts"] == report["counts"]
    with pytest.raises(InstagramError) as exc:
        await campaign_report(pool, 42, other)
    assert exc.value.status == 404
