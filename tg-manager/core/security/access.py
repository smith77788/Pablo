"""Проверка владения ресурсом на уровне ядра доступа к данным.

Скоуп по владельцу в продукте держится запросами (`WHERE id=$1 AND
owner_id=$2`) и храповиками, которые читают их текст. Это работает, но каждая
новая ручка решает заново, какая колонка у какой таблицы — владелец
(`owner_id` у аккаунтов, `added_by` у ботов, членство у пространства), и
ошибка в одном месте — чужой ресурс по подставленному id. Здесь это знание
собрано в одну таблицу, и командный конвейер (`core.commands.bus`) проверяет
доступ до исполнения, а не каждая команда сама.

Ответ на «нет такого» и «чужой» одинаковый (`AccessDenied`): по разнице
ответов перебором id можно было бы узнать, какие id существуют у других.
"""
from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass


class AccessDenied(PermissionError):
    """Ресурса нет или он принадлежит другому владельцу."""

    def __init__(self, resource_type: str, resource_id: object):
        super().__init__(f"{resource_type} {resource_id!r}: нет доступа")
        self.resource_type = resource_type
        self.resource_id = resource_id


@dataclass(frozen=True)
class Ownership:
    table: str
    id_column: str
    owner_column: str
    id_kind: type = int
    extra: str = ""
    # Разрядность колонки id: у части таблиц она integer (serial). Число за
    # её пределами asyncpg не биндит (DataError → 500), поэтому оно — отказ.
    id_bits: int = 64


# Таблица → кто владелец. Имена колонок сверены со схемой
# (database/baseline/baseline.sql); тест `test_resource_access_postgres`
# прогоняет каждую строку на живой базе.
OWNERSHIP: dict[str, Ownership] = {
    "account": Ownership("tg_accounts", "id", "owner_id", id_bits=32),
    "channel": Ownership("managed_channels", "id", "owner_id", id_bits=32),
    "proxy": Ownership("user_proxies", "id", "owner_id", id_bits=32),
    "operation": Ownership("operation_queue", "id", "owner_id", id_bits=32),
    "bot": Ownership("managed_bots", "bot_id", "added_by", extra="AND deleted_at IS NULL"),
    "deal": Ownership("crm_deals", "id", "owner_id", id_bits=32),
    "contact": Ownership("unified_contacts", "id", "owner_id", id_kind=uuid.UUID),
    "vault_message": Ownership("vault_messages", "id", "owner_id"),
    "workspace": Ownership("workspaces", "id", "owner_id", extra="AND is_active"),
}

WORKSPACE_ROLES = ("owner", "admin", "member", "viewer")


def _coerce(kind: type, value: object, bits: int = 64):
    """id из запроса к типу колонки; мусор — отказ, а не 500 из базы."""
    if isinstance(value, bool):
        raise ValueError(value)
    if kind is uuid.UUID:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    number = int(value)
    if number <= 0 or number >= 2 ** (bits - 1):
        raise ValueError(value)
    return number


def _spec(resource_type: str) -> Ownership:
    try:
        return OWNERSHIP[resource_type]
    except KeyError:
        raise ValueError(f"неизвестный тип ресурса: {resource_type}") from None


async def assert_resource_access(conn, actor_id: int, resource_type: str, resource_id: object,
                                 *, for_update: bool = False) -> None:
    """Пропустить, только если ресурс существует и принадлежит actor_id.

    for_update=True берёт строку под блокировку до конца транзакции: проверка
    и последующая запись не разойдутся (класс «проверили, потом изменили по
    голому id»).
    """
    spec = _spec(resource_type)
    try:
        rid = _coerce(spec.id_kind, resource_id, spec.id_bits)
    except (TypeError, ValueError):
        raise AccessDenied(resource_type, resource_id) from None
    lock = " FOR UPDATE" if for_update else ""
    found = await conn.fetchval(
        f"SELECT 1 FROM {spec.table} WHERE {spec.id_column}=$1 "
        f"AND {spec.owner_column}=$2 {spec.extra}{lock}",
        rid, int(actor_id))
    if not found:
        raise AccessDenied(resource_type, resource_id)


async def owned_ids(conn, actor_id: int, resource_type: str, resource_ids: Iterable[object]) -> set:
    """Подмножество id, принадлежащих actor_id (для массовых действий)."""
    spec = _spec(resource_type)
    ids = []
    for value in resource_ids:
        try:
            ids.append(_coerce(spec.id_kind, value, spec.id_bits))
        except (TypeError, ValueError):
            continue
    if not ids:
        return set()
    array_type = "uuid[]" if spec.id_kind is uuid.UUID else "bigint[]"  # int4 = ANY(bigint[]) годится
    rows = await conn.fetch(
        f"SELECT {spec.id_column} AS id FROM {spec.table} "
        f"WHERE {spec.id_column}=ANY($1::{array_type}) AND {spec.owner_column}=$2 {spec.extra}",
        ids, int(actor_id))
    return {r["id"] for r in rows}


async def assert_workspace_role(conn, actor_id: int, workspace_id: object,
                                roles: Iterable[str] = WORKSPACE_ROLES) -> str:
    """Роль actor_id в активном пространстве, если она из `roles`; иначе отказ."""
    allowed = tuple(roles)
    try:
        ws = _coerce(int, workspace_id)
    except (TypeError, ValueError):
        raise AccessDenied("workspace", workspace_id) from None
    role = await conn.fetchval(
        "SELECT wm.role FROM workspace_members wm JOIN workspaces w ON w.id=wm.workspace_id "
        "WHERE wm.workspace_id=$1 AND wm.user_id=$2 AND w.is_active",
        ws, int(actor_id))
    if role not in allowed:
        raise AccessDenied("workspace", workspace_id)
    return role
