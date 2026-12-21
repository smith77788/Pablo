"""Farm operation detail shows recorded outcomes without modifying dispatch."""
import json

import pytest

from tests.test_the_operation_card_says_what_was_launched import _Pool, _get


ZERO = dict(posts=0, bot_posts=0, joins=0, views=0, chat=0, post_fail=0, checked=0, lost=0)
ZERO_LINES = ["За этот запуск не выполнено ни одного действия."]


def fixture_row(op_id, result, op_type="farm_tend", status="done"):
    return {"id": op_id, "op_type": op_type, "status": status, "lifecycle": status,
            "total_items": 0, "done_items": 0, "_result": json.dumps(
                {**result, "internal_note": "not-for-view"}),
            "_params": {}, "journal_pruned": False, "counts": []}



@pytest.mark.parametrize(("result", "op_type", "status", "expected"), [
    (ZERO, "farm_tend", "done", ZERO_LINES),
    ({**ZERO, "bot_checks": 1}, "farm_tend", "done",
     ["Выполнено действий: 1.", "Проверок ботов: 1."]),
    ({**ZERO, "bot_checks": True}, "farm_tend", "done", []),
    ({**ZERO, "bot_checks": -1}, "farm_tend", "done", []),
    ({**ZERO, "posts": 2, "checked": 3, "post_fail": 1}, "farm_tend", "done",
     ["Выполнено действий: 2.", "Проверено ресурсов: 3.", "Публикаций не выполнено: 1."]),
    ({**ZERO, "posts": True}, "farm_tend", "done", []),
    ({**ZERO, "joins": -1}, "farm_tend", "done", []),
    ({}, "farm_tend", "done", []),
    (ZERO, "farm_create", "done", []),
    (ZERO, "farm_tend", "running", None),
])
def test_operation_card_projects_only_persisted_farm_counts(monkeypatch, result, op_type, status, expected):
    class FarmPool(_Pool):
        async def fetchrow(self, sql, *args):
            if "FROM operation_queue q" in sql and "q.result AS _result" in sql:
                assert args[:2] == (5, 777)
                return fixture_row(5, result, op_type, status)
            return await super().fetchrow(sql, *args)

    code, card = _get(monkeypatch, "/api/miniapp/operation/5", FarmPool())
    assert code == 200
    assert "_result" not in card and "not-for-view" not in str(card)
    outcome = card["screen"]["outcome"]
    if expected is None:
        assert outcome is None
    else:
        assert outcome["lines"] == [*expected, "Журнала по целям нет — итог только со слов исполнителя."]


def test_signed_farm_report_reads_real_jsonb_without_exposing_it(monkeypatch):
    import asyncio
    import os
    from urllib.parse import urlsplit

    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from services import mini_app_api, mini_app_operations
    from services.mini_app_auth import make_token

    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"localhost", "127.0.0.1", "::1"}
    owner, other = 95602401, 95602402
    token_key = "1:farm-report-only-ephemeral"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: token_key)
    own = {"Authorization": "Bearer " + make_token(owner, token_key)}
    foreign = {"Authorization": "Bearer " + make_token(other, token_key)}

    async def run():
        async with asyncpg.create_pool(dsn, min_size=1, max_size=2) as pool:
            ids = []
            try:
                for status, result in (("done", ZERO), ("done", {**ZERO, "checked": 3, "post_fail": 2,
                                               "tend_blockers": {"lease_denied": 1, "not_for_view": "fixture_private"}}),
                                       ("done", {"posts": 0}), ("running", ZERO),
                                       ("done", {**ZERO, "bot_checks": 1})):
                    ids.append(await pool.fetchval(
                        "INSERT INTO operation_queue(owner_id,op_type,status,result) "
                        "VALUES($1,'farm_tend',$2,$3::jsonb) RETURNING id",
                        owner, status, json.dumps({**result, "internal_note": "never-public"})))
                app = web.Application()
                mini_app_operations.setup_routes(app, pool)
                async with TestClient(TestServer(app)) as client:
                    root = "/api/miniapp/operation/"
                    assert (await client.get(root + str(ids[0]))).status == 401
                    assert (await client.get(root + str(ids[0]), headers=foreign)).status == 404
                    outcomes = []
                    for op_id in ids:
                        response = await client.get(root + str(op_id), headers=own)
                        data = await response.json()
                        assert response.status == 200, data
                        assert "_result" not in data and "never-public" not in str(data) and "fixture_private" not in str(data)
                        outcomes.append(data["screen"]["outcome"])
                    assert outcomes[0]["lines"][0] == ZERO_LINES[0]
                    assert outcomes[1]["lines"][:3] == [
                        ZERO_LINES[0], "Проверено ресурсов: 3.", "Публикаций не выполнено: 2."]
                    assert "Ресурсов без резерва исполнителя: 1." in outcomes[1]["lines"]
                    assert outcomes[2]["lines"] == ["Журнала по целям нет — итог только со слов исполнителя."]
                    assert outcomes[3] is None
                    assert outcomes[4]["lines"][:2] == ["Выполнено действий: 1.", "Проверок ботов: 1."]
            finally:
                await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1 AND id=ANY($2::int[])", owner, ids)

    asyncio.run(run())
