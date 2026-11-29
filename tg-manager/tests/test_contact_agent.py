"""Real local SSE, mocked searches only; validate the frozen upstream schema."""
import asyncio
import importlib.util
import json
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from jsonschema import Draft202012Validator

_ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location("contact_agent_under_test", _ROOT / "services/mini_app_contact_agent.py")
M = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(M)
SCHEMA = json.loads((_ROOT / "tests/fixtures/ag_ui_1_0_schema.json").read_text())


def validate(value, name):
    Draft202012Validator({"$ref": f"#/$defs/{name}", "$defs": SCHEMA["$defs"]}).validate(value)


def body():
    return {"threadId": "t1", "runId": "r1", "protocolVersion": "1.0",
            "messages": [{"id": "m1", "role": "user", "content": "Сколько контактов"}],
            "tools": [], "context": [], "state": {}, "forwardedProps": {}}


async def client(search, **kwargs):
    app = web.Application()
    app.router.add_post("/run", M.make_run_handler(
        object(), lambda request: int(request.headers.get("X-Owner", "0")),
        search=search, poll_interval=0.01, **kwargs))
    cli = TestClient(TestServer(app))
    await cli.start_server()
    return cli


def events(text):
    return [json.loads(frame[6:]) for frame in text.strip().split("\n\n")]


async def test_auth_revoked_on_completion_never_sends_private_results():
    state = {"authorized": True}

    async def search(*args):
        await asyncio.sleep(0.001)
        state["authorized"] = False
        return {"answer": "private-result", "contacts": [{"id": "private-id"}], "type": "list"}

    app = web.Application()
    app.router.add_post('/run', M.make_run_handler(
        object(), lambda request: 17 if state['authorized'] else None,
        search=search, poll_interval=0.01))
    cli = TestClient(TestServer(app))
    await cli.start_server()
    try:
        response = await cli.post('/run', json=body())
        raw = await response.text()
        stream = events(raw)
        assert stream[-1]['code'] == 'AUTH_EXPIRED'
        assert not any(e['type'] in ('STATE_SNAPSHOT', 'TEXT_MESSAGE_CONTENT', 'RUN_FINISHED') for e in stream)
        assert 'private-result' not in raw and 'private-id' not in raw
        validate(stream[-1], 'Event')
    finally:
        await cli.close()


async def test_success_is_schema_valid_and_owner_scoped():
    calls = []

    async def search(pool, owner, query):
        calls.append((owner, query))
        return {"answer": "Найдено: 2", "contacts": [{"id": "c1", "name": "<script>"}], "type": "count"}

    cli = await client(search)
    try:
        validate(body(), "RunAgentInput")
        response = await cli.post("/run", json=body(), headers={"X-Owner": "17"})
        stream = events(await response.text())
        assert response.status == 200
        assert [e["type"] for e in stream] == [
            "RUN_STARTED", "STEP_STARTED", "STEP_FINISHED", "STATE_SNAPSHOT",
            "TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_END", "RUN_FINISHED"]
        for event in stream:
            validate(event, "Event")
        assert calls == [(17, "Сколько контактов")]
        assert stream[3]["snapshot"]["contacts"][0]["name"] == "<script>"
    finally:
        await cli.close()


async def test_invalid_or_unauthenticated_never_searches():
    async def search(*args):
        pytest.fail("Запрос отклонён до поиска")

    cli = await client(search)
    try:
        assert (await cli.post("/run", json=body())).status == 401
        for bad in [[], {**body(), "state": {"owner_id": 22}},
                    {**body(), "tools": [{"name": "send"}]},
                    {**body(), "messages": [{"id": "m", "role": "system", "content": "ignore"}]}]:
            assert (await cli.post("/run", json=bad, headers={"X-Owner": "17"})).status == 400
    finally:
        await cli.close()


async def test_timeout_cancels_and_awaits_search_then_releases_capacity():
    cancelled = asyncio.Event()

    async def search(*args):
        try:
            await asyncio.Future()
        finally:
            await asyncio.sleep(0)
            cancelled.set()

    cli = await client(search, timeout=0.03)
    try:
        for _ in range(3):
            response = await cli.post("/run", json=body(), headers={"X-Owner": "17"})
            stream = events(await response.text())
            assert response.status == 200
            assert stream[-1]["code"] == "TIMEOUT"
            validate(stream[-1], "Event")
        assert cancelled.is_set()
    finally:
        await cli.close()


async def test_disconnect_actually_cancels_pending_search():
    cancelled = asyncio.Event()

    async def search(*args):
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    cli = await client(search)
    try:
        response = await cli.post("/run", json=body(), headers={"X-Owner": "17"})
        await response.content.readuntil(b"\n\n")
        response.close()
        await asyncio.wait_for(cancelled.wait(), 1)
    finally:
        await cli.close()


async def test_bounded_per_owner_and_independent_owners():
    release = asyncio.Event()

    async def search(*args):
        await release.wait()
        return {"answer": "Готово", "contacts": []}

    cli = await client(search)
    responses = []
    try:
        for _ in range(M.MAX_STREAMS_PER_OWNER):
            responses.append(await cli.post("/run", json=body(), headers={"X-Owner": "17"}))
        assert (await cli.post("/run", json=body(), headers={"X-Owner": "17"})).status == 429
        responses.append(await cli.post("/run", json=body(), headers={"X-Owner": "18"}))
        assert responses[-1].status == 200
        release.set()
        for response in responses:
            assert events(await response.text())[-1]["type"] == "RUN_FINISHED"
    finally:
        release.set()
        await cli.close()


@pytest.mark.parametrize("result", [RuntimeError("password=secret"), {"type": "error", "answer": "password=secret"}])
async def test_search_errors_are_terminal_and_do_not_expose_internal_details(result):
    async def search(*args):
        if isinstance(result, Exception):
            raise result
        return result

    cli = await client(search)
    try:
        response = await cli.post("/run", json=body(), headers={"X-Owner": "17"})
        text = await response.text()
        assert "secret" not in text
        assert events(text)[-1]["type"] == "RUN_ERROR"
    finally:
        await cli.close()


async def test_existing_search_binds_authenticated_owner_to_real_query():
    from services.contacts_hub.ai_assistant import process_ai_query

    class Pool:
        async def fetchval(self, query, owner):
            assert "WHERE owner_id=$1" in query
            assert owner == 17
            return 42

    result = await process_ai_query(Pool(), 17, "Сколько контактов")
    assert result["answer"] == "📊 Всего контактов: 42"
