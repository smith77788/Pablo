"""Ключ идемпотентности и хранилища квитанций командной шины.

Номер запроса (``request_id``) — UUID версии 4, который экран или бот создаёт
ОДИН раз на одно намерение владельца и повторяет при повторной отправке
(обрыв сети, двойное нажатие, повтор после таймаута). Содержимое команды
сворачивается в дайджест: тот же номер с другим содержимым — конфликт, а не
тихое исполнение второго намерения под старым номером.

Два режима исполнения:

* атомарный (``CommandSpec.atomic=True``): исполнитель пишет ТОЛЬКО в базу и
  ТОЛЬКО через переданное соединение; изменения и квитанция фиксируются одной
  транзакцией под advisory-замком. Обрыв посередине не оставляет ни изменения,
  ни квитанции — повтор исполняет команду честно с нуля.
* резервирующий (``atomic=False``): для действий с внешними последствиями
  (Telegram, постановка операции в очередь). Номер запроса занимается ДО
  исполнения (правило проекта: необратимое отмечается до него, а не после).
  Отказ исполнителя `CommandRejected` означает «ничего не сделано» и
  освобождает номер; любое другое исключение оставляет квитанцию ``failed`` —
  последствия возможны, и повтор по тому же номеру их не удвоит.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256
from typing import Any, Awaitable, Callable, Mapping, Protocol
from uuid import UUID

from core.commands.receipt import ActionReceipt, ReceiptStatus, Stage


class IdempotencyConflict(ValueError):
    """Номер запроса уже занят другим содержимым или ещё исполняется."""


@dataclass(frozen=True)
class RequestKey:
    request_id: UUID
    payload_sha256: str


def payload_digest(payload: Mapping[str, Any]) -> str:
    """Канонический дайджест содержимого команды (без самого номера запроса)."""
    body = {k: v for k, v in payload.items() if k != "request_id"}
    wire = json.dumps(body, sort_keys=True, ensure_ascii=True, allow_nan=False,
                      separators=(",", ":"), default=str)
    return sha256(wire.encode()).hexdigest()


def parse_request_key(raw: Any, payload: Mapping[str, Any]) -> RequestKey | None:
    """Разобрать номер запроса. ``None`` — номера нет (поведение до шины).

    Форма строгая, как у Фабрики: ровно UUIDv4 в каноническом виде. Мягкий
    разбор (UUID любой версии, верхний регистр) дал бы двум записям одного
    намерения разные ключи.
    """
    if raw is None:
        return None
    if not isinstance(raw, str) or len(raw) != 36:
        raise ValueError("Некорректный номер запроса")
    try:
        key = UUID(raw)
    except ValueError as exc:
        raise ValueError("Некорректный номер запроса") from exc
    if key.version != 4 or str(key) != raw:
        raise ValueError("Некорректный номер запроса")
    try:
        digest = payload_digest(payload)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("Некорректное содержимое запроса") from exc
    return RequestKey(key, digest)


AtomicFn = Callable[[Any], Awaitable[Mapping[str, Any]]]


class ReceiptStore(Protocol):
    async def run_atomic(self, action: str, owner_id: int, key: RequestKey,
                         fn: AtomicFn) -> tuple[ActionReceipt | None, Mapping[str, Any] | None]:
        """(прежняя квитанция, None) или (None, результат нового исполнения)."""

    async def reserve(self, action: str, owner_id: int, key: RequestKey) -> ActionReceipt | None:
        """Занять номер. Вернуть прежнюю квитанцию, если номер уже исполнялся."""

    async def complete(self, receipt: ActionReceipt) -> None: ...

    async def release(self, action: str, owner_id: int, key: RequestKey) -> None: ...


def _check_same_intent(stored_digest: str, key: RequestKey) -> None:
    if stored_digest != key.payload_sha256:
        raise IdempotencyConflict("Этот номер запроса уже относится к другому действию")


class MemoryReceiptStore:
    """Хранилище в памяти процесса — для тестов и для команд без базы."""

    def __init__(self) -> None:
        self._rows: dict[tuple[str, int, UUID], dict[str, Any]] = {}

    def _get(self, action: str, owner_id: int, key: RequestKey) -> dict[str, Any] | None:
        return self._rows.get((action, owner_id, key.request_id))

    def _receipt(self, action: str, owner_id: int, key: RequestKey,
                 row: dict[str, Any]) -> ActionReceipt:
        if row["status"] == "pending":
            raise IdempotencyConflict("Запрос с этим номером ещё выполняется")
        return ActionReceipt(
            action=action, owner_id=owner_id,
            status=ReceiptStatus(row["status"]),
            stage=Stage(row["stage"]), request_id=key.request_id,
            payload_sha256=row["digest"], result=dict(row["result"] or {}),
            message=row.get("message") or "", op_id=row.get("op_id"),
        ).as_replay()

    async def run_atomic(self, action, owner_id, key, fn):
        row = self._get(action, owner_id, key)
        if row is not None:
            _check_same_intent(row["digest"], key)
            return self._receipt(action, owner_id, key, row), None
        result = await fn(None)
        self._rows[(action, owner_id, key.request_id)] = {
            "digest": key.payload_sha256, "status": "done", "stage": "done",
            "result": dict(result or {}), "op_id": (result or {}).get("op_id"),
        }
        return None, result

    async def reserve(self, action, owner_id, key):
        row = self._get(action, owner_id, key)
        if row is not None:
            _check_same_intent(row["digest"], key)
            return self._receipt(action, owner_id, key, row)
        self._rows[(action, owner_id, key.request_id)] = {
            "digest": key.payload_sha256, "status": "pending", "stage": "execution",
            "result": {},
        }
        return None

    async def complete(self, receipt):
        row = self._rows[(receipt.action, receipt.owner_id, receipt.request_id)]
        row.update(status=receipt.status.value, stage=receipt.stage.value,
                   result=dict(receipt.result), message=receipt.message,
                   op_id=receipt.op_id)

    async def release(self, action, owner_id, key):
        self._rows.pop((action, owner_id, key.request_id), None)


_SELECT = (
    "SELECT payload_sha256, status, stage, result, message, op_id "
    "FROM action_receipts WHERE owner_id=$1 AND action=$2 AND request_id=$3"
)


class PgReceiptStore:
    """Квитанции в таблице ``action_receipts`` (schema_v441)."""

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    @staticmethod
    async def _lock(conn: Any, action: str, owner_id: int, key: RequestKey) -> None:
        await conn.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
            f"action-receipt|{action}|{owner_id}|{key.request_id}",
        )

    @staticmethod
    def _from_row(action: str, owner_id: int, key: RequestKey, row: Any) -> ActionReceipt:
        _check_same_intent(row["payload_sha256"], key)
        if row["status"] == "pending":
            raise IdempotencyConflict("Запрос с этим номером ещё выполняется")
        result = row["result"]
        if isinstance(result, str):
            result = json.loads(result)
        return ActionReceipt(
            action=action, owner_id=owner_id, status=ReceiptStatus(row["status"]),
            stage=Stage(row["stage"]), request_id=key.request_id,
            payload_sha256=row["payload_sha256"], result=dict(result or {}),
            message=row["message"] or "", op_id=row["op_id"],
        ).as_replay()

    async def run_atomic(self, action, owner_id, key, fn):
        async with self._pool.acquire() as conn, conn.transaction():
            await self._lock(conn, action, owner_id, key)
            row = await conn.fetchrow(_SELECT, owner_id, action, key.request_id)
            if row is not None:
                return self._from_row(action, owner_id, key, row), None
            result = dict(await fn(conn) or {})
            await conn.execute(
                "INSERT INTO action_receipts(owner_id, action, request_id, payload_sha256, "
                "status, stage, result, op_id) VALUES($1,$2,$3,$4,'done','done',$5::jsonb,$6)",
                owner_id, action, key.request_id, key.payload_sha256,
                json.dumps(result, ensure_ascii=False, default=str), _op_id(result),
            )
            return None, result

    async def reserve(self, action, owner_id, key):
        async with self._pool.acquire() as conn, conn.transaction():
            await self._lock(conn, action, owner_id, key)
            row = await conn.fetchrow(_SELECT, owner_id, action, key.request_id)
            if row is not None:
                return self._from_row(action, owner_id, key, row)
            await conn.execute(
                "INSERT INTO action_receipts(owner_id, action, request_id, payload_sha256, "
                "status, stage) VALUES($1,$2,$3,$4,'pending','execution')",
                owner_id, action, key.request_id, key.payload_sha256,
            )
            return None

    async def complete(self, receipt):
        await self._pool.execute(
            "UPDATE action_receipts SET status=$4, stage=$5, result=$6::jsonb, "
            "message=$7, op_id=$8, updated_at=now() "
            "WHERE owner_id=$1 AND action=$2 AND request_id=$3",
            receipt.owner_id, receipt.action, receipt.request_id,
            receipt.status.value, receipt.stage.value,
            json.dumps(dict(receipt.result), ensure_ascii=False, default=str),
            receipt.message or None, receipt.op_id,
        )

    async def release(self, action, owner_id, key):
        await self._pool.execute(
            "DELETE FROM action_receipts WHERE owner_id=$1 AND action=$2 "
            "AND request_id=$3 AND status='pending'",
            owner_id, action, key.request_id,
        )


def _op_id(result: Mapping[str, Any]) -> int | None:
    value = result.get("op_id")
    return value if isinstance(value, int) and not isinstance(value, bool) else None
