"""Failure receipts keep owner evidence without putting private targets/errors in diagnostics."""
import asyncio
import logging
import traceback

import asyncpg
import pytest
from services import community_builder as cb, error_reporting, op_worker
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401

PRIVATE = "SYNTHETIC_PRIVATE_JOURNAL_VALUE"


@pytest.mark.asyncio
async def test_community_journal_hook_failure_never_logs_private_label_or_exception(caplog):
    async def noop(*args):
        return False
    async def failed(*args):
        raise RuntimeError(PRIVATE + "_error")
    hooks = cb.Hooks(is_cancelled=noop, progress=noop, declare_total=noop, pause=noop, item=failed)
    with caplog.at_level(logging.WARNING):
        await cb._note_item(hooks, 7, PRIVATE + "_target", "create", PRIVATE + "_note")
    assert "запись не прошла" in caplog.text
    assert PRIVATE not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


@pytest.mark.asyncio
async def test_unknown_telegram_error_never_reflects_private_detail():
    class TelegramStub:
        async def call(self, method, **kwargs):
            raise cb.TgError("Bad Request: " + PRIVATE)
    result = await cb.inspect_chat(TelegramStub(), -1001, 7)
    assert not result["ok"]
    assert PRIVATE not in repr(result)
    assert result["problems"]
    assert cb.describe_tg_error("Bad Request: not enough rights " + PRIVATE) == (
        "у бота нет нужного права администратора в группе")
    assert cb.describe_tg_error("Неизвестен итог отправки Telegram") == "Неизвестен итог отправки Telegram"


@pytest.mark.asyncio
async def test_private_journal_database_failures_keep_metric_and_safe_diagnostic(
        migrated_local_dsn, monkeypatch, caplog):
    reporter = error_reporting.ErrorReporter()
    monkeypatch.setattr(error_reporting, "_default_reporter", reporter)
    metrics = []
    monkeypatch.setattr(op_worker, "_reliability_metric", lambda name, **kw: metrics.append(name))
    sql = "INSERT INTO operation_log(op_id,step_num,target,status,message) VALUES($1,$2,$3,'ok',$4)"
    args = (987, 7, PRIVATE + "_target", PRIVATE + "_message")
    context = "[op=987 " + PRIVATE + "_context op=999888777666]"
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        await pool.execute("""
            CREATE FUNCTION reject_private_journal() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'SYNTHETIC_PRIVATE_JOURNAL_VALUE_db_error'; END $$;
            CREATE TRIGGER reject_private_journal BEFORE INSERT ON operation_log
            FOR EACH ROW EXECUTE FUNCTION reject_private_journal();
        """)
        with caplog.at_level(logging.WARNING):
            assert not await op_worker._journal_done(pool, *args)
            assert await op_worker._journal_write(pool, sql, *args,
                                                  where="community", log_ctx=context) == "ERROR"
            assert await op_worker._journal_writemany(pool, sql, [args],
                                                      where="community", log_ctx=context) == "ERROR"
            bad_query = 'SELECT * FROM "' + PRIVATE + '_read"'
            with pytest.raises(op_worker.JournalUnreadable) as captured:
                await op_worker._journal_fetch(pool, bad_query, where="community", log_ctx=context)
        assert await pool.fetchval("SELECT count(*) FROM operation_log WHERE op_id=987") == 0
        # Successful owner-scoped evidence remains full; redaction is only
        # for diagnostics, not the operation journal or user's history.
        await pool.execute("DROP TRIGGER reject_private_journal ON operation_log")
        oid = await pool.fetchval("INSERT INTO operation_queue(owner_id,op_type,status) "
                                  "VALUES(555001,'community_deploy','running') RETURNING id")
        assert await op_worker._journal_done(pool, oid, 8, PRIVATE+"_target", PRIVATE+"_message")
        row = await pool.fetchrow("SELECT l.target,l.message FROM operation_log l JOIN operation_queue q "
                                  "ON l.op_id=q.id WHERE l.op_id=$1 AND q.owner_id=$2", oid, 555001)
        assert tuple(row) == (PRIVATE+"_target", PRIVATE+"_message")
        assert not await pool.fetchrow("SELECT l.target FROM operation_log l JOIN operation_queue q "
                                       "ON l.op_id=q.id WHERE l.op_id=$1 AND q.owner_id=$2", oid, 555002)
    assert metrics.count("infragram_journal_write_failures_total") == 3
    assert metrics.count("infragram_journal_read_failures_total") == 1
    assert "СТРОКА УСПЕХА ПОТЕРЯНА" in caplog.text
    assert PRIVATE not in caplog.text and "999888777666" not in caplog.text
    assert captured.value.__cause__ is None
    assert PRIVATE not in "".join(traceback.format_exception(captured.value))
    recent = reporter.get_recent_errors()
    assert len(recent) == 3
    assert all(PRIVATE not in repr(item.to_dict()) and PRIVATE not in item.exception_traceback for item in recent)


@pytest.mark.asyncio
async def test_cancelled_journal_does_not_print_private_context(caplog):
    class CancelledPool:
        async def execute(self, *args):
            raise asyncio.CancelledError()
    with caplog.at_level(logging.WARNING):
        with pytest.raises(asyncio.CancelledError):
            await op_worker._journal_write(CancelledPool(), "INSERT synthetic", PRIVATE,
                                           log_ctx="[op=999888777666 " + PRIVATE + "]", where="community")
    assert caplog.text
    assert PRIVATE not in caplog.text and "999888777666" not in caplog.text

def test_redacted_report_keeps_error_code_without_raw_extras(monkeypatch, caplog):
    reporter = error_reporting.ErrorReporter()
    exc = ConnectionResetError(PRIVATE)
    with caplog.at_level(logging.ERROR):
        safe = reporter.report(exc, extra={"detail": PRIVATE}, redact_details=True)
    assert safe.error_code == error_reporting.from_exception(exc)
    assert safe.user_message
    assert safe.extra == {} and safe.exception_traceback == ""
    assert PRIVATE not in repr(safe.to_dict()) and PRIVATE not in caplog.text


def test_community_node_lost_receipt_logs_step_not_private_target(monkeypatch, caplog):
    from tests.test_a_community_channel_is_not_created_twice import _run
    with caplog.at_level(logging.ERROR):
        created, marks, result = _run(monkeypatch, [PRIVATE], done_steps=set(), mark_fails=True)
    assert created == [PRIVATE] and marks[0][2] == PRIVATE
    assert result["unmarked"] == 1
    assert "на шаге 1 не записалась" in caplog.text
    assert PRIVATE not in caplog.text
