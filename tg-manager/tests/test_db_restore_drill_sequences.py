"""Sequence guards for the automatic restore rehearsal, with disposable data only."""
import io
import json
import os
import tarfile
from unittest.mock import AsyncMock, Mock

import pytest

from services import db_backup as bk
from tests.test_backup_drill_s3_and_owner_data import _drop, _fresh

needs_pg = pytest.mark.skipif(not os.getenv("INFRAGRAM_TEST_DSN"), reason="disposable PostgreSQL required")


def archive(sequences, *, called=None):
    manifest = {"version": 1, "tables": ["drill_notes"], "sequences": sequences}
    if called is not None:
        manifest["sequence_is_called"] = called
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, raw in (("manifest.json", json.dumps(manifest).encode()),
                          ("data/drill_notes.csv", b"id,body\n1,archive\n")):
            entry = tarfile.TarInfo(name)
            entry.size = len(raw)
            tar.addfile(entry, io.BytesIO(raw))
    return buf.getvalue()


@needs_pg
@pytest.mark.asyncio
async def test_drill_rejects_missing_wrong_kind_and_changed_bounds_without_touching_data():
    db = "drill_seq_defects"
    pool = await _fresh(db)
    try:
        await pool.execute("""
            CREATE TABLE public.drill_notes(id int, body text);
            INSERT INTO public.drill_notes VALUES (11,'unchanged');
            CREATE TABLE public.wrong_kind(id int);
            CREATE SCHEMA other_drill;
            CREATE SEQUENCE other_drill.missing_home;
            CREATE SEQUENCE public.too_small AS SMALLINT MAXVALUE 30 START WITH 15;
            CREATE SEQUENCE public."счётчик""двойной" INCREMENT BY -1 MINVALUE -30 MAXVALUE -1 START WITH -2;
        """)
        await pool.execute("""SELECT setval('public.too_small', 18, false)""")
        before = [tuple(await pool.fetchrow(f"SELECT last_value,is_called FROM {seq}"))
                  for seq in ('public.too_small', 'public."счётчик""двойной"', 'other_drill.missing_home')]
        entries = {"missing_home": 2, "wrong_kind": 10, "too_small": 31, 'счётчик"двойной': -30}
        report = await bk.restore_drill(pool, archive(entries, called=dict.fromkeys(entries, False)))
        assert not report["ok"]
        assert report["rows"] == 1
        assert report["sequence_checks"] == {
            "recorded": 4, "checked": 1, "missing": ["missing_home", "wrong_kind"],
            "out_of_range": ["too_small"],
        }
        assert [tuple(await pool.fetchrow(f"SELECT last_value,is_called FROM {seq}"))
                for seq in ('public.too_small', 'public."счётчик""двойной"', 'other_drill.missing_home')] == before
        assert await pool.fetchval("SELECT body FROM public.drill_notes") == "unchanged"
        assert await pool.fetchval("SELECT to_regclass('pg_temp.drill_notes') IS NULL")
    finally:
        await pool.close()
        await _drop(db)


@needs_pg
@pytest.mark.asyncio
async def test_drill_sequence_identity_is_exact_and_ranges_are_inclusive():
    db = "drill_seq_limits"
    pool = await _fresh(db)
    try:
        exact = "ф" * 31 + "a"  # 63 bytes in this test database
        await pool.execute(f"""
            CREATE TABLE public.drill_notes(id int, body text);
            CREATE SEQUENCE public."{exact}" MINVALUE -3 MAXVALUE 9 START WITH 1;
            CREATE SEQUENCE public.lower_bound MINVALUE -10 MAXVALUE 10 START WITH 1;
        """)
        same_prefix = await bk.restore_drill(pool, archive({exact + "b": 9}))
        assert same_prefix["ok"] is False
        assert same_prefix["sequence_checks"]["missing"] == [exact + "b"]

        valid = await bk.restore_drill(pool, archive({exact: 9, "lower_bound": -10}))
        assert valid["ok"] is True
        assert valid["sequence_checks"] == {"recorded": 2, "checked": 2, "missing": [], "out_of_range": []}
        assert tuple(await pool.fetchrow(f'SELECT last_value,is_called FROM public."{exact}"')) == (1, False)
        assert tuple(await pool.fetchrow('SELECT last_value,is_called FROM public.lower_bound')) == (1, False)
    finally:
        await pool.close()
        await _drop(db)


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [[], {"counter": True}, {"counter": 2**63}, {"bad\0id": 4}])
async def test_drill_rejects_a_malformed_manifest_before_pool_acquire(bad):
    pool = Mock(acquire=Mock(side_effect=AssertionError("unexpected pool access")))
    with pytest.raises(ValueError, match="состояние последовательностей"):
        await bk.restore_drill(pool, archive(bad))
    pool.acquire.assert_not_called()


