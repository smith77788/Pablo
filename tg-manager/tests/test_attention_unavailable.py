"""Known silent-bot source failure must never masquerade as a healthy empty read."""
import pytest
from services import mini_app_api, mini_app_dashboard, operation_bus, op_worker, results_summary
from tests.test_home_reads_go_together import ConcurrencyPool


@pytest.mark.asyncio
@pytest.mark.parametrize("fail,has_other", [(True, False), (True, True), (False, False)])
async def test_silent_bot_read_availability(monkeypatch, fail, has_other):
    uid = 4200 + int(fail) * 2 + int(has_other)

    async def no_frozen(_pool):
        return None

    async def no_active():
        return frozenset()

    async def health(_pool, _uid):
        return {}

    monkeypatch.setattr(operation_bus, "queue_frozen", no_frozen)
    monkeypatch.setattr(op_worker, "active_op_ids", no_active)
    monkeypatch.setattr(mini_app_api, "account_health_summary", health)

    class Pool(ConcurrencyPool):
        async def fetchval(self, query, *args, **kwargs):
            assert args[0] == uid
            if "FROM managed_bots" in query and fail:
                raise OSError("synthetic read unavailable")
            if "FROM account_rehab_state" in query and has_other:
                return 1
            return 0

    pool = Pool()
    result = await mini_app_dashboard.attention_items(pool, uid)
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services.mini_app_auth import make_token
    secret = "100000:attention-synthetic-fixture"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    app = web.Application()
    mini_app_dashboard.setup_routes(app, pool)
    async with TestClient(TestServer(app)) as client:
        path = "/api/miniapp/dashboard/attention"
        assert (await client.get(path)).status == 401
        response = await client.get(path, headers={"Authorization": "Bearer " +
            make_token(uid, secret, sid="attention-fixture")})
        assert response.status == 200
        assert await response.json() == result
    kinds = [item["kind"] for item in result["items"]]
    assert ("bots_unavailable" in kinds) is fail
    assert ("acc_rehab" in kinds) is has_other
    if fail:
        assert result["items"][0]["kind"] == "bots_unavailable"
        assert "action" not in result["items"][0]
        text = results_summary.bot_text({"attention": await results_summary._attention(pool, uid)})
        assert "Ничего не требует внимания" not in text
        assert "Проверка ботов недоступна" in text
    elif not has_other:
        text = results_summary.bot_text({"attention": await results_summary._attention(pool, uid)})
        assert "Подтверждённых предупреждений нет" in text
        assert "Сводка не подтверждает полную проверку" in text
