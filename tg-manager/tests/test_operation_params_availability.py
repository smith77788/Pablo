"""An owned operation detail distinguishes unavailable settings from an empty view."""
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import mini_app_api, mini_app_operations
from services.mini_app_auth import make_token
from tests.test_the_operation_card_says_what_was_launched import _Pool


@pytest.mark.asyncio
@pytest.mark.parametrize("params,unavailable", [
    ({}, False), ("[]", True), ("null", True), ("{", True), (None, True),
])
async def test_owned_parameter_read_receipt(monkeypatch, params, unavailable):
    secret = "100000:synthetic-parameter-receipt"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    class Pool(_Pool):
        async def fetchrow(self, sql, *args):
            row = await super().fetchrow(sql, *args)
            if row and "_params" in row:
                row.update(op_type="check_accounts_health", _params=params, _result={})
            return row

        async def fetch(self, sql, *args):
            return []
    app = web.Application()
    mini_app_operations.setup_routes(app, Pool())
    async with TestClient(TestServer(app)) as client:
        path = "/api/miniapp/operation/5"
        assert (await client.get(path)).status == 401
        response = await client.get(path, headers={"Authorization": "Bearer " +
            make_token(777, secret, sid="op-params-fixture")})
        assert response.status == 200
        data = await response.json()
        assert bool(data.get("params_view_unavailable")) is unavailable
        if unavailable:
            assert {"label": "Статус параметров",
                    "value": "Не удалось подтвердить все параметры."} in data["params_view"]
        else:
            assert data["params_view"] == []
        assert "_params" not in data


@pytest.mark.asyncio
@pytest.mark.parametrize("ref_present", [False, True])
async def test_owned_reference_read_receipt(monkeypatch, ref_present):
    secret = "100000:synthetic-reference-receipt"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    from services import op_params_view as pv
    monkeypatch.setattr(pv, "ref_lookup", lambda *_: ("synthetic_config", ("name",), 7))
    monkeypatch.setattr(pv, "describe_ref", lambda _kind, row, _names: [
        {"label": "Название", "value": row["name"]}])
    class Pool(_Pool):
        async def fetchrow(self, sql, *args):
            if "FROM synthetic_config" in sql:
                assert "WHERE id=$1 AND owner_id=$2" in sql
                assert args == (7, 777)
                return {"name": "Saved fixture"} if ref_present else None
            row = await super().fetchrow(sql, *args)
            if row and "_params" in row:
                row.update(op_type="check_accounts_health", _params={}, _result={})
            return row

        async def fetch(self, sql, *args):
            return []
    app = web.Application()
    mini_app_operations.setup_routes(app, Pool())
    async with TestClient(TestServer(app)) as client:
        response = await client.get("/api/miniapp/operation/5", headers={"Authorization": "Bearer " +
            make_token(777, secret, sid="op-ref-fixture")})
        assert response.status == 200
        data = await response.json()
        assert bool(data.get("params_view_unavailable")) is (not ref_present)
        if ref_present:
            assert {"label": "Название", "value": "Saved fixture"} in data["params_view"]
        else:
            assert {"label": "Статус параметров", "value": "Не удалось подтвердить все параметры."} in data["params_view"]


@pytest.mark.asyncio
@pytest.mark.parametrize("params", [{}, {"session_id": "invalid"}, {"session_id": 0}])
async def test_known_reference_requires_valid_identifier(monkeypatch, params):
    secret = "100000:synthetic-required-reference"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)

    class Pool(_Pool):
        async def fetchrow(self, sql, *args):
            assert "FROM chat_warmup_sessions" not in sql
            row = await super().fetchrow(sql, *args)
            if row and "_params" in row:
                row.update(op_type="chat_warmup", _params=params, _result={})
            return row

        async def fetch(self, sql, *args):
            return []

    app = web.Application()
    mini_app_operations.setup_routes(app, Pool())
    async with TestClient(TestServer(app)) as client:
        response = await client.get("/api/miniapp/operation/5", headers={"Authorization": "Bearer " +
            make_token(777, secret, sid="op-required-ref-fixture")})
        assert response.status == 200
        data = await response.json()
        assert data.get("params_view_unavailable") is True
        assert {"label": "Статус параметров", "value": "Не удалось подтвердить все параметры."} in data["params_view"]
        assert "_params" not in data


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["missing-campaign", "describe-error"])
async def test_unavailable_detail_does_not_leak_error(monkeypatch, kind):
    secret = "100000:synthetic-unavailable-parameters"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    from services import op_params_view as pv
    if kind == "describe-error":
        def broken(*args):
            raise RuntimeError("synthetic private exception")
        monkeypatch.setattr(pv, "describe", broken)

    class Pool(_Pool):
        async def fetchrow(self, sql, *args):
            if "FROM dm_campaigns" in sql:
                assert "WHERE id=$1 AND owner_id=$2" in sql and args == (7, 777)
                return None
            row = await super().fetchrow(sql, *args)
            if row and "_params" in row:
                row.update(op_type="dm_campaign" if kind == "missing-campaign" else "check_accounts_health",
                           _params={"campaign_id": 7} if kind == "missing-campaign" else {}, _result={})
            return row

        async def fetch(self, sql, *args):
            return []

    app = web.Application()
    mini_app_operations.setup_routes(app, Pool())
    async with TestClient(TestServer(app)) as client:
        response = await client.get("/api/miniapp/operation/5", headers={"Authorization": "Bearer " +
            make_token(777, secret, sid="op-unavailable-fixture")})
        assert response.status == 200
        data = await response.json()
        assert data.get("params_view_unavailable") is True
        assert {"label": "Статус параметров", "value": "Не удалось подтвердить все параметры."} in data["params_view"]
        assert "synthetic private exception" not in str(data)
        assert "_params" not in data
