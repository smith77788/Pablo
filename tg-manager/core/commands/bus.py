"""Командная шина: один конвейер для любой мутирующей операции.

    AuthZ → Validation → Preflight → Idempotency Key → Execution → ActionReceipt

Зачем: у каждого мутирующего пути проекта была своя последовательность
проверок, и порядок в них расходился. Где-то права проверялись после чтения
чужой строки, где-то номер запроса занимался после действия, где-то отказ
приходил исключением, а успех словарём. Шина фиксирует порядок один раз:

1. **AuthZ** — `spec.authorize(ctx, payload)`; отказ до любого чтения данных
   по чужому id.
2. **Validation** — `spec.validate(payload)` возвращает НОРМАЛИЗОВАННОЕ
   содержимое; дальше по конвейеру идёт только оно.
3. **Preflight** — `spec.preflight(ctx, data)`: проверки состояния мира
   (лимиты тарифа, карантин аккаунта, существование цели). Только чтение.
4. **Idempotency Key** — номер запроса + дайджест нормализованного
   содержимого; повтор отдаёт прежнюю квитанцию без второго исполнения.
5. **Execution** — `spec.execute(ctx, data, conn)`.
6. **ActionReceipt** — единая квитанция (`core/commands/receipt.py`), в том
   числе для отказа на любой стадии.

Любая стадия отказывает исключением `CommandRejected` с причиной по-русски;
шина превращает его в квитанцию ``rejected`` с названной стадией. Неожиданное
исключение исполнителя — квитанция ``failed`` (и запись в лог), а не 500 без
объяснения.

Strangler Fig: старые пути переводятся на шину по одному; ручка отвечает
экрану прежней формой через `ActionReceipt.legacy_response()`.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Mapping

from core.commands.idempotency import (
    IdempotencyConflict,
    MemoryReceiptStore,
    ReceiptStore,
    parse_request_key,
)
from core.commands.receipt import ActionReceipt, ReceiptStatus, Stage, rejected

log = logging.getLogger(__name__)


class CommandRejected(Exception):
    """Команда остановлена до изменения. Текст — для владельца, по-русски."""

    def __init__(self, message: str, reason: str = "") -> None:
        super().__init__(message)
        self.message = message
        # Машинная причина для транспорта: "not_found" → 404 у ручки мини-аппа.
        self.reason = reason


@dataclass(frozen=True)
class CommandContext:
    """Кто и откуда исполняет команду.

    ``owner_id`` — владелец данных, в чьём скоупе идёт действие (все запросы
    исполнителя обязаны скоупиться по нему). ``actor_id`` — кто нажал; для
    своих данных совпадает с владельцем, для участника пространства — нет.
    """

    owner_id: int
    actor_id: int | None = None
    source: str = "internal"
    is_admin: bool = False
    # Пул (или соединение) для чтений AuthZ/Preflight и для исполнения без
    # номера запроса. С номером запроса атомарный исполнитель получает своё
    # соединение транзакции аргументом ``conn``.
    db: Any = None
    extra: Mapping[str, Any] = field(default_factory=dict)

    @property
    def actor(self) -> int:
        return self.owner_id if self.actor_id is None else self.actor_id


@dataclass(frozen=True)
class Command:
    name: str
    payload: Mapping[str, Any]
    ctx: CommandContext


AuthorizeFn = Callable[[CommandContext, Mapping[str, Any]], Awaitable[None] | None]
ValidateFn = Callable[[Mapping[str, Any]], Mapping[str, Any]]
PreflightFn = Callable[[CommandContext, Mapping[str, Any]], Awaitable[None]]
ExecuteFn = Callable[[CommandContext, Mapping[str, Any], Any], Awaitable[Mapping[str, Any] | None]]


async def _allow_own(ctx: CommandContext, payload: Mapping[str, Any]) -> None:
    """Права по умолчанию: команда о своих данных — владелец задан и положителен."""
    if not isinstance(ctx.owner_id, int) or isinstance(ctx.owner_id, bool) or ctx.owner_id <= 0:
        raise CommandRejected("Нет доступа")


def _identity(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    return dict(payload)


async def _no_preflight(ctx: CommandContext, data: Mapping[str, Any]) -> None:
    return None


@dataclass(frozen=True)
class CommandSpec:
    """Описание команды. Обязателен только исполнитель.

    ``atomic=True`` — исполнитель пишет только в базу через ``conn`` (одна
    транзакция с квитанцией). ``atomic=False`` — у исполнителя есть внешние
    последствия; ``conn`` тогда ``None``, номер запроса занят до исполнения.
    """

    name: str
    execute: ExecuteFn
    authorize: AuthorizeFn = _allow_own
    validate: ValidateFn = _identity
    preflight: PreflightFn = _no_preflight
    atomic: bool = False


class CommandBus:
    """Шина над реестром команд и хранилищем квитанций.

    Реестр можно делить между шинами: процесс держит один реестр
    (`REGISTRY`), а шину собирает на своём пуле через `bus_for(pool)` —
    квитанции тогда в базе и видны всем процессам (web и воркеру).
    Хранилище в памяти годится только для тестов и одиночного процесса.
    """

    def __init__(self, store: ReceiptStore | None = None,
                 specs: dict[str, "CommandSpec"] | None = None) -> None:
        self._specs: dict[str, CommandSpec] = {} if specs is None else specs
        self._store: ReceiptStore = store or MemoryReceiptStore()

    def register(self, spec: CommandSpec) -> CommandSpec:
        if spec.name in self._specs and self._specs[spec.name] is not spec:
            raise ValueError(f"команда {spec.name!r} уже зарегистрирована")
        self._specs[spec.name] = spec
        return spec

    def spec(self, name: str) -> CommandSpec:
        return self._specs[name]

    @property
    def names(self) -> frozenset[str]:
        return frozenset(self._specs)

    async def dispatch(self, name: str, payload: Mapping[str, Any],
                       ctx: CommandContext) -> ActionReceipt:
        spec = self._specs.get(name)
        if spec is None:
            return rejected(name, ctx.owner_id, Stage.VALIDATION, "Неизвестное действие")
        raw = dict(payload or {})

        stage = Stage.AUTHZ
        try:
            maybe = spec.authorize(ctx, raw)
            if maybe is not None:
                await maybe
            stage = Stage.VALIDATION
            request_raw = raw.pop("request_id", None)
            data = dict(spec.validate(raw))
            stage = Stage.PREFLIGHT
            await spec.preflight(ctx, data)
            stage = Stage.IDEMPOTENCY
            key = parse_request_key(request_raw, data)
        except CommandRejected as exc:
            return rejected(name, ctx.owner_id, stage, exc.message, reason=exc.reason)
        except ValueError as exc:
            # ValueError — это ошибка ввода (валидатор, разбор номера запроса).
            # Текст наших валидаторов русский; чужой английский не показываем.
            msg = str(exc) if _is_russian(str(exc)) else "Некорректные данные"
            return rejected(name, ctx.owner_id, stage, msg)

        if spec.atomic:
            return await self._run_atomic(spec, ctx, data, key)
        return await self._run_reserved(spec, ctx, data, key)

    async def _run_atomic(self, spec, ctx, data, key) -> ActionReceipt:
        async def _fn(conn):
            return await spec.execute(ctx, data, conn)

        try:
            if key is None:
                result = await _fn(None)
                return _done(spec.name, ctx, None, dict(result or {}))
            previous, result = await self._store.run_atomic(spec.name, ctx.owner_id, key, _fn)
        except CommandRejected as exc:
            return rejected(spec.name, ctx.owner_id, Stage.EXECUTION, exc.message,
                            key.request_id if key else None, reason=exc.reason)
        except IdempotencyConflict as exc:
            # Конфликт может поднять и сам исполнитель команды, у которой номер
            # запроса живёт в собственной таблице (workspace.create): тогда
            # ключа шины нет.
            return rejected(spec.name, ctx.owner_id, Stage.IDEMPOTENCY, str(exc),
                            key.request_id if key else None, reason="conflict")
        except Exception as exc:
            log.exception("command %s: исполнение оборвалось (atomic, откат)", spec.name)
            # Транзакция откатилась целиком: ни изменения, ни квитанции нет,
            # повтор по тому же номеру исполнит команду с нуля.
            return ActionReceipt(spec.name, ctx.owner_id, ReceiptStatus.FAILED, Stage.EXECUTION,
                                 request_id=key.request_id if key else None,
                                 message="Не удалось выполнить действие, изменения не сохранены",
                                 cause=exc)
        if previous is not None:
            return previous
        return _done(spec.name, ctx, key, dict(result or {}))

    async def _run_reserved(self, spec, ctx, data, key) -> ActionReceipt:
        if key is not None:
            try:
                previous = await self._store.reserve(spec.name, ctx.owner_id, key)
            except IdempotencyConflict as exc:
                return rejected(spec.name, ctx.owner_id, Stage.IDEMPOTENCY, str(exc), key.request_id)
            if previous is not None:
                return previous
        try:
            result = dict(await spec.execute(ctx, data, None) or {})
        except CommandRejected as exc:
            # Исполнитель сам говорит «ничего не сделано» — номер освобождается.
            if key is not None:
                await self._store.release(spec.name, ctx.owner_id, key)
            return rejected(spec.name, ctx.owner_id, Stage.EXECUTION, exc.message,
                            key.request_id if key else None, reason=exc.reason)
        except Exception as exc:
            log.exception("command %s: исполнение оборвалось", spec.name)
            receipt = ActionReceipt(
                spec.name, ctx.owner_id, ReceiptStatus.FAILED, Stage.EXECUTION,
                request_id=key.request_id if key else None,
                payload_sha256=key.payload_sha256 if key else None,
                message="Действие оборвалось; повтор с тем же номером запроса не выполнит его второй раз",
                cause=exc,
            )
            if key is not None:
                await self._store.complete(receipt)
            return receipt
        receipt = _done(spec.name, ctx, key, result)
        if key is not None:
            await self._store.complete(receipt)
        return receipt


def _done(name: str, ctx: CommandContext, key, result: Mapping[str, Any]) -> ActionReceipt:
    op_id = result.get("op_id")
    return ActionReceipt(
        action=name, owner_id=ctx.owner_id, status=ReceiptStatus.DONE, stage=Stage.DONE,
        request_id=key.request_id if key else None,
        payload_sha256=key.payload_sha256 if key else None,
        result=result,
        op_id=op_id if isinstance(op_id, int) and not isinstance(op_id, bool) else None,
    )


def _is_russian(text: str) -> bool:
    return any("а" <= ch.lower() <= "я" or ch in "ёЁ" for ch in text)


REGISTRY: dict[str, CommandSpec] = {}


def register(spec: CommandSpec) -> CommandSpec:
    """Зарегистрировать команду в общем реестре процесса."""
    return CommandBus(specs=REGISTRY).register(spec)


def bus_for(pool: Any) -> CommandBus:
    """Шина общего реестра с квитанциями в базе (`action_receipts`)."""
    from core.commands.idempotency import PgReceiptStore

    return CommandBus(PgReceiptStore(pool), specs=REGISTRY)
