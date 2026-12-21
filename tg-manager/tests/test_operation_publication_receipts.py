"""Publication reporting does not change the completed-target/retry evidence."""
import csv
import io
import json

from tests.test_the_operation_card_says_what_was_launched import _get, _Pool

_BASE = " | название из ответа Telegram"
ROWS = [
    dict(id=91, step_num=1, target="Ресурс А", status="ok",
         message="channel_id=9007199254741007" + _BASE + " | username_err=Не удалось подтвердить @ из плана"),
    dict(id=93, step_num=1, target="Ресурс Б", status="ok", message="channel_id=202" + _BASE),
    dict(id=94, step_num=2, target="Ресурс В", status="ok",
         message="channel_id=203" + _BASE + " | gp_target_id=904 | recorded_username=fixture_public"),
    dict(id=95, step_num=2, target="Отклонённая цель", status="error",
         message="channel_id=204" + _BASE + " | recorded_username=not_a_receipt"),
]
for row in ROWS:
    row.update(created_at=None, acc_id=None, target_key=None)


class _Geo(_Pool):
    async def fetchrow(self, sql, *args):
        if "owned AS MATERIALIZED" in sql:
            assert args[:2] == (5, 777)
            return {"op_type": "global_presence_channel", "journal_pruned": False, "labels": None,
                    "logs": json.dumps(ROWS), "counts": json.dumps([{"status": "ok", "n": 3}, {"status": "error", "n": 1}])}
        return await super().fetchrow(sql, *args)

    async def fetch(self, sql, *args):
        if "FROM operation_log" in sql:
            assert args[:2] == (5, 777)
            rows = [r for r in ROWS if r["status"] == "error"] if "lower(status) IN" in sql else ROWS
            return [dict(r, entry_id=r["id"], op_type="global_presence_channel", journal_pruned=False)
                    for r in rows]
        return await super().fetch(sql, *args)


def test_geo_log_keeps_success_evidence_but_distinguishes_publication(monkeypatch):
    status, report = _get(monkeypatch, "/api/miniapp/operation/5/log", _Geo())
    assert status == 200
    items = report["logs"]
    assert [item["step_num"] for item in items[:2]] == [1, 1]
    assert [item["status"] for item in items] == ["ok", "ok", "ok", "error"]
    assert [item["publication"]["state"] for item in items[:3]] == ["unconfirmed", "unknown", "recorded"]
    assert items[0]["publication"]["channel_id"] == "9007199254741007"
    assert items[1]["publication"]["channel_id"] == "202"
    assert items[2]["publication"]["target_id"] == "904"
    assert items[2]["publication"]["username"] == "fixture_public"
    assert "publication" not in items[3]
    assert report["counts"] == {"ok": 3, "error": 1}


def test_geo_csv_never_calls_unverified_publication_a_success(monkeypatch):
    status, payload = _get(monkeypatch, "/api/miniapp/operation/5/log.csv", _Geo())
    assert status == 200
    rows = list(csv.DictReader(io.StringIO(payload.lstrip("\ufeff"))))
    assert len(rows) == 4
    assert [row["ID созданного ресурса"] for row in rows] == ["9007199254741007", "202", "203", ""]
    assert "не подтвержд" in rows[0]["Публичный адрес"].lower()
    assert "нет данных" in rows[1]["Публичный адрес"].lower()
    assert "не проверен" in rows[2]["Публичный адрес"].lower()
    assert rows[2]["ID цели плана"] == "904"
    assert rows[0]["Статус"] != "Успешно"
    status, errors = _get(monkeypatch, "/api/miniapp/operation/5/log.csv?status=error", _Geo())
    assert status == 200 and "Отклонённая цель" in errors and "Ресурс А" not in errors


