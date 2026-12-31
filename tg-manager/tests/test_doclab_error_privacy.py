"""An unexpected parser/DB failure must not put document content into logs."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import pytest

PRIVATE = "synthetic-private-doc-marker-42"


def test_doclab_route_logs_a_safe_reason_not_the_exception(monkeypatch, caplog):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_api, mini_app_doclab
    from services.doclab import store

    async def broken(*_args):
        raise RuntimeError(PRIVATE)

    monkeypatch.setattr(mini_app_api, "_get_uid", lambda _request: 991)
    monkeypatch.setattr(store, "list_projects", broken)

    async def go():
        app = web.Application()
        mini_app_doclab.setup_routes(app, object())
        async with TestClient(TestServer(app)) as client:
            response = await client.get("/api/miniapp/doclab")
            assert response.status == 500
            result = await response.json()
            assert result["code"] == "error" and PRIVATE not in str(result)

    asyncio.run(go())
    assert "doclab" in caplog.text and "lab_list" in caplog.text
    assert PRIVATE not in caplog.text
    assert not any(record.exc_info for record in caplog.records)


def test_doclab_failed_material_keeps_safe_error_not_exception_text(monkeypatch, caplog):
    from services.doclab import store

    class Pool:
        row = {"id": 1, "material_id": 2, "answers": {}, "stamp": None, "layer_digest": "digest"}
        error = None

        @asynccontextmanager
        async def acquire(self):
            yield self

        @asynccontextmanager
        async def transaction(self):
            yield

        async def fetch(self, *_args):
            return [dict(self.row)]

        async def fetchval(self, *_args):
            return {} if _args[0].startswith("SELECT layer") else 1

        async def execute(self, query, *args):
            if query.startswith("INSERT INTO dl_results"):
                self.row["stamp"] = args[1]
                self.error = args[3]

        async def executemany(self, _query, args):
            assert args == []

    async def project(*_args, **_kw):
        return {"schema_id": 3, "status": "active"}

    async def schema(*_args):
        return {"id": 3, "digest": "schema", "body": {}, "chain": []}

    async def broken(*_args):
        raise ValueError(PRIVATE)

    async def entities(*_args):
        return 0, 0

    monkeypatch.setattr(store, "_project", project)
    monkeypatch.setattr(store, "_schema", schema)
    monkeypatch.setattr(store, "_cpu", broken)
    monkeypatch.setattr(store, "_entities", entities)
    pool = Pool()
    assert asyncio.run(store.settle(pool, 991, 1)) == {"materials": 1, "entities": 0, "dropped": 0}
    assert "не удалось обработать" in pool.error and PRIVATE not in pool.error
    assert "doclab" in caplog.text
    assert any(record.getMessage() == "doclab: материал не обработан" for record in caplog.records)
    assert PRIVATE not in caplog.text
    assert not any(record.exc_info for record in caplog.records)

@pytest.mark.parametrize(("kind", "expected"), [
    ("unexpected", (500, "error")),
    ("timeout", (503, "timeout")),
    ("duplicate", (409, "duplicate")),
])
def test_doclab_signed_route_keeps_reason_without_private_metadata(monkeypatch, caplog, kind, expected):
    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_api, mini_app_doclab, owner_reason
    from services.doclab import store
    from services.mini_app_auth import make_token

    owner = 869731987
    key = "synthetic-doclab-signing-key"
    exc = {"unexpected": RuntimeError, "timeout": TimeoutError,
           "duplicate": asyncpg.UniqueViolationError}[kind](PRIVATE)
    calls = []

    async def broken(_pool, uid):
        calls.append(uid)
        raise exc

    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: key)
    monkeypatch.setattr(store, "list_projects", broken)

    async def go():
        app = web.Application()
        mini_app_doclab.setup_routes(app, object())
        async with TestClient(TestServer(app)) as client:
            denied = await client.get("/api/miniapp/doclab")
            assert denied.status == 401 and not calls
            headers = {"Authorization": "Bearer " + make_token(owner, key)}
            response = await client.get("/api/miniapp/doclab", headers=headers)
            reason = owner_reason.classify(exc)
            assert (response.status, reason.code) == expected
            assert await response.json() == {"error": reason.message, "code": reason.code}
    asyncio.run(go())
    assert calls == [owner]
    # Журнал доступа aiohttp тоже содержит «doclab» (это путь запроса) и
    # попадает в caplog, если соседний тест поднял уровень логирования.
    messages = [r.getMessage() for r in caplog.records
                if r.name != "aiohttp.access" and "doclab" in r.getMessage()]
    assert messages == [f"doclab lab_list failed ({expected[1]})"]
    assert PRIVATE not in caplog.text and str(owner) not in caplog.text
    assert not any(record.exc_info for record in caplog.records)
