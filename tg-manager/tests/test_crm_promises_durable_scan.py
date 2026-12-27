"""A partial CRM scan is not a durable processed receipt.

Run only with an independently migrated disposable loopback PostgreSQL database.
The trigger simulates a failed or silently omitted write to a synthetic row.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import ai_gateway, crm_promises as cp, dialog_rules, mini_app_api, mini_app_uch
from services.mini_app_auth import make_token
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401

OWNER, OTHER, PEER = 993884, 993885, 7700993884
PRIVATE = "SYNTHETIC_PRIVATE_FAILED_WRITE"
SECRET = "1:disposable-promises-receipt-only"


def conversation(now):
    # Exact real local-rule cues: two unrelated promises and two product wishes.
    lines = [
        ("user", "Оплачу завтра"),
        ("user", "Перезвоню завтра"),
        ("user", "Есть ли синее платье размер M?"),
        ("assistant", "К сожалению, нет в наличии."),
        ("user", "Сообщите, когда появится"),
        ("user", "Сколько стоит красное пальто?"),
        ("assistant", "Красное пальто 5000 грн"),
        ("user", "Дороговато, за 4000 возьму"),
    ]
    start = now - timedelta(minutes=20)
    return [{"role": role, "content": text, "at": (start + timedelta(seconds=i)).isoformat()}
            for i, (role, text) in enumerate(lines)]


@pytest.mark.asyncio
@pytest.mark.parametrize("table,behavior", [
    ("crm_promises", "exception"), ("crm_wishes", "exception"),
    ("crm_promises", "omitted"), ("crm_wishes", "omitted"),
])
async def test_partial_signed_scan_keeps_watermark_and_retries_without_duplicates(
        monkeypatch, migrated_local_dsn, table, behavior, caplog):
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: SECRET)
    monkeypatch.setenv("BOT_TOKEN", SECRET)
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: False)
    calls = []

    async def no_model(*args, **kwargs):
        calls.append(True)
        return None

    monkeypatch.setattr(ai_gateway, "complete", no_model)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    history = conversation(now)
    last_at = datetime.fromisoformat(history[-1]["at"])
    old = now - timedelta(minutes=30)

    msgs = [{"direction": "in" if m["role"] == "user" else "out",
             "text": m["content"], "at": m["at"]} for m in history]
    assert len(dialog_rules.promises(msgs, timezone.utc)) == 2
    assert len(dialog_rules.wishes(msgs)) == 2

    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        contacts = {}
        for owner, events, stamp in [
            (OWNER, history, last_at),
            (OTHER, [{"role": "user", "content": "Оплачу завтра OTHER_FIXTURE",
                      "at": last_at.isoformat()}], last_at),
        ]:
            contacts[owner] = str(await pool.fetchval(
                "INSERT INTO unified_contacts(owner_id,telegram_user_id) VALUES($1,$2) RETURNING id",
                owner, PEER))
            await pool.execute(
                "INSERT INTO bot_sales_dialogs(owner_id,bot_id,customer_chat_id,history,last_at) "
                "VALUES($1,$2,$3,$4::jsonb,$5)",
                owner, owner+1000, PEER, json.dumps(events, ensure_ascii=False), stamp)
        cid = contacts[OWNER]
        await pool.execute(
            "INSERT INTO crm_promise_scans(owner_id,contact_id,scanned_until) VALUES($1,$2::uuid,$3)",
            OWNER, cid, old)
        field = "quote" if table == "crm_promises" else "item"
        fragment = "Перезвоню" if table == "crm_promises" else "красное пальто"
        failure = f"RAISE EXCEPTION '{PRIVATE}';" if behavior == "exception" else "RETURN NULL;"
        # All SQL identifiers/values are fixed synthetic fixture constants above.
        await pool.execute(f"""
            CREATE FUNCTION fixture_crm_scan_failure() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
              IF NEW.owner_id = {OWNER} AND NEW.{field} LIKE '%{fragment}%' THEN
                {failure}
              END IF;
              RETURN NEW;
            END; $$;
            CREATE TRIGGER fixture_crm_scan_failure BEFORE INSERT ON {table}
            FOR EACH ROW EXECUTE FUNCTION fixture_crm_scan_failure();
        """)

        async def rows(name, owner=OWNER):
            return await pool.fetch(
                f"SELECT id,fingerprint FROM {name} WHERE owner_id=$1 AND contact_id=$2::uuid ORDER BY id",
                owner, contacts[owner])

        async def mark(owner=OWNER):
            return await pool.fetchval(
                "SELECT scanned_until FROM crm_promise_scans WHERE owner_id=$1 AND contact_id=$2::uuid",
                owner, contacts[owner])

        app = web.Application()
        mini_app_uch.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            async def scan(contact, actor):
                headers = {"Authorization": "Bearer " + make_token(actor, SECRET)} if actor else {}
                async with client.post(f"/api/miniapp/uch/contacts/{contact}/crm/promises/scan",
                                       headers=headers, json={}) as resp:
                    return resp.status, await resp.json()

            assert (await scan(cid, 0))[0] == 401
            assert (await scan(contacts[OTHER], OWNER))[0] == 404
            assert await mark() == old and not await rows("crm_promises")
            status, partial = await scan(cid, OWNER)
            # Retain confirmed rows, but never report the whole scan successful.
            watermark = await mark()
            assert (status, watermark) == (503, old), f"HTTP={status}, watermark advanced={watermark != old}"
            assert partial["ok"] is False and partial["partial"] is True
            assert partial["by"] == "rules" and partial["found"] == 2
            assert partial["failed"] == 1 and partial["error"] == partial["note"]
            expected_p = 1 if table == "crm_promises" else 2
            expected_w = 1 if table == "crm_wishes" else 2
            assert (partial["added"], partial["wishes"]) == (expected_p, expected_w)
            successful_p = await rows("crm_promises")
            successful_w = await rows("crm_wishes")
            assert (len(successful_p), len(successful_w)) == (expected_p, expected_w)
            assert await mark() == old, "partial scan advanced the prior watermark"
            assert await mark(OTHER) is None and not await rows("crm_promises", OTHER)

            # Automatic retry still fails for A, but B's valid work is counted.
            assert await cp.scan_recent(pool) == 1
            assert await mark() == old and await mark(OTHER) == last_at
            assert await rows("crm_promises") == successful_p
            assert await rows("crm_wishes") == successful_w
            assert len(await rows("crm_promises", OTHER)) == 1

            # Remove failure, append a later message while old work is pending.
            await pool.execute(f"DROP TRIGGER fixture_crm_scan_failure ON {table}")
            latest = now - timedelta(minutes=1)
            history.append({"role": "user", "content": "Приеду послезавтра", "at": latest.isoformat()})
            await pool.execute(
                "UPDATE bot_sales_dialogs SET history=$3::jsonb,last_at=$4 "
                "WHERE owner_id=$1 AND customer_chat_id=$2",
                OWNER, PEER, json.dumps(history, ensure_ascii=False), latest)
            assert await cp.scan_recent(pool) == 1
            assert await mark() == latest
            all_p, all_w = await rows("crm_promises"), await rows("crm_wishes")
            assert len(all_p) == 3 and len(all_w) == 2
            assert all(r in all_p for r in successful_p) and all(r in all_w for r in successful_w)
            assert len({r["fingerprint"] for r in all_p}) == 3
            assert len({r["fingerprint"] for r in all_w}) == 2
            assert await cp.scan_recent(pool) == 0
            # The existing exact fingerprint may belong to a manually recorded row,
            # so quote/source-based dedupe alone cannot prove the conflict.
            await pool.execute("UPDATE crm_promises SET source='manual',quote=NULL WHERE id=$1", all_p[0]["id"])
            status, repeated = await scan(cid, OWNER)
            assert status == 200 and repeated["added"] == 0
            assert await rows("crm_promises") == all_p and await rows("crm_wishes") == all_w
            assert await mark() == latest and await mark(OTHER) == last_at
            assert not calls and PRIVATE not in caplog.text and PRIVATE not in str(partial)


async def marker_fixture(pool, now, with_records=True, *, later_dialog=False):
    newest = now - timedelta(minutes=10)
    prior = now - timedelta(minutes=20)
    dialog_at = now - timedelta(minutes=1) if later_dialog else newest
    contacts = {}
    for owner, text, stamp in (
        (OWNER, "Оплачу завтра" if with_records else "Добрый день", dialog_at),
        (OTHER, "Перезвоню завтра", newest),
    ):
        contacts[owner] = str(await pool.fetchval(
            "INSERT INTO unified_contacts(owner_id,telegram_user_id) VALUES($1,$2) RETURNING id", owner, PEER))
        await pool.execute(
            "INSERT INTO bot_sales_dialogs(owner_id,bot_id,customer_chat_id,history,last_at) "
            "VALUES($1,$2,$3,$4::jsonb,$5)", owner, owner+1000, PEER,
            json.dumps([{"role": "user", "content": text, "at": newest.isoformat()}],
                       ensure_ascii=False), stamp)
    await pool.execute(
        "INSERT INTO crm_promise_scans(owner_id,contact_id,scanned_until) VALUES($1,$2::uuid,$3)",
        OWNER, contacts[OWNER], prior)
    return contacts, prior, newest, dialog_at


async def marker_fault(pool, behavior, after):
    failure = f"RAISE EXCEPTION '{PRIVATE}';" if behavior == "exception" else "RETURN NULL;"
    # Fixed synthetic owner and a fixture timestamp only.
    await pool.execute(f"""
        CREATE FUNCTION fixture_marker_failure() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF NEW.owner_id = {OWNER} AND NEW.scanned_until > TIMESTAMPTZ '{after.isoformat()}' THEN
            {failure}
          END IF;
          RETURN NEW;
        END; $$;
        CREATE TRIGGER fixture_marker_failure BEFORE INSERT OR UPDATE ON crm_promise_scans
        FOR EACH ROW EXECUTE FUNCTION fixture_marker_failure();
    """)


async def marker(pool, contacts, owner=OWNER):
    return await pool.fetchval(
        "SELECT scanned_until FROM crm_promise_scans WHERE owner_id=$1 AND contact_id=$2::uuid",
        owner, contacts[owner])


async def promise_ids(pool, contacts, owner=OWNER):
    return await pool.fetch(
        "SELECT id,fingerprint FROM crm_promises WHERE owner_id=$1 AND contact_id=$2::uuid ORDER BY id",
        owner, contacts[owner])


def prohibit_model(monkeypatch):
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: SECRET)
    monkeypatch.setenv("BOT_TOKEN", SECRET)
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: False)
    calls = []
    async def no_model(*args, **kwargs):
        calls.append(True)
        return None
    monkeypatch.setattr(ai_gateway, "complete", no_model)
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize("behavior", ["exception", "omitted"])
@pytest.mark.parametrize("with_records", [True, False])
async def test_unconfirmed_primary_watermark_is_not_success(
        monkeypatch, migrated_local_dsn, behavior, with_records, caplog):
    calls = prohibit_model(monkeypatch)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        contacts, prior, newest, _ = await marker_fixture(pool, now, with_records)
        await marker_fault(pool, behavior, prior)
        app = web.Application()
        mini_app_uch.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            async def scan(contact, actor):
                headers = {"Authorization": "Bearer " + make_token(actor, SECRET)}
                async with client.post(f"/api/miniapp/uch/contacts/{contact}/crm/promises/scan",
                                       headers=headers, json={}) as resp:
                    return resp.status, await resp.json()
            assert (await scan(contacts[OTHER], OWNER))[0] == 404
            status, result = await scan(contacts[OWNER], OWNER)
            assert status == 503 and result["partial"] is True and result["watermark_confirmed"] is False
            assert result["failed"] == 0 and result["added"] == int(with_records)
            original = await promise_ids(pool, contacts)
            assert len(original) == int(with_records)
            assert await marker(pool, contacts) == prior
            assert await marker(pool, contacts, OTHER) is None
            # Failed A never counted, B never starved by the local DB fault.
            assert await cp.scan_recent(pool) == 1
            assert await marker(pool, contacts) == prior
            assert await marker(pool, contacts, OTHER) == newest
            assert await promise_ids(pool, contacts) == original
            await pool.execute("DROP TRIGGER fixture_marker_failure ON crm_promise_scans")
            assert await cp.scan_recent(pool) == int(with_records)
            assert await marker(pool, contacts) == newest
            assert await promise_ids(pool, contacts) == original
            assert await cp.scan_recent(pool) == 0
            status, result = await scan(contacts[OWNER], OWNER)
            assert status == 200 and result["added"] == 0
            assert not calls and PRIVATE not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("behavior", ["exception", "omitted"])
async def test_unconfirmed_secondary_watermark_does_not_count_processed(
        monkeypatch, migrated_local_dsn, behavior, caplog):
    calls = prohibit_model(monkeypatch)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        contacts, _, newest, dialog_at = await marker_fixture(pool, now, later_dialog=True)
        # Primary receipt for the newest actual message is valid; only a later
        # dialogue watermark (secondary pass) is rejected.
        await marker_fault(pool, behavior, newest)
        assert await cp.scan_recent(pool) == 1, "A's secondary watermark was never confirmed"
        assert await marker(pool, contacts) == newest < dialog_at
        assert await marker(pool, contacts, OTHER) == newest
        original = await promise_ids(pool, contacts)
        assert len(original) == 1
        await pool.execute("DROP TRIGGER fixture_marker_failure ON crm_promise_scans")
        assert await cp.scan_recent(pool) == 0
        assert await marker(pool, contacts) == dialog_at
        assert await promise_ids(pool, contacts) == original
        assert await cp.scan_recent(pool) == 0
        assert not calls and PRIVATE not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("failed,unsafe_note,expected", [
    (1, "Личные данные: " + PRIVATE, "Разбор не завершён: не подтверждено записей — 1."),
    (0, "Connection was closed; account " + PRIVATE, "Не подтверждена отметка разбора."),
    (PRIVATE, {"private": PRIVATE}, "Разбор не завершён."),
])
async def test_partial_receipt_text_is_fixed_and_never_echoes_private_note(
        monkeypatch, migrated_local_dsn, failed, unsafe_note, expected, caplog):
    calls = prohibit_model(monkeypatch)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        contacts, prior, _, _ = await marker_fixture(pool, now)
        async def unchecked_note(_pool, actor, contact):
            assert actor == OWNER and contact == contacts[OWNER]
            return {"found": 2, "added": 1, "wishes": 1, "by": "rules",
                    "partial": True, "failed": failed, "watermark_confirmed": False,
                    "note": unsafe_note}
        monkeypatch.setattr(cp, "scan_contact", unchecked_note)
        app = web.Application()
        mini_app_uch.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            headers = {"Authorization": "Bearer " + make_token(OWNER, SECRET)}
            async with client.post(f"/api/miniapp/uch/contacts/{contacts[OWNER]}/crm/promises/scan",
                                   headers=headers, json={}) as resp:
                assert resp.status == 503
                data = await resp.json()
            expected += " Уже сохранённые записи останутся. Повторите разбор."
            assert data["note"] == data["error"] == expected
            assert data["failed"] == (failed if type(failed) is int else None)
            assert (data["found"], data["added"], data["wishes"]) == (2, 1, 1)
            assert data["ok"] is False and data["partial"] is True and data["watermark_confirmed"] is False
            assert data["by"] == "rules" and PRIVATE not in str(data) and PRIVATE not in caplog.text
            assert not calls and await marker(pool, contacts) == prior