@needs_pg
@pytest.mark.asyncio
async def test_backup_keeps_both_copies_and_warns_on_counter_rehearsal(monkeypatch, caplog):
    db = "drill_seq_warning"
    pool = await _fresh(db)
    try:
        await pool.execute("""
            CREATE TABLE public.drill_notes(id int, body text);
            CREATE SEQUENCE public.limit_counter MAXVALUE 3;
        """)
        payload = archive({"absent_fixture_counter": 2, "limit_counter": 4})
        s3 = AsyncMock(return_value="fixture-archive")
        telegram = AsyncMock(return_value=1)
        monkeypatch.setenv("DB_BACKUP_ENCRYPT", "0")
        monkeypatch.setattr(bk, "backup_chat_id", lambda: 1)
        monkeypatch.setattr(bk, "create_archive", AsyncMock(return_value=payload))
        monkeypatch.setattr(bk, "upload_to_s3", s3)
        monkeypatch.setattr(bk, "send_backup", telegram)

        result = await bk.run_backup_once(pool, object(), drill=True)
        assert result["ok"] is True and result["verified"] is True
        assert result["drill"]["ok"] is False
        s3.assert_awaited_once()
        telegram.assert_awaited_once()
        assert s3.await_args.args[0] == payload and telegram.await_args.args[2] == payload
        caption = telegram.await_args.kwargs["caption_note"]
        assert "Счётчики: отсутствуют 1, вне границ 1" in caption
        assert "отсутствуют счётчики=1, вне границ=1" in caplog.text
        for marker in ("absent_fixture_counter", "limit_counter"):
            assert marker not in caption and marker not in caplog.text
        assert tuple(await pool.fetchrow("SELECT last_value,is_called FROM public.limit_counter")) == (1, False)
    finally:
        await pool.close()
        await _drop(db)


@needs_pg
@pytest.mark.asyncio
async def test_catalog_only_drill_does_not_require_sequence_select_or_ownership():
    import asyncpg
    from tests.test_backup_drill_s3_and_owner_data import _create_test_login, _db

    from uuid import uuid4

    suffix = uuid4().hex
    db, role = "fixture_bk_db_" + suffix, "fixture_bk_login_" + suffix
    pool = await _fresh(db)
    role_created = False
    try:
        password = await _create_test_login(pool, role)
        role_created = True
        await pool.execute(f"""
            CREATE TABLE public.drill_notes(id int, body text);
            CREATE SEQUENCE public.drill_owner_only;
            GRANT SELECT ON public.drill_notes TO {role};
        """)
        role_pool = await asyncpg.create_pool(_db(db), user=role, password=password, min_size=1, max_size=1)
        try:
            assert await role_pool.fetchval("SELECT current_user") == role
            assert not await role_pool.fetchval("SELECT has_sequence_privilege('public.drill_owner_only', 'SELECT')")
            assert not await role_pool.fetchval("SELECT has_sequence_privilege('public.drill_owner_only', 'UPDATE')")
            report = await bk.restore_drill(role_pool, archive({"drill_owner_only": 5}))
            assert report["ok"] and report["sequence_checks"]["checked"] == 1
        finally:
            await role_pool.close()
        assert tuple(await pool.fetchrow("SELECT last_value,is_called FROM public.drill_owner_only")) == (1, False)
    finally:
        await pool.close()
        await _drop(db)
        if role_created:
            admin = await asyncpg.connect(os.environ["INFRAGRAM_TEST_DSN"])
            try:
                await admin.execute(f"DROP ROLE {role}")
            finally:
                await admin.close()
