"""Тело изменяющего запроса Mini App — только JSON-объект, проверка слоем.

Пробой всех изменяющих ручек на живой базе: тело-список или null роняло
около двухсот ручек на `body.get(...)` — 500 и лог исключения вместо 400.
Здесь — через настоящую цепочку middleware (TestClient), а не прямым
вызовом обработчика: прямой вызов слой обходит.
"""
import asyncio

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import mini_app_api

PATH = "/api/miniapp/next_actions/apply"


def _run(monkeypatch, send):
    seen = []
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda request: 7)
    monkeypatch.setattr(mini_app_api, "parse_token", lambda *a, **k: 7)

    async def _apply(pool, uid, action_id):
        seen.append(action_id)
        return {"error": "Подсказка устарела"}

    monkeypatch.setattr(mini_app_api, "_apply_next_action", _apply)

    async def _go():
        app = web.Application()
        mini_app_api.setup_routes(app, object())
        app.on_startup.clear()
        async with TestClient(TestServer(app)) as client:
            resp = await send(client)
            return resp.status, await resp.json()

    loop = asyncio.new_event_loop()
    try:
        status, data = loop.run_until_complete(_go())
    finally:
        loop.close()
    return status, data, seen


def test_the_layer_is_registered():
    app = web.Application()
    mini_app_api.setup_routes(app, object())
    names = [getattr(m, "__name__", "") for m in app.middlewares]
    assert "json_object_body_middleware" in names
    assert names[-1] == "json_object_body_middleware"  # самый внутренний


def _post(raw: str):
    async def send(client):
        return await client.post(PATH, data=raw,
                                 headers={"Content-Type": "application/json"})
    return send


def test_a_list_body_is_a_clean_400(monkeypatch):
    status, data, seen = _run(monkeypatch, _post('["warmup"]'))
    assert status == 400
    assert "объект" in data.get("error", "")
    assert seen == []


def test_null_and_bare_values_are_refused(monkeypatch):
    for raw in ("null", "5", '"warmup"', "true"):
        status, _, seen = _run(monkeypatch, _post(raw))
        assert status == 400, raw
        assert seen == [], raw


def test_an_object_still_reaches_the_handler(monkeypatch):
    _, data, seen = _run(monkeypatch, _post('{"id": "warmup_more"}'))
    assert seen == ["warmup_more"]
    assert data.get("error") == "Подсказка устарела"


def test_broken_json_is_left_to_the_handler(monkeypatch):
    _, _, seen = _run(monkeypatch, _post("{not json"))
    assert seen == [""]  # ручка сама решила, что делать с битым телом


def test_an_int_beyond_bigint_is_a_clean_400(monkeypatch):
    status, data, seen = _run(monkeypatch, _post('{"id": "x", "n": [1, {"k": 1' + "0" * 30 + "}]}"))
    assert status == 400
    assert "число" in data.get("error", "").lower()
    assert seen == []


def test_bigint_edges_still_pass():
    from services.mini_app_api import _has_oversized_int
    assert not _has_oversized_int({"a": 2**63 - 1, "b": -(2**63), "c": True, "d": "9" * 40})
    assert _has_oversized_int({"a": 2**63})
    assert _has_oversized_int({"a": [[-(2**63) - 1]]})
