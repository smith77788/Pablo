"""Все данные CRM архивом: только свой бизнес, CSV без формул, без ИИ."""
import io
import zipfile
from pathlib import Path

from services import crm_export_all as ex


def test_zip_contents_and_formula_guard():
    raw = ex.to_zip({"clients.csv": [{"id": "1", "first_name": "=HYPERLINK(1)", "notes": None}],
                     "orders.csv": []})
    z = zipfile.ZipFile(io.BytesIO(raw))
    assert set(z.namelist()) == {"clients.csv", "orders.csv", "README.txt"}
    clients = z.read("clients.csv").decode("utf-8").lstrip("\ufeff").splitlines()
    assert clients[0] == "id;first_name;notes"
    assert not clients[1].split(";")[1].startswith("=")
    assert "clients.csv: 1 строк" in z.read("README.txt").decode("utf-8")


def test_every_query_filtered_by_owner_and_clients_are_own():
    for sql in ex.QUERIES.values():
        assert "owner_id = $1" in sql
    assert "bot_sales_dialogs" in ex.QUERIES["clients.csv"] and "contact_crm" in ex.QUERIES["clients.csv"]


def test_button_before_unsubscribe_and_handler_uses_presser():
    src = Path(ex.__file__).parents[1].joinpath("services/crm_sales_book.py").read_text()
    assert src.index('"crmbook:export"') < src.index('"crmbook:off"')
    h = Path(ex.__file__).parents[1].joinpath("bot/handlers/crm_plan.py").read_text()
    i = h.index('F.data == "crmbook:export"')
    assert "crm_export_all.build(pool, callback.from_user.id)" in h[i:i + 800]


def test_export_failure_does_not_log_private_exception_and_marks_partial(caplog):
    import asyncio
    import logging

    marker = "synthetic-private-export-field"
    owner = 72
    calls = []
    class Pool:
        async def fetch(self, sql, uid):
            calls.append((sql, uid))
            if sql == ex.QUERIES["clients.csv"]:
                raise ValueError(marker)
            return [{"fixture": "safe-owner-row"}]

    with caplog.at_level(logging.DEBUG, logger=ex.__name__):
        raw = asyncio.run(ex.build(Pool(), owner))
    assert calls == [(sql, owner) for sql in ex.QUERIES.values()]
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        assert set(z.namelist()) == (set(ex.QUERIES) - {"clients.csv"}) | {"README.txt"}
        for name in set(ex.QUERIES) - {"clients.csv"}:
            assert "safe-owner-row" in z.read(name).decode("utf-8")
        readme = z.read("README.txt").decode("utf-8")
        assert "Неполная выгрузка" in readme and "clients.csv" in readme
        assert marker not in readme
    assert marker not in caplog.text
    assert all(not r.exc_info for r in caplog.records if r.name == ex.__name__)


def test_complete_export_retains_all_tables_and_status():
    import asyncio

    class Pool:
        async def fetch(self, sql, uid):
            assert uid == 72
            return []

    with zipfile.ZipFile(io.BytesIO(asyncio.run(ex.build(Pool(), 72)))) as z:
        assert set(z.namelist()) == set(ex.QUERIES) | {"README.txt"}
        readme = z.read("README.txt").decode("utf-8")
        assert "Неполная выгрузка" not in readme
        assert all(f"{name}: 0 строк" in readme for name in ex.QUERIES)


def test_limit_is_reported_without_expanding_query(monkeypatch):
    monkeypatch.setattr(ex, "MAX_ROWS", 1)
    raw = ex.to_zip({"clients.csv": [{"id": 1}]})
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        readme = z.read("README.txt").decode("utf-8")
        assert "полнота не подтверждена: clients.csv" in readme
        assert "Все данные CRM" not in readme
        assert z.read("clients.csv").decode("utf-8").endswith("1\r\n")


def test_no_successful_tables_is_explicitly_partial(caplog):
    import asyncio

    class Pool:
        async def fetch(self, sql, uid):
            raise RuntimeError("synthetic-private-export-fail-all")

    raw = asyncio.run(ex.build(Pool(), 72))
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        assert z.namelist() == ["README.txt"]
        readme = z.read("README.txt").decode("utf-8")
        assert "Неполная выгрузка" in readme
        assert all(name in readme for name in ex.QUERIES)
    assert "synthetic-private-export-fail-all" not in caplog.text


def test_export_owner_boundary_postgres():
    import asyncio
    import os
    import uuid

    import pytest

    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("изолированная PostgreSQL нужна")
    import asyncpg

    async def go():
        conn = await asyncpg.connect(dsn)
        try:
            # Session-local tables matching the migrated schema; no persistent
            # records are read, created or modified for these assertions.
            for tab in ("unified_contacts", "contact_crm", "crm_promises",
                        "crm_wishes", "bot_sales_dialogs", "bot_sales_orders",
                        "bot_sales_products"):
                await conn.execute(f"CREATE TEMP TABLE {tab} AS SELECT * FROM public.{tab} WITH NO DATA")
            own, other = uuid.uuid4(), uuid.uuid4()
            for uid, cid, marker in ((72, own, "own-fixture"), (73, other, "other-fixture")):
                await conn.execute("INSERT INTO unified_contacts (id,owner_id,first_name,notes) VALUES ($1,$2,$3,$3)", cid, uid, marker)
                await conn.execute("INSERT INTO contact_crm (owner_id,contact_id,next_reminder_text) VALUES ($1,$2,$3)",uid,cid,marker)
                await conn.execute("INSERT INTO crm_promises (owner_id,contact_id,text) VALUES ($1,$2,$3)",uid,cid,marker)
                await conn.execute("INSERT INTO crm_wishes (owner_id,contact_id,item) VALUES ($1,$2,$3)",uid,cid,marker)
                await conn.execute("INSERT INTO bot_sales_orders (owner_id,customer_name) VALUES ($1,$2)",uid,marker)
                await conn.execute("INSERT INTO bot_sales_products (owner_id,name) VALUES ($1,$2)",uid,marker)
            raw = await ex.build(conn, 72)
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                assert set(z.namelist()) == set(ex.QUERIES) | {"README.txt"}
                for name in ex.QUERIES:
                    data = z.read(name).decode("utf-8")
                    assert "own-fixture" in data
                    assert "other-fixture" not in data
                assert "Неполная выгрузка" not in z.read("README.txt").decode()
        finally:
            await conn.close()

    asyncio.run(go())


def test_bot_outer_export_failure_is_redacted_and_sends_no_file(monkeypatch, caplog):
    import asyncio
    from types import SimpleNamespace
    from bot.handlers import crm_plan

    marker = "synthetic-private-bot-export-field"
    answers = []
    async def build(pool, owner_id):
        assert owner_id == 72
        raise ValueError(marker)
    async def answer(callback, message, **kwargs):
        answers.append((message, kwargs))
    async def no_document(*args, **kwargs):
        raise AssertionError("file should not be sent after a failed export")

    monkeypatch.setattr(ex, "build", build)
    monkeypatch.setattr(crm_plan, "safe_answer", answer)
    cb = SimpleNamespace(from_user=SimpleNamespace(id=72),
                         message=SimpleNamespace(answer_document=no_document))
    asyncio.run(crm_plan.crm_export_all(cb, object()))
    assert len(answers) == 1 and answers[0][1]["show_alert"]
    assert marker not in answers[0][0] and marker not in caplog.text
    assert not any(r.exc_info for r in caplog.records)
