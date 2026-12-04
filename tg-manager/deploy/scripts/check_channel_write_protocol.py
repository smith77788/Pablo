"""Offline design experiment for one explicitly chosen configuration write.

The only adapter in this file is synthetic. The journal is a disposable
SQLite file; it is not the project's production schema or an API endpoint.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier

_HELD = ("sending", "unknown", "match_held", "acknowledged_waiting_read")


@dataclass(frozen=True)
class Intent:
    owner: int
    request: str
    channel: int
    bot: int
    revision: int
    before: str
    desired: str


@dataclass(frozen=True)
class Evidence:
    channel: int
    bot: int
    revision: int
    right: bool
    description: str


class Journal:
    def __init__(self, filename: Path):
        self.db = sqlite3.connect(filename, timeout=6, isolation_level=None)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS attempts(
                owner INTEGER, request TEXT, channel INTEGER,
                payload TEXT NOT NULL, state TEXT NOT NULL,
                PRIMARY KEY(owner,request)
            );
            CREATE UNIQUE INDEX IF NOT EXISTS one_unresolved_write_per_channel
            ON attempts(channel) WHERE state IN
                ('sending','unknown','match_held','acknowledged_waiting_read');
        """)

    def close(self):
        self.db.close()

    def get(self, plan: Intent) -> str | None:
        row = self.db.execute(
            "SELECT payload,state FROM attempts WHERE owner=? AND request=?", (plan.owner, plan.request)
        ).fetchone()
        if row is None:
            return None
        return row[1] if row[0] == self.payload(plan) else "different_plan"

    @staticmethod
    def payload(plan: Intent) -> str:
        return json.dumps([plan.channel, plan.bot, plan.revision, plan.before, plan.desired],
                          separators=(",", ":"), ensure_ascii=False)

    def prepare(self, plan: Intent) -> str:
        self.db.execute("INSERT OR IGNORE INTO attempts VALUES(?,?,?,?, 'ready')",
                        (plan.owner, plan.request, plan.channel, self.payload(plan)))
        return self.get(plan)

    def held_by_other(self, plan: Intent) -> bool:
        return self.db.execute(
            """SELECT 1 FROM attempts
               WHERE channel=? AND NOT(owner=? AND request=?)
                 AND state IN ('sending','unknown','match_held','acknowledged_waiting_read')""",
            (plan.channel, plan.owner, plan.request),
        ).fetchone() is not None

    def advance(self, plan: Intent, previous: str, next_state: str) -> bool:
        try:
            result = self.db.execute(
                """UPDATE attempts SET state=?
                   WHERE owner=? AND request=? AND payload=? AND state=?""",
                (next_state, plan.owner, plan.request, self.payload(plan), previous),
            )
        except sqlite3.IntegrityError:
            return False
        return result.rowcount == 1


class ModelChannel:
    def __init__(self, plan: Intent, *, mode="ack", about=None, right=True, revision=None, barrier=None):
        self.about = plan.before if about is None else about
        self.channel = plan.channel
        self.bot = plan.bot
        self.revision = plan.revision if revision is None else revision
        self.right = right
        self.mode = mode
        self.barrier = barrier
        self.reads = self.attempts = 0

    def read(self) -> Evidence | None:
        self.reads += 1
        if self.barrier is not None and self.attempts == 0:
            self.barrier.wait(timeout=5)
        if self.mode == "ack_read_missing" and self.attempts:
            return None
        return Evidence(self.channel, self.bot, self.revision, self.right, self.about)

    def write(self, description: str):
        self.attempts += 1
        if self.mode == "timeout_before":
            raise TimeoutError
        if self.mode != "ack_no_effect":
            self.about = description
        if self.mode == "timeout_after":
            raise TimeoutError


def valid(plan: Intent, observation: Evidence | None) -> bool:
    return observation is not None and observation.right is True and (
        observation.channel, observation.bot, observation.revision
    ) == (plan.channel, plan.bot, plan.revision)


def reconcile(journal: Journal, plan: Intent, provider: ModelChannel) -> str:
    state = journal.get(plan)
    if state not in _HELD:
        return state
    observed = provider.read()
    same = valid(plan, observed) and observed.description == plan.desired
    if state == "sending":
        # Another in-flight process may still have a request on the wire.
        # Do not claim delivery or release the channel's write hold here.
        return "match_held" if same else "unknown"
    if state == "acknowledged_waiting_read":
        if same:
            journal.advance(plan, state, "target_verified")
        return journal.get(plan)
    if same and state == "unknown":
        journal.advance(plan, state, "match_held")
    elif not same and state == "match_held":
        journal.advance(plan, state, "unknown")
    return journal.get(plan)


