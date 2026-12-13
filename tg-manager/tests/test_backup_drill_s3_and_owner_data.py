"""Бэкап проверяется восстановлением, копия уходит в S3, данные владельца
выгружаются и удаляются по его запросу.

Postgres-части пропускаются без INFRAGRAM_TEST_DSN (в CI база есть).
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import re
import secrets
import zipfile
from datetime import datetime

import pytest

from services import db_backup as bk

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
needs_pg = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# ── S3: подпись совпадает с эталоном botocore ───────────────────────────────
def test_s3_signature_matches_botocore_reference():
    """Эталон снят с botocore.auth.S3SigV4Auth на тех же данных (2026-11-02)."""
    cfg = {"endpoint": "https://s3.example.com", "bucket": "my-bucket",
           "access": "AKIDEXAMPLE",
           "secret": "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY", "region": "us-east-1"}
    url, h = bk.s3_sign_put(cfg, "infragram/a.tar.gz.enc", b"hello backup",
                            datetime(2026, 11, 2, 6, 32, 2))
    assert url == "https://s3.example.com/my-bucket/infragram/a.tar.gz.enc"
    assert h["Authorization"].endswith(
        "Signature=e0fd9f544f1c8323dd5c7afcc8afa2477522109567a1a1cf1b1cd775d521072d")
    assert h["x-amz-date"] == "20261102T063202Z"


def test_s3_is_off_without_config(monkeypatch):
    for k in ("BACKUP_S3_ENDPOINT", "BACKUP_S3_BUCKET", "BACKUP_S3_ACCESS_KEY",
              "BACKUP_S3_SECRET_KEY"):
        monkeypatch.delenv(k, raising=False)
    assert _run(bk.upload_to_s3(b"x", "f")) is None


@pytest.mark.parametrize("status", [200, 307, 308, 403])
def test_s3_only_puts_to_the_signed_endpoint(monkeypatch, status):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    signed_url = "https://unused.invalid/test/test.gz"
    signed_headers = {"x-amz-content-sha256": "synthetic"}
    payload = b"synthetic backup"
    calls = []

    class Reply:
        async def text(self):
            pytest.fail("No provider error body should be read")

    reply = Reply()
    reply.status = status

    @asynccontextmanager
    async def put(url, *, data, headers, **options):
        calls.append(url)
        assert url == signed_url
        assert data == payload and headers == signed_headers
        assert options.get("allow_redirects") is False
        yield reply

    @asynccontextmanager
    async def session(*args, **kwargs):
        yield SimpleNamespace(put=put)

    monkeypatch.setattr(bk, "_s3_config", lambda: {"prefix": "test/"})
    monkeypatch.setattr(bk, "s3_sign_put", lambda *args: (signed_url, signed_headers))
    monkeypatch.setattr("aiohttp.ClientSession", session)
    if status < 300:
        assert _run(bk.upload_to_s3(payload, "test.gz")) == "test/test.gz"
    else:
        with pytest.raises(bk._BackupS3Rejected, match=f"HTTP {status}") as caught:
            _run(bk.upload_to_s3(payload, "test.gz"))
        assert caught.value.status == status
    assert calls == [signed_url]


@pytest.mark.parametrize("status", [None, 403, 307])
def test_s3_failure_does_not_cancel_telegram_copy(monkeypatch, caplog, status):
    import tarfile
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        raw = b"id\n1\n"
        info = tarfile.TarInfo("data/t.csv")
        info.size = len(raw)
        tar.addfile(info, io.BytesIO(raw))
        manifest = b'{"version": 1, "tables": ["t"]}'
        info = tarfile.TarInfo("manifest.json")
        info.size = len(manifest)
        tar.addfile(info, io.BytesIO(manifest))
    arch = buf.getvalue()

    async def _arch(pool, **k):
        return arch

    async def _boom(payload, name):
        if status is not None:
            raise bk._BackupS3Rejected(status)
        raise RuntimeError("synthetic private transport diagnostic")

    sent = []

    class _Bot:
        async def send_document(self, chat_id, document, caption=None, **kw):
            sent.append(caption)

    monkeypatch.setattr(bk, "backup_chat_id", lambda: 1)
    monkeypatch.setattr(bk, "create_archive", _arch)
    monkeypatch.setattr(bk, "upload_to_s3", _boom)
    res = _run(bk.run_backup_once(object(), _Bot()))
    assert res["ok"] is True and sent
    assert "synthetic private transport diagnostic" not in caplog.text
    assert "synthetic private transport diagnostic" not in repr(res)
    if status is not None:
        assert f"HTTP {status}" in res["s3_error"]
        assert f"HTTP {status}" in caplog.text
    else:
        assert res["s3_error"] == "не удалось сохранить копию в S3"
        assert "RuntimeError" in caplog.text


def test_csv_row_count_respects_quoted_newlines():
    assert bk._csv_rows(b'id,note\n1,"a\nb"\n2,c\n') == 2


# ── Учение восстановления ───────────────────────────────────────────────────
def _db(name):
    return re.sub(r"/[^/?]+(\?|$)", rf"/{name}\1", DSN, count=1)


async def _fresh(name):
    import asyncpg
    admin = await asyncpg.connect(DSN)
    try:
        await admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        await admin.execute(f"CREATE DATABASE {name}")
    finally:
        await admin.close()
    return await asyncpg.create_pool(_db(name), min_size=1, max_size=2)


async def _create_test_login(pool, role: str) -> str:
    """Create an unprivileged, disposable login under both trust and SCRAM."""
    password = secrets.token_hex(24)
    statement = await pool.fetchval(
        "SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', $1::text, $2::text)",
        role, password,
    )
    await pool.execute(statement)
    return password


async def _drop(name):
    import asyncpg
    admin = await asyncpg.connect(DSN)
    try:
        await admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
    finally:
        await admin.close()


@needs_pg
def test_restore_drill_restores_and_leaves_no_trace():
    async def go():
        pool = await _fresh("bkp_drill")
        try:
            async with pool.acquire() as c:
                await c.execute("CREATE TABLE notes(id serial PRIMARY KEY, body text)")
                await c.execute("INSERT INTO notes(body) VALUES ('a'), (E'мульти\\nстрока'), ('c')")
            arch = await bk.create_archive(pool, exclude=set())
            manifest, _ = bk.parse_archive(arch)
            assert manifest["row_counts"]["notes"] == 3  # one field spans two CSV lines
            rep = await bk.restore_drill(pool, arch)
            assert rep["ok"] is True and rep["tables"] == 1 and rep["rows"] == 3
            restored = await bk.restore_archive(pool, arch)
            assert restored == {"restored": ["notes"], "skipped": [], "rows": 3}
            async with pool.acquire() as c:
                assert await c.fetchval(
                    "SELECT count(*) FROM pg_namespace WHERE nspname='restore_drill_tmp'") == 0
                assert await c.fetchval("SELECT count(*) FROM notes") == 3
        finally:
            await pool.close()
            await _drop("bkp_drill")
    _run(go())


@needs_pg
def test_restore_drill_reports_missing_tables_even_when_copy_succeeds():
    async def go():
        pool = await _fresh("bkp_drill_missing")
        try:
            async with pool.acquire() as c:
                for name in ("retained", "missing"):
                    await c.execute(f"CREATE TABLE {name}(id integer)")
                    await c.execute(f"INSERT INTO {name} VALUES(1)")
            archive = await bk.create_archive(pool, exclude=set())
            await pool.execute("DROP TABLE missing")
            partial = await bk.restore_drill(pool, archive)
            assert partial.pop("sequence_checks") == {
                "recorded": 0, "checked": 0, "missing": [], "out_of_range": [],
            }
            assert partial == {"ok": False, "tables": 1, "rows": 1,
                               "mismatched": [], "skipped": ["missing"]}
            await pool.execute("DROP TABLE retained")
            absent = await bk.restore_drill(pool, archive)
            assert absent.pop("sequence_checks") == {
                "recorded": 0, "checked": 0, "missing": [], "out_of_range": [],
            }
            assert absent == {"ok": False, "tables": 0, "rows": 0,
                              "mismatched": [], "skipped": ["missing", "retained"]}
        finally:
            await pool.close()
            await _drop("bkp_drill_missing")
    _run(go())


# ── Данные владельца ────────────────────────────────────────────────────────
@needs_pg
def test_owner_export_and_delete():
    from services import owner_data, token_vault

    async def go():
        pool = await _fresh("owner_data_t")
        try:
            async with pool.acquire() as c:
                await c.execute("""CREATE TABLE platform_users(user_id bigint PRIMARY KEY,
                                   username text, first_name text, notes text)""")
                await c.execute("CREATE TABLE payments(id serial, owner_id bigint, amount int)")
                await c.execute("""CREATE TABLE channels(id serial PRIMARY KEY,
                                   owner_id bigint, title text)""")
                await c.execute("""CREATE TABLE posts(id serial, owner_id bigint,
                                   channel_id int REFERENCES channels(id), body text)""")
                await c.execute("CREATE TABLE tg_accounts(id serial, owner_id bigint, session_str text)")
                await c.execute("INSERT INTO platform_users VALUES (1,'own','Имя','n'),(2,'x','Y',null)")
                await c.execute("INSERT INTO payments(owner_id, amount) VALUES (1, 10)")
                await c.execute("INSERT INTO channels(owner_id, title) VALUES (1,'мой'),(2,'чужой')")
                await c.execute("INSERT INTO posts(owner_id, channel_id, body) VALUES (1,1,'p')")
                await c.execute("INSERT INTO tg_accounts(owner_id, session_str) VALUES (1,$1)",
                                token_vault.encrypt_token("1AgAOMTQ5LjE1NC4xNjcuNTAB"))

            blob, counts = await owner_data.export_owner_data(pool, 1)
            assert counts["channels"] == 1 and counts["platform_users"] == 1
            with zipfile.ZipFile(io.BytesIO(blob)) as zf:
                acc = json.loads(zf.read("tg_accounts.json"))
                assert acc[0]["session_str"] == "<зашифровано>"
                assert "чужой" not in zf.read("channels.json").decode()

            res = await owner_data.delete_owner_data(pool, 1)
            assert res["deleted"]["channels"] == 1 and res["deleted"]["posts"] == 1
            async with pool.acquire() as c:
                assert await c.fetchval("SELECT count(*) FROM channels WHERE owner_id=1") == 0
                assert await c.fetchval("SELECT count(*) FROM channels WHERE owner_id=2") == 1
                assert await c.fetchval("SELECT count(*) FROM payments WHERE owner_id=1") == 1
                row = await c.fetchrow("SELECT username, first_name FROM platform_users WHERE user_id=1")
                assert row["username"] is None and row["first_name"] is None
        finally:
            await pool.close()
            await _drop("owner_data_t")
    _run(go())


def test_my_data_commands_are_wired_and_not_gated():
    main = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
    assert "dp.include_router(my_data_handler.router)" in main
    gate = open(os.path.join(ROOT, "bot", "middlewares", "subscription_gate.py"),
                encoding="utf-8").read()
    assert '["/delete_my_data"]' in gate
    h = open(os.path.join(ROOT, "bot", "handlers", "my_data.py"), encoding="utf-8").read()
    assert "CONFIRM_WORD" in h and 'F.chat.type == "private"' in h


@needs_pg
def test_restore_drills_are_isolated_from_existing_schema_and_each_other():
    async def go():
        pool = await _fresh("bkp_drill_concurrent")
        try:
            await pool.execute("""
                CREATE SCHEMA restore_drill_tmp;
                CREATE TABLE restore_drill_tmp.notes(id int);
                INSERT INTO restore_drill_tmp.notes VALUES (91);
                CREATE TABLE public.notes(id int, body text);
                INSERT INTO public.notes VALUES (1, 'normal');
            """)
            archive = await bk.create_archive(pool, exclude=set())
            results = await asyncio.wait_for(
                asyncio.gather(bk.restore_drill(pool, archive), bk.restore_drill(pool, archive)),
                timeout=10,
            )
            expected = {"ok": True, "tables": 1, "rows": 1, "mismatched": [], "skipped": [],
                        "sequence_checks": {"recorded": 0, "checked": 0, "missing": [], "out_of_range": []}}
            assert results == [expected, expected]
            assert await pool.fetchval("SELECT id FROM restore_drill_tmp.notes") == 91
            assert await pool.fetchval("SELECT id FROM public.notes") == 1
            async with pool.acquire() as first, pool.acquire() as second:
                for conn in (first, second):
                    assert await conn.fetchval("SELECT to_regclass('pg_temp.notes') IS NULL")
        finally:
            await pool.close()
            await _drop("bkp_drill_concurrent")
    _run(go())


@needs_pg
def test_copy_error_has_safe_report_and_rolls_back(monkeypatch, caplog):
    sample = "SYNTHETIC_COPY_ROW_DO_NOT_REPORT"
    sent = []

    async def go():
        pool = await _fresh("bkp_drill_error")
        try:
            await pool.execute("CREATE TABLE notes(body text)")
            await pool.execute("INSERT INTO notes(body) VALUES ($1)", sample)
            archive = await bk.create_archive(pool, exclude=set())
            await pool.execute("TRUNCATE notes")
            await pool.execute("ALTER TABLE notes ALTER COLUMN body TYPE integer USING body::integer")

            async def _arch(_pool):
                return archive

            async def _no_upload(_payload, _name):
                return None

            class _Bot:
                async def send_document(self, chat_id, document, caption=None, **kwargs):
                    sent.append(caption)

            monkeypatch.setattr(bk, "backup_chat_id", lambda: 1)
            monkeypatch.setattr(bk, "create_archive", _arch)
            monkeypatch.setattr(bk, "upload_to_s3", _no_upload)
            report = await bk.run_backup_once(pool, _Bot(), drill=True)
            assert report["ok"] is True and report["verified"] and sent
            assert report["drill"]["ok"] is False and report["drill"]["sqlstate"] == "22P02"
            assert sample not in repr(report) and sample not in caplog.text and sample not in repr(sent)
            assert await pool.fetchval("SELECT count(*) FROM notes") == 0
            assert await pool.fetchval("SELECT to_regclass('pg_temp.notes') IS NULL")
        finally:
            await pool.close()
            await _drop("bkp_drill_error")
    _run(go())


def test_backup_files_have_matching_unique_names_across_sinks(monkeypatch):
    import tarfile
    from datetime import timezone

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 6, 2, 20, 3, tzinfo=timezone.utc)

    def archive(value):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for path, data in (
                ("manifest.json", b'{"version":1,"tables":["notes"]}'),
                ("data/notes.csv", f"id\n{value}\n".encode()),
            ):
                info = tarfile.TarInfo(path)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        return buf.getvalue()

    payloads = iter((archive(1), archive(2)))

    async def create(_pool):
        return next(payloads)

    uploads = []
    sent = []

    async def upload(payload, filename):
        uploads.append((filename, payload))
        return f"backups/{filename}"

    class RecordingBot:
        async def send_document(self, chat_id, document, **kwargs):
            sent.append((document.filename, document.data))

    monkeypatch.setattr(bk, "datetime", FrozenDateTime)
    monkeypatch.setattr(bk, "backup_chat_id", lambda: 1)
    monkeypatch.setattr(bk, "create_archive", create)
    monkeypatch.setattr(bk, "upload_to_s3", upload)
    monkeypatch.setattr(bk, "_encrypt_enabled", lambda: False)
    for _ in range(2):
        assert _run(bk.run_backup_once(object(), RecordingBot()))["ok"]
    assert uploads == sent
    assert uploads[0][0] != uploads[1][0], "S3 PUT would overwrite the preceding archive"


@needs_pg
@pytest.mark.parametrize("name", ["Invoice Sequence", 'Invoice "ID" Sequence'])
def test_restored_sequence_preserves_next_id_with_quoted_name(name):
    async def go():
        pool = await _fresh("bkp_drill_sequence")
        quoted = '"' + name.replace('"', '""') + '"'
        regclass = f"public.{quoted}"
        try:
            await pool.execute(f"""
                CREATE SEQUENCE {regclass};
                CREATE TABLE notes(id bigint PRIMARY KEY DEFAULT nextval('{regclass}'), body text);
                INSERT INTO notes(body) VALUES ('first'), ('second');
            """)
            archive = await bk.create_archive(pool, exclude=set())
            manifest, _ = bk.parse_archive(archive)
            assert manifest["sequences"][name] == 2
            await pool.execute("SELECT setval($1, 1, false)", regclass)
            restored = await bk.restore_archive(pool, archive)
            assert restored == {"restored": ["notes"], "skipped": [], "rows": 2}
            assert await pool.fetchval("INSERT INTO notes(body) VALUES ('third') RETURNING id") == 3
        finally:
            await pool.close()
            await _drop("bkp_drill_sequence")
    _run(go())


@needs_pg
def test_restored_uncalled_sequence_uses_its_first_value():
    async def go():
        pool = await _fresh("bkp_drill_unused_sequence")
        try:
            await pool.execute("""
                CREATE SEQUENCE public.ticket_id MINVALUE 1 MAXVALUE 40 START WITH 40;
                CREATE TABLE tickets(id bigint PRIMARY KEY DEFAULT nextval('public.ticket_id'));
            """)
            archive = await bk.create_archive(pool, exclude=set())
            assert await pool.fetchval("INSERT INTO tickets DEFAULT VALUES RETURNING id") == 40
            await bk.restore_archive(pool, archive)
            assert await pool.fetchval("INSERT INTO tickets DEFAULT VALUES RETURNING id") == 40
        finally:
            await pool.close()
            await _drop("bkp_drill_unused_sequence")
    _run(go())
