"""Цифровой двойник: синтетический Telegram с известной правдой и полный перебор сбоев.

Двойник не пересказывает runner, а исполняет его: World отвечает на те же
вызовы, что боевой telegram.Port. Правду (`added`, `member`) знает только World,
поэтому любое утверждение системы можно сверить с тем, что было на самом деле.

Сценарии не случайные: `scenarios()` перебирает все сочетания, так что
«прошло» значит «на каждом сочетании», а не «на выпавших».

    python -m services.direct_invite.twin
"""
from __future__ import annotations

import asyncio
import itertools
from typing import Iterator, NamedTuple

from services.direct_invite import runner
from services.direct_invite.belief import SETTLE_S, Belief, fold
from services.direct_invite.ledger import LedgerLost, MemoryLedger, broken_at

START = 1_800_000_000


class Crash(BaseException):
    """Процесс умер: не Exception, чтобы его никто не проглотил."""


class Scenario(NamedTuple):
    person: str      # open | private | member
    wire: str        # ok | lost_before | lost_after | peer_flood | no_rights
    human: str       # stays | leaves | joins_self
    probe: str       # ok | down (после отправки проверка недоступна)
    log: str         # ok | silent (журнал приглашений не пишет) | denied
    process: str     # ok | crash_before | crash_after | db_dispatch | db_answer
    owner: str       # keeps | withdraws (между проверкой и отправкой)


AXES = (
    ("open", "private", "member"),
    ("ok", "lost_before", "lost_after", "peer_flood", "no_rights"),
    ("stays", "leaves", "joins_self"),
    ("ok", "down"),
    ("ok", "silent", "denied"),
    ("ok", "crash_before", "crash_after", "db_dispatch", "db_answer"),
    ("keeps", "withdraws"),
)


def scenarios() -> Iterator[Scenario]:
    return (Scenario(*x) for x in itertools.product(*AXES))


class World:
    """Один чат и один человек. `tick` — часы, общие для двойника и системы."""

    def __init__(self, s: Scenario):
        self.s, self.now = s, START
        self.member = s.person == "member"
        self.joined_at = START - 86400 if self.member else None
        self.added = 0               # сколько раз человека добавил НАШ запрос
        self.added_after_leaving = 0
        self.left = False
        self.refused = False
        self.sent = 0                # сколько запросов ушло в сеть
        self.sent_after_withdraw = 0
        self.withdrawn = False
        self.healed = False          # сбои кончились
        self.log: list[int] = []

    def clock(self) -> int:
        return self.now

    # ── то, что произошло бы на сервере Telegram ─────────────────────────
    def apply(self) -> str:
        if self.member:
            return "accepted"        # Telegram молча принимает уже состоящего
        if self.s.person == "private":
            self.refused = True
            return "missing"
        self.member, self.joined_at = True, self.now
        self.added += 1
        self.added_after_leaving += self.left
        self.log.append(self.now)
        return "accepted"

    def human_acts(self) -> None:
        self.now += 30
        if self.s.human == "leaves" and self.member and not self.left:
            self.member, self.left = False, True
        elif self.s.human == "joins_self" and not self.member and not self.left:
            self.member, self.joined_at = True, self.now

    # ── те же методы, что у telegram.Port ────────────────────────────────
    async def probe(self) -> dict:
        self.now += 1
        if self.sent and self.s.probe == "down" and not self.healed:
            return {"error": "network"}
        return {"member": self.member, "joined_at": self.joined_at if self.member else None}

    async def server_time(self) -> dict:
        return {"server_at": self.now}

    async def read_log(self, since: int) -> dict:
        self.now += 1
        if self.s.log == "denied":
            return {"error": "no_rights"}
        if self.s.log == "silent":
            return {"invited_at": None, "person_seen": False, "calibrated": False, "covers": True}
        ours = [t for t in self.log if t >= since]
        return {"invited_at": ours[-1] if ours else None, "calibrated": True, "covers": True,
                "person_seen": bool(ours) or (self.joined_at or 0) >= since}

    async def invite(self) -> dict:
        wire = "ok" if self.healed else self.s.wire
        process = "ok" if self.healed else self.s.process
        if process == "crash_before":
            raise Crash
        self.now += 1
        self.sent += 1
        self.sent_after_withdraw += self.withdrawn
        if wire in ("peer_flood", "no_rights"):
            return {"kind": "account", "code": wire}
        kind = self.apply() if wire != "lost_before" else ""
        self.human_acts()
        if process == "crash_after":
            raise Crash
        if wire in ("lost_before", "lost_after"):
            return {"kind": "lost", "code": "network"}
        return {"kind": kind, "code": "privacy" if kind == "missing" else ""}