def execute(journal: Journal, plan: Intent, provider: ModelChannel) -> str:
    state = journal.prepare(plan)
    if state != "ready":
        return state
    if journal.held_by_other(plan):
        return "blocked_pending"
    obs = provider.read()
    if not valid(plan, obs):
        journal.advance(plan, "ready", "blocked_evidence")
    elif obs.description == plan.desired:
        journal.advance(plan, "ready", "already_matches")
    elif obs.description != plan.before:
        journal.advance(plan, "ready", "blocked_drift")
    elif journal.advance(plan, "ready", "sending"):
        # This claim is committed before invoking the synthetic provider.
        try:
            provider.write(plan.desired)
        except TimeoutError:
            journal.advance(plan, "sending", "unknown")
        else:
            journal.advance(plan, "sending", "acknowledged_waiting_read")
        return reconcile(journal, plan, provider)
    else:
        return "blocked_pending" if journal.get(plan) == "ready" else journal.get(plan)
    return journal.get(plan)


def scenario() -> dict:
    plan = Intent(1, "approved", 77, 91, 3, "old", "new")
    with TemporaryDirectory(prefix="infragram-channel-rehearsal-") as folder:
        path = Path(folder)

        def fresh(name):
            return Journal(path / (name + ".sqlite"))

        results = {}
        for name, mode, expected, attempts, opts in (
            ("matching", "ack", "already_matches", 0, {"about": "new"}),
            ("wrong_current_value", "ack", "blocked_drift", 0, {"about": "changed outside plan"}),
            ("superseded_local_revision", "ack", "blocked_evidence", 0, {"revision": 4}),
            ("missing_right", "ack", "blocked_evidence", 0, {"right": False}),
            ("ack_with_readback", "ack", "target_verified", 1, {}),
            ("ack_without_readback", "ack_read_missing", "acknowledged_waiting_read", 1, {}),
            ("ack_with_different_readback", "ack_no_effect", "acknowledged_waiting_read", 1, {}),
            ("timeout_before", "timeout_before", "unknown", 1, {}),
            ("timeout_after", "timeout_after", "match_held", 1, {}),
        ):
            fake = ModelChannel(plan, mode=mode, **opts)
            first = fresh(name)
            assert execute(first, plan, fake) == expected
            first.close()
            reopened = fresh(name)
            assert execute(reopened, plan, fake) == expected and fake.attempts == attempts
            if expected in _HELD:
                other = Intent(1, "next", 77, 91, 3, fake.about, "different")
                assert execute(reopened, other, fake) == "blocked_pending"
                assert fake.attempts == attempts
            reopened.close()
            results[name] = {"state": expected, "simulated_writes": attempts}

        # Process 1 exits after committing the claim, before confirming a result.
        crashed = path / "crashed.sqlite"
        child = subprocess.run([sys.executable, str(Path(__file__).resolve()),
                                "--fixture-crash-after-claim", str(crashed)], timeout=10)
        assert child.returncode == 73
        reopened = Journal(crashed)
        fake = ModelChannel(plan)
        assert execute(reopened, plan, fake) == "sending"
        assert reconcile(reopened, plan, fake) == "unknown"
        assert fake.attempts == 0
        assert reopened.get(Intent(2, "approved", 77, 91, 3, "old", "new")) is None
        reopened.close()
        results["process_restart"] = {"state": "unknown", "simulated_writes_after_reopen": 0}

        concurrent = path / "concurrent.sqlite"
        first = Journal(concurrent)
        first.prepare(plan)
        first.close()
        barrier = Barrier(2)
        fake = ModelChannel(plan, barrier=barrier)

        def worker():
            j = Journal(concurrent)
            try:
                return execute(j, plan, fake)
            finally:
                j.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            states = list(executor.map(lambda _: worker(), range(2)))
        assert fake.attempts == 1 and "target_verified" in states
        results["two_concurrent_submissions"] = {"states": sorted(states), "simulated_writes": fake.attempts}
    return results


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without Python optimization: fixture assertions must be enabled")
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixture-crash-after-claim", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.fixture_crash_after_claim:
        assert args.fixture_crash_after_claim.parent.name.startswith("infragram-channel-rehearsal-")
        plan = Intent(1, "approved", 77, 91, 3, "old", "new")
        journal = Journal(args.fixture_crash_after_claim)
        assert journal.prepare(plan) == "ready" and journal.advance(plan, "ready", "sending")
        os._exit(73)
    print(json.dumps({"scope": "offline only; no production adapter", "cases": scenario()}, indent=2))
