"""Keep the additive-schema gate honest even if app readiness is green."""

import argparse

import pytest

from deploy.scripts import check_release_transition as rehearsal


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("workspace_create_receipts", ("public", "workspace_create_receipts")),
        ("ops.receipts_2", ("ops", "receipts_2")),
    ],
)
def test_added_table_argument(value, expected):
    assert rehearsal.added_table_arg(value) == expected


@pytest.mark.parametrize("value", ["", "ops.", "db.ops.table", "ops.Report", "x" * 64])
def test_invalid_catalog_name_is_rejected(value):
    with pytest.raises(argparse.ArgumentTypeError):
        rehearsal.added_table_arg(value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("present", "kind", "valid"),
    [(False, None, True), (False, "r", False), (True, "r", True),
     (True, "p", True), (True, None, False), (True, "v", False)],
)
async def test_schema_gate_matches_relation_kind_and_closes_probe(monkeypatch, present, kind, valid):
    observed = []

    class Catalog:
        async def fetchval(self, query, *params):
            assert "pg_catalog.pg_class" in query
            assert params == ("public", "workspace_create_receipts")
            return kind

        async def close(self):
            observed.append("closed")

    async def connect(_dsn, *, timeout):
        assert timeout == 4
        return Catalog()

    monkeypatch.setattr(rehearsal.asyncpg, "connect", connect)
    call = rehearsal.check_added_tables(
        "unused", "rollback", [("public", "workspace_create_receipts")], present=present,
    )
    if valid:
        assert await call == {"public.workspace_create_receipts": present}
    else:
        with pytest.raises(RuntimeError, match="rollback: expected .*public.workspace_create_receipts"):
            await call
    assert observed == ["closed"]


@pytest.mark.asyncio
async def test_schema_gate_is_opt_in(monkeypatch):
    async def connect(*_args, **_kwargs):
        pytest.fail("no catalog probe should run without --expect-added-table")

    monkeypatch.setattr(rehearsal.asyncpg, "connect", connect)
    assert await rehearsal.check_added_tables("unused", "candidate", [], present=True) == {}