async def _signed_routes(monkeypatch, dsn):
    from urllib.parse import urlsplit

    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from services import mini_app_api, mini_app_operations
    from services.mini_app_auth import make_token

    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    owner, other = 97300, 97301
    key = "disposable-operation-publication-fixture"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: key)
    auth = {"Authorization": "Bearer " + make_token(owner, key)}
    foreign = {"Authorization": "Bearer " + make_token(other, key)}
    async with asyncpg.create_pool(dsn, min_size=1, max_size=2) as pool:
        op_id = await pool.fetchval(
            "INSERT INTO operation_queue(owner_id,op_type,status) VALUES($1,'global_presence_channel','done') RETURNING id", owner)
        try:
            await pool.executemany("""INSERT INTO operation_log(op_id,step_num,target,status,message)
                VALUES($1,$2,$3,$4,$5)""",
                [(op_id,r["step_num"],r["target"],r["status"],r["message"]) for r in ROWS])
            app = web.Application()
            mini_app_operations.setup_routes(app, pool)
            async with TestClient(TestServer(app)) as client:
                root = f"/api/miniapp/operation/{op_id}"
                for part in ("/log", "/log.csv"):
                    assert (await client.get(root + part)).status == 401
                    assert (await client.get(root + part, headers=foreign)).status == 404
                resp = await client.get(root + "/log?limit=1&offset=1", headers=auth)
                data = await resp.json()
                assert resp.status == 200, data
                assert data["logs"][0]["publication"]["channel_id"] == "202"
                assert data["logs"][0]["publication"]["state"] == "unknown"
                assert data["page"]["has_more"]
                resp = await client.get(root + "/log.csv", headers=auth)
                actual = list(csv.DictReader(io.StringIO((await resp.text()).lstrip("\ufeff"))))
                assert resp.status == 200 and len(actual) == 4
                assert actual[0]["ID созданного ресурса"] == "9007199254741007"
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE id=$1 AND owner_id=$2",op_id,owner)


def test_signed_publication_receipts_on_disposable_postgres(monkeypatch):
    import asyncio
    import os
    import pytest
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    asyncio.run(_signed_routes(monkeypatch, dsn))


def test_invalid_or_ambiguous_receipts_do_not_guess():
    from services.op_publication_receipt import publication_receipt
    operation = "global_presence_channel"
    assert publication_receipt(None, "ok", ROWS[0]["message"]) is None
    assert publication_receipt("publish", "ok", ROWS[0]["message"]) is None
    assert publication_receipt(operation, "ok", "prefix " + ROWS[0]["message"]) is None
    assert publication_receipt(operation, "ok", "channel_id=9223372036854775808" + _BASE) is None
    duplicate = publication_receipt(operation,"ok","channel_id=54" + _BASE
        + " | gp_target_id=2 | gp_target_id=3 | recorded_username=old | recorded_username=new")
    assert (duplicate["state"], duplicate["target_id"], duplicate["username"]) == ("unknown", None, None)
    rejected = publication_receipt(operation,"ok","channel_id=54" + _BASE
        + " | recorded_username=unused | username_err=не подтверждён")
    assert (rejected["state"], rejected["username"]) == ("unconfirmed", None)


def test_missing_creation_receipt_never_implies_publication(monkeypatch):
    class Legacy(_Geo):
        async def fetchrow(self, sql, *args):
            if "owned AS MATERIALIZED" in sql:
                return {"op_type": "global_presence_group", "journal_pruned": False, "labels": None,
                        "logs": json.dumps(await self.fetch("FROM operation_log", *args)),
                        "counts": json.dumps([{"status": "ok", "n": 2}, {"status": "error", "n": 1}])}
            return await super().fetchrow(sql, *args)

        async def fetch(self, sql, *args):
            rows = [dict(ROWS[0], id=96, message="Старая запись с @text_not_evidence"),
                    dict(ROWS[1], id=97, message=None), ROWS[3]]
            if "LEFT JOIN LATERAL" in sql:
                return [dict(r, entry_id=r["id"], op_type="global_presence_group", journal_pruned=False)
                        for r in rows]
            return rows

    pool = Legacy()
    status, report = _get(monkeypatch, "/api/miniapp/operation/5/log", pool)
    assert status == 200
    for item in report["logs"][:2]:
        assert item["status"] == "ok"
        assert item["publication"] == {
            "channel_id": None, "target_id": None, "username": None,
            "state": "missing_receipt", "label": "Нет чека создания и данных о публичном адресе",
        }
    assert report["counts"] == {"ok": 2, "error": 1}
    assert "publication" not in report["logs"][2]
    status, payload = _get(monkeypatch, "/api/miniapp/operation/5/log.csv", pool)
    assert status == 200
    rows = list(csv.DictReader(io.StringIO(payload.lstrip("\ufeff"))))
    assert all(row["Статус"] == "Запись без чека создания" for row in rows[:2])
    assert all(row["Публичный адрес"] == "Нет чека создания и данных о публичном адресе" for row in rows[:2])
    assert all(not row["ID созданного ресурса"] and not row["ID цели плана"] for row in rows[:2])
