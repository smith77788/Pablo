"""Missing owner-scoped executor evidence is not a confirmed empty list."""
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import mini_app_api, mini_app_operations, op_screen
from services.mini_app_auth import make_token
from tests.test_the_operation_card_says_what_was_launched import _Pool


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["empty", "healthy", "journal-failed", "account-failed", "missing-account", "malformed", "pruned", "impact-failed", "impact-capped", "nested-malformed", "mixed-malformed"])
async def test_owned_executor_read_availability(monkeypatch, kind):
    secret = "100000:synthetic-executor-receipt"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    degraded = []
    monkeypatch.setattr(mini_app_api, "_mark_degraded", lambda: degraded.append(True))
    class Pool(_Pool):
        async def fetchrow(self, sql, *args):
            row = await super().fetchrow(sql, *args)
            if row and "_params" in row:
                row.update(op_type="check_accounts_health", _params={"account_ids": [31]} if kind in
                           ("healthy", "journal-failed", "account-failed", "missing-account", "pruned", "impact-failed") else
                           ("[]" if kind == "malformed" else {"account_ids": "bad"} if kind == "nested-malformed" else {"account_ids": [31,"bad"]} if kind == "mixed-malformed" else {}), _result={})
                if kind == "pruned":
                    row["journal_pruned"] = True
            return row

        async def fetch(self, sql, *args):
            if "FROM account_flood_log f" in sql:
                assert "a.owner_id=$2" in sql and args == (5, 777)
                if kind == "impact-failed":
                    raise RuntimeError("synthetic private failure")
                if kind == "impact-capped":
                    return [{"id": i, "phone": None, "first_name": "Fixture", "acc_status": "active", "floods": 1, "max_wait": 0} for i in range(31,51)]
                return []
            if "WITH latest AS" in sql and "ol.acc_id" in sql:
                assert "q.owner_id=$2" in sql and args == (5, 777)
                if kind == "journal-failed":
                    raise RuntimeError("synthetic private failure")
                if kind in ("healthy", "account-failed", "missing-account"):
                    return [{"acc_id": 31, "ok": 1, "err": 0, "last_err": None}]
                return []
            if "FROM tg_accounts" in sql and "acc_status" in sql:
                assert "owner_id=$1" in sql and args[0] == 777
                if kind == "account-failed":
                    raise RuntimeError("synthetic private failure")
                if kind == "missing-account":
                    return []
                return [{"id": i, "first_name": "Fixture", "username": None,
                         "phone": None, "acc_status": "active"} for i in args[1]]
            return []

    app = web.Application()
    mini_app_operations.setup_routes(app, Pool())
    async with TestClient(TestServer(app)) as client:
        path = "/api/miniapp/operation/5"
        assert (await client.get(path)).status == 401
        response = await client.get(path, headers={"Authorization": "Bearer " +
            make_token(777, secret, sid="op-executor-fixture")})
        assert response.status == 200
        data = await response.json()
        partial = kind not in ("empty", "healthy")
        assert bool(data.get("executors_unavailable")) is partial
        if kind == "impact-capped":
            assert len(data["executors"]) == 20
        elif kind in ("healthy", "journal-failed", "pruned", "impact-failed", "mixed-malformed"):
            assert [row["id"] for row in data["executors"]] == [31]
            if kind == "healthy":
                assert data["executors"][0]["outcome"]["ok"] == 1
                assert op_screen.admission(data) is not None
            else:
                assert data["executors"][0]["outcome"] is None
        else:
            assert data["executors"] == []
        if partial:
            assert op_screen.admission(data) is None
        if kind in ("journal-failed", "account-failed", "impact-failed"):
            assert degraded
        assert "synthetic private failure" not in str(data)
        assert "_params" not in data
