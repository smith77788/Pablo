"""Пространства: создание через командную шину (`core.commands`).

Вынесено из `database/db.py::create_workspace`, там остался тонкий вход.

Номер запроса этой команды живёт в собственной таблице
`workspace_create_receipts` (schema_v405), а не в общей `action_receipts`:
у таблицы внешний ключ на пространство с ``ON DELETE SET NULL``, и поздний
повтор запроса, чьё пространство уже удалили, обязан получить конфликт, а
не тихо создать пространство заново. Ещё одна причина — экран принимает
UUID любой версии (`services/mini_app_workspace.py`), а общий ключ шины
строже; перенос не должен начать отказывать старым клиентам.

Поэтому номер запроса передаётся не в содержимом команды, а в
``ctx.extra["request_id"]``, и исполнитель занимает его в той же
транзакции, что и вставка пространства.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

from core.commands.bus import CommandContext, CommandRejected, CommandSpec, register
from core.commands.idempotency import IdempotencyConflict

CREATE = "workspace.create"
CONFLICT = "Запрос уже обработан с другими данными или пространство удалено"


def validate(payload: Mapping[str, Any]) -> dict[str, Any]:
    # Длину и пустоту названия проверяют входы (мини-апп режет до 100
    # символов, бот спрашивает заново); здесь — только форма, чтобы перенос
    # не поменял, что принимается.
    name = payload.get("name")
    if not isinstance(name, str):
        raise CommandRejected("Название пространства должно быть текстом", "bad_request")
    description = payload.get("description")
    if description is not None and not isinstance(description, str):
        raise CommandRejected("Описание должно быть текстом", "bad_request")
    return {"name": name, "description": description}


def fingerprint(data: Mapping[str, Any]) -> str:
    """Формула отпечатка `workspace_create_receipts` — менять нельзя.

    Повтор запроса, начатого до выкатки, сверяется с уже записанным отпечатком.
    """
    return hashlib.sha256(
        json.dumps([data["name"], data["description"]], ensure_ascii=False).encode("utf-8")
    ).hexdigest()


async def _create(conn: Any, owner_id: int, data: Mapping[str, Any], request_id: Any) -> int:
    if request_id is not None:
        digest = fingerprint(data)
        claimed = await conn.fetchval(
            "INSERT INTO workspace_create_receipts(owner_id, request_id, payload_sha256) "
            "VALUES($1,$2,$3) ON CONFLICT(owner_id, request_id) DO NOTHING "
            "RETURNING request_id",
            owner_id, request_id, digest,
        )
        if claimed is None:
            receipt = await conn.fetchrow(
                "SELECT payload_sha256, workspace_id FROM workspace_create_receipts "
                "WHERE owner_id=$1 AND request_id=$2 FOR UPDATE",
                owner_id, request_id,
            )
            if (not receipt or receipt["payload_sha256"] != digest
                    or receipt["workspace_id"] is None):
                raise IdempotencyConflict(CONFLICT)
            return receipt["workspace_id"]
    row = await conn.fetchrow(
        "INSERT INTO workspaces (owner_id, name, description) VALUES ($1,$2,$3) RETURNING id",
        owner_id, data["name"], data["description"],
    )
    ws_id = row["id"]
    await conn.execute(
        "INSERT INTO workspace_members (workspace_id, user_id, role, invited_by) "
        "VALUES ($1,$2,'owner',$2)",
        ws_id, owner_id,
    )
    if request_id is not None:
        await conn.execute(
            "UPDATE workspace_create_receipts SET workspace_id=$3 "
            "WHERE owner_id=$1 AND request_id=$2",
            owner_id, request_id, ws_id,
        )
    return ws_id


async def execute(ctx: CommandContext, data: Mapping[str, Any], conn: Any) -> dict[str, Any]:
    request_id = ctx.extra.get("request_id")
    if conn is not None:
        return {"workspace_id": await _create(conn, ctx.owner_id, data, request_id)}
    # Без ключа шины соединения нет: транзакцию открываем сами — пространство
    # без строки владельца в workspace_members недопустимо.
    async with ctx.db.acquire() as own, own.transaction():
        return {"workspace_id": await _create(own, ctx.owner_id, data, request_id)}


SPEC = register(CommandSpec(CREATE, execute, validate=validate, atomic=True))
