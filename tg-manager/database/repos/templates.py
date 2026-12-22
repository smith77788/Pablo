"""Шаблоны сообщений владельца — одна таблица на бот и мини-апп.

Бот (шаблоны, отложенные посты, релей, рассылки) хранил шаблоны в
`message_templates`, а мини-апп — в `asset_templates` с `asset_type='post'`.
Шаблон, сохранённый в боте, в мини-аппе не был виден, и наоборот. Теперь
обе стороны работают с `asset_templates`; старые строки перенесены
миграцией schema_v503, `message_templates` больше не пишется.

Записи возвращаются в прежней форме: `id`, `owner_id`, `name`, `text`,
`created_at`, поэтому обработчики бота не меняются.
"""
from __future__ import annotations

import asyncpg

_COLUMNS = "id, owner_id, name, template->>'text' AS text, created_at"


async def save_template(pool: asyncpg.Pool, owner_id: int, name: str, text: str) -> bool:
    """False — у владельца уже есть шаблон с этим названием (как раньше в боте)."""
    new_id = await pool.fetchval(
        "INSERT INTO asset_templates (owner_id, asset_type, name, template) "
        "SELECT $1, 'post', $2, jsonb_build_object('text', $3::text) "
        "WHERE NOT EXISTS (SELECT 1 FROM asset_templates WHERE owner_id=$1 "
        "  AND asset_type='post' AND name=$2) RETURNING id",
        owner_id, name, text)
    return new_id is not None


async def get_templates(pool: asyncpg.Pool, owner_id: int) -> list[asyncpg.Record]:
    return await pool.fetch(
        f"SELECT {_COLUMNS} FROM asset_templates WHERE owner_id=$1 AND asset_type='post' "
        "ORDER BY created_at DESC, id DESC", owner_id)


async def get_template(pool: asyncpg.Pool, template_id: int,
                       owner_id: int) -> asyncpg.Record | None:
    return await pool.fetchrow(
        f"SELECT {_COLUMNS} FROM asset_templates WHERE id=$1 AND owner_id=$2 "
        "AND asset_type='post'", template_id, owner_id)


async def delete_template(pool: asyncpg.Pool, template_id: int, owner_id: int) -> bool:
    result = await pool.execute(
        "DELETE FROM asset_templates WHERE id=$1 AND owner_id=$2 AND asset_type='post'",
        template_id, owner_id)
    return result == "DELETE 1"


async def update_template(pool: asyncpg.Pool, template_id: int, owner_id: int,
                          name: str, text: str) -> bool:
    """Новое название и текст. False — шаблона нет или название занято другим."""
    result = await pool.execute(
        "UPDATE asset_templates SET name=$1, "
        "template=template || jsonb_build_object('text', $2::text) "
        "WHERE id=$3 AND owner_id=$4 AND asset_type='post' "
        "AND NOT EXISTS (SELECT 1 FROM asset_templates o WHERE o.owner_id=$4 "
        "  AND o.asset_type='post' AND o.name=$1 AND o.id<>$3)",
        name, text, template_id, owner_id)
    return result == "UPDATE 1"
