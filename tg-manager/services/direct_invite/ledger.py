"""Журнал событий контракта: только дописывание, каждая запись сцеплена с прошлой.

Хеш записи считается по контракту, номеру и содержимому, поэтому он заодно
ключ идемпотентности: если ответ базы на запись потерян, повтор с тем же хешем
узнаёт свою строку, а не создаёт вторую.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, NamedTuple


class Event(NamedTuple):
    seq: int
    kind: str
    at: int       # unix-секунды, часы сервера Infragram
    body: dict
    prev: str
    hash: str


class LedgerLost(RuntimeError):
    """Запись не подтверждена. Действие, которое от неё зависит, делать нельзя."""


class LedgerRaced(LedgerLost):
    """Номер занял другой исполнитель: право действовать — у него."""


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def make(contract_digest: str, events: list[Event], kind: str, at: int, body: dict) -> Event:
    seq = len(events) + 1
    prev = events[-1].hash if events else contract_digest
    return Event(seq, kind, int(at), body, prev, digest([contract_digest, seq, kind, int(at), body, prev]))


def broken_at(contract_digest: str, events: list[Event]) -> int | None:
    """Номер первой записи, которая не сходится с цепочкой; None — цепочка цела."""
    prev = contract_digest
    for i, e in enumerate(events, 1):
        want = digest([contract_digest, i, e.kind, e.at, e.body, prev])
        if e.seq != i or e.prev != prev or e.hash != want:
            return i
        prev = e.hash
    return None


class MemoryLedger:
    """Журнал в памяти: двойник и модульные тесты. Боевой — store.PgLedger."""

    def __init__(self, contract_digest: str, events: list[Event] | None = None):
        self.digest = contract_digest
        self.events: list[Event] = list(events or [])

    async def append(self, kind: str, at: int, body: dict) -> Event:
        e = make(self.digest, self.events, kind, at, body)
        self.events.append(e)
        return e
