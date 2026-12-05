"""Exercise Work Center on synthetic records and disposable PostgreSQL."""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
from zoneinfo import ZoneInfo

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from check_crm_read_path import ROOT, postgres

OWNER, OTHER = 301, 302
PATH = "/api/miniapp/crm/workbench"


async def run(dsn):
    os.environ.update({"PYTHON_DOTENV_DISABLED": "1", "DATABASE_URL": dsn,
                       "BOT_TOKEN": "1:synthetic-local-work-center",
                       "MANAGER_BOT_TOKEN": "1:synthetic-local-work-center",
                       "TG_API_ID": "1", "TG_API_HASH": "fixture"})
    from services import mini_app_crm
    from services.contacts_hub import workbench
    from services.mini_app_auth import make_token

    def auth(uid):
        return {"Authorization": "Bearer " + make_token(uid, os.environ["BOT_TOKEN"])}

    pool = await asyncpg.create_pool(dsn, min_size=2, max_size=6)
    try:
        for name in ("schema_v138.sql", "schema_v148.sql"):
            await pool.execute((ROOT / name).read_text())
        reference = datetime(2026, 11, 20, 19, 20, tzinfo=timezone.utc)
        kyiv = ZoneInfo("Europe/Kyiv")
        assert workbench.local_morning(reference, kyiv, 0).astimezone(timezone.utc).hour == 22
        summer = datetime(2026, 7, 20, 19, 20, tzinfo=timezone.utc)
        assert workbench.local_morning(summer, kyiv, 0).astimezone(timezone.utc).hour == 21

        async def insert(uid, name, due):
            cid = await pool.fetchval(
                "INSERT INTO unified_contacts(owner_id,first_name) VALUES($1,$2) RETURNING id", uid, name)
            await pool.execute(
                "INSERT INTO contact_crm(owner_id,contact_id,next_reminder_at,next_reminder_text) VALUES($1,$2,$3,'Fixture')",
                uid, cid, due)
            return cid

        overdue = await insert(OWNER, "Просрочено", reference - timedelta(minutes=3))
        today = await insert(OWNER, "Сегодня", reference + timedelta(minutes=40))
        later = await insert(OWNER, "Позже", reference + timedelta(days=1))
        other = await insert(OTHER, "Чужой контакт", reference - timedelta(days=1))
        priority_owner = 303
        queued_later = await insert(priority_owner, "Позже", reference + timedelta(days=1))
        queued_today = await insert(priority_owner, "Сегодня", reference + timedelta(minutes=20))
        priority = await workbench.queue(pool, priority_owner, kyiv, reference, "attention", 0)
        assert priority["bucket"] == "today" and priority["counts"] == {"overdue":0,"today":1,"upcoming":1}
        assert [task["contact_id"] for task in priority["tasks"]] == [str(queued_today)]
        await pool.execute("UPDATE contact_crm SET next_reminder_at=NULL WHERE contact_id=$1", queued_today)
        priority = await workbench.queue(pool, priority_owner, kyiv, reference, "attention", 0)
        assert priority["bucket"] == "upcoming" and priority["tasks"][0]["contact_id"] == str(queued_later)
        # Deliberately inconsistent synthetic row; it must never show or mutate.
        await pool.execute(
            "INSERT INTO contact_crm(owner_id,contact_id,next_reminder_at) VALUES($1,$2,$3)",
            OWNER, other, reference)
        assert (await workbench.queue(pool, OWNER, kyiv, reference, "today", 0))["tasks"][0]["contact_id"] == str(today)
        assert (await workbench.queue(pool, OWNER, kyiv, reference, "upcoming", 0))["tasks"][0]["contact_id"] == str(later)
        assert (await workbench.queue(pool, OWNER, kyiv, reference, "overdue", 0))["counts"] == {
            "overdue": 1, "today": 1, "upcoming": 1}
        for count in range(25):
            await insert(OWNER, f"Тест {count}", reference - timedelta(hours=2, minutes=count))
        first = await workbench.queue(pool, OWNER, kyiv, reference, "overdue", 0)
        next_page = await workbench.queue(pool, OWNER, kyiv, reference, "overdue", 24)
        assert first["has_more"] and not next_page["has_more"]
        assert len({t["contact_id"] for t in first["tasks"] + next_page["tasks"]}) == 26

        app = web.Application()
        mini_app_crm.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            async def act(cid, payload, uid=OWNER):
                async with client.post(f"{PATH}/{cid}/reminder", headers=auth(uid), json=payload) as response:
                    return response.status

            async with client.get(PATH, headers=auth(OWNER), params={"bucket":"overdue","offset":"24"}) as res:
                assert res.status == 200
                task, = [t for t in (await res.json())["tasks"] if t["contact_id"] == str(overdue)]
            for zone in ("Europe/Kiev", "Europe/Kyiv", "UTC"):
                async with client.get(PATH, headers=auth(OWNER), params={"tz":zone,"bucket":"attention"}) as res:
                    assert res.status == 200
                    focused = await res.json()
                    assert focused["bucket"] == "overdue" and focused["tasks"]
                    assert str(other) not in {t["contact_id"] for t in focused["tasks"]}
            async with client.get(PATH, headers=auth(OWNER), params={"tz":"not/a-zone"}) as res:
                assert res.status == 400 and (await res.json())["code"] == "unknown_timezone"
            async with client.get(PATH, headers=auth(OWNER), params={"bucket":"attention","offset":"24"}) as res:
                assert res.status == 400 and (await res.json())["error"] == "Неверный фильтр напоминаний"
            async with client.get(PATH) as res:
                assert res.status == 401

            move = {"due":task["due"], "version":task["version"], "action":"tomorrow", "tz":"Europe/Kiev"}
            assert await act(overdue, move, OTHER) == 404
            assert await act(other, move) == 404
            assert sorted(await asyncio.gather(*[act(overdue, move) for _ in range(12)])) == [200] + [409]*11
            row = await pool.fetchrow(
                "SELECT next_reminder_at, updated_at FROM contact_crm WHERE owner_id=$1 AND contact_id=$2", OWNER, overdue)
            assert row["next_reminder_at"].astimezone(kyiv).hour == 9
            assert row["next_reminder_at"].astimezone(kyiv).date() == datetime.now(kyiv).date() + timedelta(days=1)
            done = {"due":row["next_reminder_at"].isoformat(), "version":row["updated_at"].isoformat(), "action":"complete"}
            await pool.execute("ALTER TABLE contact_crm_activity ADD CONSTRAINT fixture_log_failure "
                               "CHECK (description <> 'Напоминание выполнено')")
            assert await act(overdue, done) == 500
            assert await pool.fetchval("SELECT next_reminder_at FROM contact_crm WHERE owner_id=$1 AND contact_id=$2",
                                       OWNER, overdue) == row["next_reminder_at"]
            await pool.execute("ALTER TABLE contact_crm_activity DROP CONSTRAINT fixture_log_failure")
            assert await act(overdue, done) == 200
            assert await act(overdue, done) == 409
            assert await pool.fetchval("SELECT next_reminder_at FROM contact_crm WHERE owner_id=$1 AND contact_id=$2",
                                       OWNER, overdue) is None
            assert await pool.fetchval("SELECT count(*) FROM contact_crm_activity WHERE owner_id=$1 AND contact_id=$2",
                                       OWNER, overdue) == 2
        print("OK: local time and DST, pagination, owner isolation, atomic history, conflict, complete and snooze")
    finally:
        await pool.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, required=True)
    args = parser.parse_args()
    with postgres(args.pg_bin.resolve(strict=True)) as dsn:
        asyncio.run(run(dsn))
