"""Offline finite model: exception handoff versus per-channel inspection."""
from __future__ import annotations

import json
import random
from dataclasses import dataclass


SEED = 91304
NOW = 100_000
MAX_AGE = 300
READY, BLOCKED, UNKNOWN = "ready", "blocked", "unknown"


@dataclass(frozen=True)
class Observation:
    channel_id: int
    evidence: str | None
    at: int | None
    authorized: bool


@dataclass(frozen=True)
class Case:
    row: Observation
    oracle: str  # Fixture author assigned; never passed to either policy.
    actual_edit_allowed: bool  # Hidden state, not exposed to either policy.


def make_fixture(size: int, cold: bool) -> list[Case]:
    rng = random.Random(SEED + size)
    categories = (["ready"] * (size * 70 // 100)
                  + ["denied"] * (size * 20 // 100)
                  + ["stale_grant"] * (size * 5 // 100)
                  + ["missing"] * (size * 2 // 100)
                  + ["future"] * (size * 2 // 100)
                  + ["untrusted"] * (size * 1 // 100))
    assert len(categories) == size
    rng.shuffle(categories)
    cases = []
    for key, category in enumerate(categories, start=1):
        actual = category in {"ready", "future"}
        if cold:
            # Retaining an old positive rights snapshot does not prove readiness.
            row = Observation(key, "verified_grant" if category != "missing" else None,
                              NOW - MAX_AGE - 1, True)
            expected = UNKNOWN
        elif category == "ready":
            # Include the inclusive threshold in a known truth class.
            row, expected = Observation(key, "verified_grant", NOW - MAX_AGE, True), READY
        elif category == "denied":
            row, expected = Observation(key, "verified_denial", NOW - 1, True), BLOCKED
        elif category == "stale_grant":
            row, expected = Observation(key, "verified_grant", NOW - MAX_AGE - 1, True), UNKNOWN
        elif category == "future":
            row, expected = Observation(key, "verified_grant", NOW + 1, True), UNKNOWN
        elif category == "untrusted":
            row, expected = Observation(key, "verified_grant", NOW - 1, False), UNKNOWN
        else:
            row, expected = Observation(key, None, None, False), UNKNOWN
        cases.append(Case(row, expected, actual))
    return cases


def manual_review(rows: list[Observation]) -> tuple[dict[int, str], set[int]]:
    """An ideal operator categorizes each row from the same permitted snapshot."""
    decisions = {}
    for row in rows:
        state = UNKNOWN
        if row.authorized and row.at is not None and NOW - MAX_AGE <= row.at <= NOW:
            if row.evidence == "verified_grant":
                state = READY
            elif row.evidence == "verified_denial":
                state = BLOCKED
        decisions[row.channel_id] = state
    return decisions, set(decisions)


def exception_handoff(rows: list[Observation], *, unsafe=False) -> tuple[dict[int, str], set[int]]:
    """Deterministic state for every row, operator confirmation only on exceptions."""
    states = {}
    for row in rows:
        age = NOW - row.at if row.at is not None else None
        eligible = unsafe or (row.authorized and age is not None and 0 <= age <= MAX_AGE)
        states[row.channel_id] = ({"verified_grant": READY, "verified_denial": BLOCKED}
                                  .get(row.evidence, UNKNOWN) if eligible else UNKNOWN)
    return states, {key for key, state in states.items() if state != READY}


def score(cases: list[Case], output: tuple[dict[int, str], set[int]]) -> dict[str, int]:
    states, handoff = output
    expected_ids = {case.row.channel_id for case in cases}
    assert set(states) == expected_ids and handoff <= expected_ids
    return {
        "per_target_human_decisions": len(handoff),
        "wrong_state": sum(states[case.row.channel_id] != case.oracle for case in cases),
        "false_ready": sum(states[case.row.channel_id] == READY and
                           (case.oracle != READY or not case.actual_edit_allowed) for case in cases),
        "hidden_unknown": sum(case.oracle == UNKNOWN and case.row.channel_id not in handoff
                              for case in cases),
    }


def run() -> None:
    results = []
    for size in (100, 1000):
        for cold in (False, True):
            cases = make_fixture(size, cold)
            rows = [case.row for case in cases]
            manual = score(cases, manual_review(rows))
            exceptions = score(cases, exception_handoff(rows))
            unsafe = score(cases, exception_handoff(rows, unsafe=True))
            expected = size if cold else size * 30 // 100
            assert manual == dict(per_target_human_decisions=size, wrong_state=0,
                                  false_ready=0, hidden_unknown=0)
            assert exceptions == dict(per_target_human_decisions=expected, wrong_state=0,
                                      false_ready=0, hidden_unknown=0)
            assert unsafe["false_ready"] == size * (98 if cold else 8) // 100
            assert unsafe["hidden_unknown"] == unsafe["false_ready"]
            results.append({"resources": size, "profile": "cold" if cold else "warm",
                            "manual": manual, "exceptions_only": exceptions,
                            "unsafe_trust_old_grants": unsafe})
    print(json.dumps({"seed": SEED, "decision_unit": "one human row classification/review",
                      "fixture_max_evidence_age_seconds": MAX_AGE, "results": results},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    run()