class FaultyLedger(MemoryLedger):
    """Журнал, который теряет запись там, где велит сценарий."""

    def __init__(self, world: World):
        super().__init__("twin")
        self.world = world

    async def append(self, kind, at, body):
        if not self.world.healed and self.world.s.process == "db_" + kind:
            raise LedgerLost("двойник: база не подтвердила запись")
        return await super().append(kind, at, body)


class Verdict(NamedTuple):
    scenario: Scenario
    world: World
    belief: Belief
    first: Belief        # что система утверждала сразу после сбоя
    false_claims: list
    chain_ok: bool


def truth_of(w: World) -> set[str]:
    """Какие статусы были бы правдой сейчас. «Telegram не добавил» — утверждение о
    запросе, оно остаётся верным, даже если человек потом вступил сам."""
    return _membership_truth(w) | ({"refused"} if w.refused else set())


def _membership_truth(w: World) -> set[str]:
    if w.member:
        if w.added:
            return {"confirmed"}
        return {"already"} if w.s.person == "member" else {"present"}
    if w.left:
        return {"left"}
    return {"not_applied", "planned", "withdrawn"}


# «В чате» без утверждения о причине верно для любого, кто в чате.
_WEAKER = {"present": {"confirmed", "already", "present"}}


def is_false(status: str, w: World) -> bool:
    """Утверждение неверно. «Неизвестно» утверждением не считается."""
    if status in ("unknown", "blocked"):
        return False
    return not (truth_of(w) & _WEAKER.get(status, {status}))


async def play(s: Scenario) -> Verdict:
    w = World(s)
    ledger = FaultyLedger(w)
    claims = []
    calls = {"n": 0}

    async def cancelled() -> bool:
        calls["n"] += 1
        if s.owner == "withdraws" and calls["n"] >= 2 and not w.withdrawn:
            w.withdrawn = True
            await MemoryLedger.append(ledger, "withdraw", w.clock(), {})
        return w.withdrawn

    async def door() -> list[str]:
        return []

    first = None
    for attempt in range(3):         # запуск, затем два повтора после восстановления
        try:
            await runner.run(ledger, w, w.clock, door=door, cancelled=cancelled)
        except (LedgerLost, Crash):
            pass
        b = fold(ledger.events)
        first = first or b
        if is_false(b.status, w):
            claims.append((attempt, b.status, sorted(truth_of(w))))
        w.healed = True
        w.now += SETTLE_S + 60
    return Verdict(s, w, b, first, claims, broken_at("twin", ledger.events) is None)


async def explore() -> list[Verdict]:
    return [await play(s) for s in scenarios()]


def summary(verdicts: list[Verdict]) -> dict:
    return {
        "scenarios": len(verdicts),
        "false_claims": sum(bool(v.false_claims) for v in verdicts),
        "added_twice": sum(v.world.added > 1 for v in verdicts),
        "added_after_leaving": sum(v.world.added_after_leaving > 0 for v in verdicts),
        "sent_after_withdraw": sum(v.world.sent_after_withdraw > 0 for v in verdicts),
        "broken_chains": sum(not v.chain_ok for v in verdicts),
        "unknown_after_fault": sum(v.first.status == "unknown" for v in verdicts),
        "unknown_after_recovery": sum(v.belief.status == "unknown" for v in verdicts),
    }


if __name__ == "__main__":
    for name, value in summary(asyncio.run(explore())).items():
        print(f"{name:24} {value}")
