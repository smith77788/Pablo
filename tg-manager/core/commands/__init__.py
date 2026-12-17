"""Командная шина ядра: единый конвейер мутирующих действий.

AuthZ → Validation → Preflight → Idempotency Key → Execution → ActionReceipt.
Подробности — в `core/commands/bus.py`, контракт квитанции — в `receipt.py`.
"""
from core.commands.bus import (
    Command,
    CommandBus,
    CommandContext,
    CommandRejected,
    CommandSpec,
    REGISTRY,
    bus_for,
    register,
)
from core.commands.idempotency import (
    IdempotencyConflict,
    MemoryReceiptStore,
    PgReceiptStore,
    RequestKey,
    parse_request_key,
)
from core.commands.receipt import ActionReceipt, ReceiptStatus, Stage

__all__ = [
    "ActionReceipt",
    "Command",
    "CommandBus",
    "CommandContext",
    "CommandRejected",
    "CommandSpec",
    "IdempotencyConflict",
    "MemoryReceiptStore",
    "PgReceiptStore",
    "ReceiptStatus",
    "RequestKey",
    "Stage",
    "REGISTRY",
    "bus_for",
    "register",
    "parse_request_key",
]
