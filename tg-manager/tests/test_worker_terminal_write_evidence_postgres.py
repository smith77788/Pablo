"""An operation diagnostic must distinguish result computation from storage."""
import asyncio
import logging
import os
from urllib.parse import urlsplit

import asyncpg
import pytest

from services import op_worker as worker


DSN = os.getenv("INFRAGRAM_TEST_DSN", "")


@pytest.mark.parametrize("mode", ["stored", "superseded", "before_commit", "ack_lost", "interrupted"])
def test_terminal_write_log_never_guess_the_persisted_result(monkeypatch, caplog, mode):
    if not DSN:
        pytest.skip("requires isolated PostgreSQL")
    assert urlsplit(DSN).hostname in {"127.0.0.1", "::1", "localhost"}
    caplog.set_level(logging.INFO, logger=worker.log.name)
    monkeypatch.setattr(worker, "_JOURNAL_READ_RETRY_DELAY_S", .01)

    async def scenario():
        async with asyncpg.create_pool(DSN, min_size=1, max_size=2) as pool:
            owner, agent = 902012, "synthetic-terminal-agent"
            row=await pool.fetchrow("""INSERT INTO operation_queue
                    (owner_id,status,claimed_by,started_at,op_type,params)
                 VALUES($1,'running',$2,clock_timestamp(),'check_accounts_health','{}'::jsonb)
                 RETURNING id,started_at""", owner, agent)
            op, started = row["id"], row["started_at"]
            if mode == "superseded":
                await pool.execute("""UPDATE operation_queue SET claimed_by='successor',
                    started_at=started_at+interval '1 second' WHERE id=$1""",op)

            class PoolFault:
                calls=0
                async def execute(self, query, *args):
                    self.calls+=1
                    if mode == "before_commit":
                        raise ConnectionError("synthetic not written")
                    if mode == "interrupted":
                        raise asyncio.CancelledError()
                    result=await pool.execute(query,*args)
                    if mode=="ack_lost" and self.calls==1:
                        raise ConnectionError("synthetic post-commit lost acknowledgement")
                    return result
                async def fetchrow(self, *a, **k):
                    return await pool.fetchrow(*a,**k)

            proxy=PoolFault()
            request=worker._op_closed_by_us(proxy,op,
                """UPDATE operation_queue SET status='done',finished_at=clock_timestamp(),result=$5::jsonb
                   WHERE id=$1 AND owner_id=$2 AND claimed_by=$3 AND started_at=$4 AND status='running'""",
                op,owner,agent,started,'{"sensitive_mock_field":"do-not-log-sample-value"}',final_status="done")
            try:
                if mode=="interrupted":
                    with pytest.raises(asyncio.CancelledError):
                        await request
                else:
                    assert (await request) is (mode=="stored")
                actual=await pool.fetchrow("SELECT status,claimed_by FROM operation_queue WHERE id=$1",op)
                assert actual["status"]==("done" if mode in ("stored","ack_lost") else "running")
                expected={"stored":"terminal_write_confirmed","superseded":"terminal_write_no_match",
                    "before_commit":"terminal_write_unconfirmed","ack_lost":"terminal_write_no_match",
                    "interrupted":"terminal_write_interrupted"}[mode]
                evidence=[r.message for r in caplog.records if "terminal_write_" in r.message]
                assert len(evidence)==1 and expected in evidence[0]
                assert f"op={op}" in evidence[0]
                assert ("status=done" in evidence[0]) is (mode=="stored")
                assert "do-not-log-sample-value" not in caplog.text
                assert "уже закрыта со статусом running" not in caplog.text
                assert "финал не записался" not in caplog.text
                if mode=="superseded":
                    assert actual["claimed_by"]=="successor"
                if mode in ("before_commit","ack_lost"):
                    assert proxy.calls==2
            finally:
                await pool.execute("DELETE FROM operation_queue WHERE id=$1",op)

    asyncio.run(scenario())


@pytest.mark.parametrize("bad_tag", [None,"","UPDATE 2","INSERT 0 1","inconsistent"])
def test_unexpected_command_tag_has_no_positive_witness(monkeypatch, caplog, bad_tag):
    async def reply(*a,**k):
        return bad_tag
    monkeypatch.setattr(worker,"_retrying_execute",reply)
    assert asyncio.run(worker._op_closed_by_us(None,42,"unused",final_status="done")) is False
    assert "terminal_write_unconfirmed" in caplog.text
    assert "terminal_write_confirmed" not in caplog.text


def test_terminal_db_constraint_payload_is_not_in_logs_or_recent_errors(monkeypatch, caplog):
    if not DSN:
        pytest.skip("requires isolated PostgreSQL")
    assert urlsplit(DSN).hostname in {"127.0.0.1", "::1", "localhost"}
    from services import error_reporting

    sensitive = "synthetic-private-value-must-not-leak"
    reporter = error_reporting.ErrorReporter()
    monkeypatch.setattr(error_reporting, "_default_reporter", reporter)
    monkeypatch.setattr(worker, "_JOURNAL_READ_RETRY_DELAY_S", .01)
    metrics = []
    monkeypatch.setattr(worker, "_reliability_metric", lambda name, **kw: metrics.append((name, kw)))

    # PostgreSQL includes all inserted values in CHECK's failing-row detail.
    # Deliberately use a temporary table and prove the injected failure shape.
    async def scenario():
        conn = await asyncpg.connect(DSN)
        try:
            await conn.execute("CREATE TEMP TABLE private_result (value text CHECK (value = 'allowed'))")
            query = "INSERT INTO private_result (value) VALUES ($1)"
            with pytest.raises(asyncpg.CheckViolationError) as err:
                await conn.execute(query, sensitive)
            assert sensitive in str(err.value)

            class CountingConnection:
                calls = 0
                async def execute(self, sql, *args):
                    self.calls += 1
                    return await conn.execute(sql, *args)

            proxy = CountingConnection()
            assert not await worker._op_closed_by_us(proxy, 42, query, sensitive, final_status="done")
            assert proxy.calls == 2
            assert await conn.fetchval("SELECT count(*) FROM private_result") == 0
        finally:
            await conn.close()

    asyncio.run(scenario())
    assert sensitive not in caplog.text
    assert reporter.get_recent_errors() == []
    assert "CheckViolationError" in caplog.text
    assert "terminal_write_unconfirmed op=42" in caplog.text
    assert metrics == [("infragram_op_close_write_failures_total", {"where": "op_close"})]
