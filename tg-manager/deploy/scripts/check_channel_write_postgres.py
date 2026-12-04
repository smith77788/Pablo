"""Exercise canary attempt journals in disposable PostgreSQL, with no Telegram client."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
from check_crm_read_path import postgres

ROOT = Path(__file__).resolve().parents[2]


async def run(dsn: str, binaries: Path) -> None:
    parsed = urlsplit(dsn)
    assert parsed.hostname == "127.0.0.1" and parsed.username == "crm_bench" and parsed.port is not None
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    import channel_description_journal as journal

    def plan(channel=77, owner=301, revision=4):
        return journal.ApprovedCanary(owner, uuid4(), uuid4(), channel, 12345, revision,
                                      "previous", "new standard")

    def matching(proposal):
        return journal.Observed(proposal.channel_id, proposal.bot_id, proposal.revision, True, proposal.desired,
                                datetime.now(timezone.utc))

    first_plan = plan()
    async with (
        asyncpg.create_pool(dsn, min_size=1, max_size=12) as first,
        asyncpg.create_pool(dsn, min_size=1, max_size=12) as second,
    ):
        await first.execute((ROOT / "deploy/scripts/fixtures/channel_canary_journal.sql").read_text())
        state_dir = Path(await first.fetchval("SHOW data_directory"))
        assert state_dir.name == "data" and state_dir.parent.name.startswith("crm-bench-")
        started = time.perf_counter()
        results = await asyncio.gather(*(journal.reserve(first if n % 2 else second, first_plan)
                                         for n in range(24)))
        race_ms = (time.perf_counter() - started) * 1000
        keys = [r.executor_key for r in results if r.executor_key is not None]
        assert len(keys) == 1 and all(r.state == "dispatching" for r in results)
        key = keys[0]
        # A canonical Bot API ID aliases the same positive Telegram channel,
        # even across owners. The blocker returns no foreign status or key.
        alias = plan(-1000000000077, owner=302)
        assert (await journal.reserve(second, alias)).state == "not_admitted"
        assert await journal.lookup(second, replace(first_plan, owner_id=302)) == "not_found"
        assert (await journal.reserve(second, replace(first_plan, bot_id=98765))).state == "binding_conflict"
        assert (await journal.reserve(second, replace(first_plan, request_id=uuid4()))).state == "not_admitted"
        assert await journal.finish_request(second, first_plan, uuid4(), acknowledged=True) == "not_accepted"
        premature = matching(first_plan)
        assert await journal.record_readback(second, first_plan, premature) == "dispatching"
        assert await journal.finish_request(first, first_plan, key, acknowledged=True) == "awaiting_read"
        assert await journal.record_readback(second, first_plan, premature) == "awaiting_read"
        assert await journal.record_readback(second, first_plan, replace(matching(first_plan), revision=3)) == "awaiting_read"
        assert await journal.record_readback(second, first_plan, replace(matching(first_plan), bot_id=98765)) == "awaiting_read"
        assert await journal.record_readback(second, first_plan, replace(matching(first_plan), right_confirmed=False)) == "awaiting_read"
        assert await journal.record_readback(second, first_plan, matching(first_plan)) == "verified"
        assert (await journal.reserve(first, replace(first_plan, request_id=uuid4()))).state == "not_admitted"
        assert (await journal.reserve(second, alias)).executor_key is not None

        # A lost reply may have been applied. Matching is useful evidence, but
        # does not let a later plan race an unidentified in-flight request.
        uncertain = plan(channel=99)
        granted = await journal.reserve(first, uncertain)
        assert granted.executor_key is not None
        assert await journal.finish_request(first, uncertain, granted.executor_key, acknowledged=False) == "unknown"
        assert await journal.record_readback(second, uncertain, matching(uncertain)) == "match_held"
        assert (await journal.reserve(second, plan(channel=99))).state == "not_admitted"
        assert await journal.record_readback(second, uncertain, replace(matching(uncertain), description="newer")) == "unknown"

        stranded = plan(channel=42)
        assert (await journal.reserve(first, stranded)).executor_key is not None
        # Deliberately leave its request unresolved, including an uncommitted
        # acknowledgement transaction during the immediate Postgres stop.
        stranded_conn = await asyncpg.connect(dsn)
        await stranded_conn.execute("BEGIN")
        await stranded_conn.execute(
            "UPDATE channel_canary_attempts SET state='awaiting_read' WHERE owner_id=$1 AND request_id=$2",
            stranded.owner_id, stranded.request_id,
        )

    async def pgctl(*args):
        await asyncio.to_thread(subprocess.run,
                                [str(binaries / "pg_ctl"), "-D", str(state_dir), *args],
                                check=True, timeout=20, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)

    start = time.perf_counter()
    try:
        await pgctl("-m", "immediate", "-w", "-t", "10", "stop")
        await pgctl("-l", str(state_dir.parent / "journal-restart.log"), "-o",
                    f"-h 127.0.0.1 -p {parsed.port} -c unix_socket_directories=''",
                    "-w", "-t", "12", "start")
    finally:
        await stranded_conn.close()
    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as reopened:
        assert await journal.lookup(reopened, first_plan) == "verified"
        assert await journal.lookup(reopened, stranded) == "dispatching"
        resumed = await journal.reserve(reopened, stranded)
        assert resumed.state == "dispatching" and resumed.executor_key is None
        assert (await journal.reserve(reopened, plan(channel=42))).state == "not_admitted"
        assert await journal.record_readback(reopened, stranded, matching(stranded)) == "dispatching"
        assert await journal.lookup(reopened, uncertain) == "unknown"
    print(json.dumps({"parallel": 24, "process_pools": 2, "issuer_keys": len(keys),
                      "parallel_group_ms": round(race_ms, 2),
                      "pg_restart_and_recheck_ms": round((time.perf_counter()-start)*1000, 2),
                      "post_restart_key_issued": False, "uncommitted_ack_discarded": True,
                      "cross_owner_alias_held": True, "unconfirmed_matching_value_kept_hold": True,
                      "actual_telegram_requests": 0}))


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Rehearsal assertions must be enabled")
    parser = argparse.ArgumentParser()
    parser.add_argument("--pg-bin", type=Path, required=True)
    args = parser.parse_args()
    binaries = args.pg_bin.resolve()
    with postgres(binaries) as fixture_dsn:
        asyncio.run(run(fixture_dsn, binaries))
