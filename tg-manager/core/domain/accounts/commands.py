"""Команды домена аккаунтов на шине `core.commands`.

Первый вертикальный срез шины: правка заметки и метаданных аккаунта.
До шины обе ручки мини-аппа делали проверку владельца, разбор ввода и
UPDATE каждая по-своему; теперь порядок — общий конвейер шины, а номер
запроса (если экран его прислал) делает повтор безопасным.

Обе команды атомарные: пишут только в базу и только через переданное
соединение — правка и квитанция фиксируются одной транзакцией.
"""
from __future__ import annotations

from typing import Any, Mapping

from core.commands.authz import owns
from core.commands.bus import CommandContext, CommandRejected, CommandSpec, register
from core.domain.accounts.model import (
    ACCOUNT_STAGES,
    CLUSTER_MAX,
    LABEL_MAX,
    NOTE_MAX,
    STAGE_MAX,
)

SET_NOTE = "account.set_note"
SET_META = "account.set_meta"

NOT_FOUND = "Аккаунт не найден"


def _clean(value: Any, max_len: int) -> str | None:
    """Та же нормализация, что `services.security.validate_string`."""
    if value is None:
        return None
    return str(value).strip()[:max_len]


def _acc_id(payload: Mapping[str, Any]) -> int:
    raw = payload.get("acc_id")
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        raise CommandRejected("Неверный идентификатор аккаунта", "bad_request")
    return raw


def validate_note(payload: Mapping[str, Any]) -> dict[str, Any]:
    note = _clean(payload.get("note"), NOTE_MAX)
    return {"acc_id": _acc_id(payload), "note": note or None}


async def execute_note(ctx: CommandContext, data: Mapping[str, Any], conn: Any) -> dict[str, Any]:
    db = conn if conn is not None else ctx.db
    res = await db.execute(
        "UPDATE tg_accounts SET account_notes=$1 WHERE id=$2 AND owner_id=$3",
        data["note"], data["acc_id"], ctx.owner_id)
    if str(res).endswith(" 0"):
        raise CommandRejected(NOT_FOUND, "not_found")
    return {}


def validate_meta(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Нормализованный набор полей; поля, которых нет в запросе, не трогаются."""
    out: dict[str, Any] = {"acc_id": _acc_id(payload)}
    if "cluster" in payload:
        out["cluster"] = _clean(payload.get("cluster"), CLUSTER_MAX)
    if "label" in payload:
        label = _clean(payload.get("label"), LABEL_MAX)
        if not label:
            raise CommandRejected("Метка не может быть пустой", "bad_request")
        out["label"] = label
    if "stage" in payload:
        stage = _clean(payload.get("stage"), STAGE_MAX)
        if stage:
            stage = stage.lower()
        if stage is not None and stage not in ACCOUNT_STAGES:
            raise CommandRejected("Неизвестный статус", "bad_request")
        out["stage"] = stage
    if len(out) == 1:
        raise CommandRejected("Нечего обновлять", "bad_request")
    return out


# Порядок колонок фиксирован: тот же текст запроса при том же наборе полей.
_META_COLUMNS = (("cluster", "cluster"), ("label", "first_name"), ("stage", "stage"))


async def execute_meta(ctx: CommandContext, data: Mapping[str, Any], conn: Any) -> dict[str, Any]:
    db = conn if conn is not None else ctx.db
    sets: list[str] = []
    args: list[Any] = []
    for field, column in _META_COLUMNS:
        if field in data:
            args.append(data[field])
            sets.append(f"{column}=${len(args)}")
    args.extend([data["acc_id"], ctx.owner_id])
    sql = (f"UPDATE tg_accounts SET {', '.join(sets)} "
           f"WHERE id=${len(args) - 1} AND owner_id=${len(args)}")
    res = await db.execute(sql, *args)
    if str(res).endswith(" 0"):
        raise CommandRejected(NOT_FOUND, "not_found")
    return {}


SET_NOTE_SPEC = register(CommandSpec(
    SET_NOTE, execute_note, authorize=owns("account", "acc_id", NOT_FOUND), validate=validate_note, atomic=True))
SET_META_SPEC = register(CommandSpec(
    SET_META, execute_meta, authorize=owns("account", "acc_id", NOT_FOUND), validate=validate_meta, atomic=True))
