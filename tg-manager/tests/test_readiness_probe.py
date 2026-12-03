"""Синтетическая нагрузка только на локальный HTTP; без Telegram и боевой БД."""
from __future__ import annotations

import asyncio

import pytest
from aiohttp import TCPConnector
from aiohttp.test_utils import TestClient, TestServer

from services import payment_webhook


class FakePool:
    def __init__(self):
        self.calls = self.active = self.peak = 0
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.fails = False

    async def fetchval(self, sql):
        assert sql == "SELECT 1"
        self.calls += 1
        self.active += 1
        self.peak = max(self.peak, self.active)
        self.entered.set()
        try:
            await self.release.wait()
            if self.fails:
                raise ConnectionRefusedError("private-db")
            return 1
        finally:
            self.active -= 1


def make_test_app(pool):
    # Ставим production-регистрацию health routes без подключения Telegram и
    # тяжелых API-модулей. Остальные маршруты не нужны этой проверке.
    from types import ModuleType
    import sys
    import services

    with pytest.MonkeyPatch.context() as patch:
        for name, function in (
            ("email_oauth", "add_routes"), ("rest_api", "add_routes"),
            ("mini_app_api", "setup_routes"), ("managed_bot_webhooks", "add_routes"),
        ):
            stub = ModuleType(f"services.{name}")
            setattr(stub, function, lambda *a, **kw: None)
            patch.setitem(sys.modules, stub.__name__, stub)
            patch.setattr(services, name, stub, raising=False)
        return payment_webhook.make_app(pool, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["ok", "refused", "timeout"])
async def test_http_concurrent_probes_do_not_multiply_db_queries(mode, monkeypatch):
    pool = FakePool()
    pool.fails = mode == "refused"
    if mode == "timeout":
        monkeypatch.setattr(payment_webhook, "READY_DB_TIMEOUT_SEC", 0.2)
    app = make_test_app(pool)
    async with TestClient(TestServer(app), connector=TCPConnector(limit=0)) as client:
        calls = [asyncio.create_task(client.get("/health/ready")) for _ in range(100)]
        await asyncio.wait_for(pool.entered.wait(), 2)
        alive = await client.get("/health")
        assert alive.status == 200
        assert await alive.text() == "OK"
        # Give the outstanding requests a chance to reach the handler.
        await asyncio.sleep(0.05)
        if mode != "timeout":
            pool.release.set()
        responses = await asyncio.wait_for(asyncio.gather(*calls), 5)
        assert {r.status for r in responses} == {200 if mode == "ok" else 503}
        for response in responses:
            assert response.headers["Cache-Control"] == "no-store"
            assert (await response.json())["db"]["ok"] is (mode == "ok")
            assert "private-db" not in await response.text()
        assert (pool.calls, pool.peak) == (1, 1)


@pytest.mark.asyncio
async def test_reset_after_window_reports_outage_then_recovery(monkeypatch):
    monkeypatch.setattr(payment_webhook, "READY_HTTP_REUSE_SEC", 0.05)
    pool = FakePool()
    pool.release.set()
    async with TestClient(TestServer(make_test_app(pool))) as client:
        assert (await client.get("/health/ready")).status == 200
        pool.fails = True
        await asyncio.sleep(0.08)
        assert (await client.get("/health/ready")).status == 503
        pool.fails = False
        await asyncio.sleep(0.08)
        assert (await client.get("/health/ready")).status == 200
    assert pool.calls == 3


@pytest.mark.asyncio
async def test_cancelling_one_waiter_does_not_cancel_the_shared_query():
    pool = FakePool()
    probe = payment_webhook.ReadinessProbe(pool)
    try:
        disconnected = asyncio.create_task(probe.get())
        waiting = asyncio.create_task(probe.get())
        await asyncio.wait_for(pool.entered.wait(), 2)
        disconnected.cancel()
        with pytest.raises(asyncio.CancelledError):
            await disconnected
        pool.release.set()
        assert (await waiting)["ok"]
        assert pool.calls == 1
    finally:
        await probe.close(None)


@pytest.mark.asyncio
async def test_pool_isolation_and_shutdown_cancel_pending_measurement():
    stuck, healthy = FakePool(), FakePool()
    healthy.release.set()
    first = payment_webhook.ReadinessProbe(stuck)
    second = payment_webhook.ReadinessProbe(healthy)
    waiting = asyncio.create_task(first.get())
    try:
        await asyncio.wait_for(stuck.entered.wait(), 2)
        assert (await asyncio.wait_for(second.get(), 2))["ok"]
        await first.close(None)
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert stuck.active == 0
    finally:
        await first.close(None)
        await second.close(None)


def register_test_workspace_routes(app, pool, monkeypatch):
    """Подставляем только границу авторизации; маршруты и SQL настоящие."""
    import sys
    from types import ModuleType
    from aiohttp import web
    import services
    from services import mini_app_workspace

    helpers = ModuleType("services.mini_app_api")
    helpers._get_uid = lambda req: {"Bearer owner": 101, "Bearer outsider": 102}.get(
        req.headers.get("Authorization"))
    helpers._err = lambda message, status: web.json_response({"error": message}, status=status)
    helpers._json_resp = web.json_response
    helpers._INTERNAL_ERROR = "Внутренняя ошибка"
    helpers._list_limit = helpers._list_offset = helpers._safe_count = helpers._safe_fetch = None
    helpers.log = payment_webhook.log
    with monkeypatch.context() as patch:
        patch.setitem(sys.modules, helpers.__name__, helpers)
        patch.setattr(services, "mini_app_api", helpers, raising=False)
        mini_app_workspace.setup_routes(app, pool)


@pytest.mark.asyncio
async def test_http_readiness_recovers_after_real_postgres_restart(monkeypatch):
    """Opt-in: creates and stops only its own disposable, loopback-only cluster."""
    import os
    import secrets
    import socket
    import tempfile
    from pathlib import Path

    import asyncpg

    bin_env = os.getenv("INFRAGRAM_READINESS_PG_BIN")
    if not bin_env:
        pytest.skip("set INFRAGRAM_READINESS_PG_BIN to the directory containing initdb/pg_ctl")
    bin_dir = Path(bin_env).resolve(strict=True)

    with tempfile.TemporaryDirectory(prefix="infra-ready-pg-", dir="/tmp") as tmp:
        root = Path(tmp)
        cluster = root / "data"
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        password = secrets.token_urlsafe(24)
        pwfile = root / "password"
        pwfile.touch(mode=0o600)
        pwfile.write_text(password + "\n")

        async def run(program, *args, check=True):
            proc = await asyncio.create_subprocess_exec(
                str(bin_dir / program), *args,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            )
            out, _ = await proc.communicate()
            if check and proc.returncode:
                log = (root / "pg.log").read_text(errors="replace") if (root / "pg.log").exists() else ""
                pytest.fail(f"{program} exited {proc.returncode}: {out.decode(errors="replace")}\n{log}")

        async def start():
            await run(
                "pg_ctl", "-D", str(cluster), "-l", str(root / "pg.log"),
                "-o", f"-h 127.0.0.1 -p {port} -c unix_socket_directories=''",
                "-w", "-t", "10", "start",
            )

        async def stop(*, check=True):
            await run("pg_ctl", "-D", str(cluster), "-m", "fast", "-w", "-t", "10",
                      "stop", check=check)

        await run("initdb", "-D", str(cluster), "-U", "readiness",
                  "-A", "scram-sha-256", f"--pwfile={pwfile}", "--no-locale", "--no-sync")
        pwfile.unlink()
        try:
            await start()
            pool = await asyncpg.create_pool(
                host="127.0.0.1", port=port, user="readiness", password=password,
                database="postgres",
                min_size=1, max_size=2, timeout=2,
            )
            try:
                monkeypatch.setenv("MANAGER_BOT_TOKEN", "1:test")
                monkeypatch.setenv("DATABASE_URL", "postgres://test")

                await pool.execute(
                    "CREATE TABLE platform_users (user_id bigint PRIMARY KEY, "
                    "username text, first_name text);"
                    "INSERT INTO platform_users(user_id) VALUES (101), (102);")
                await pool.execute((Path(__file__).resolve().parents[1] / "schema_v52.sql").read_text())
                app = make_test_app(pool)
                register_test_workspace_routes(app, pool, monkeypatch)
                owner = {"Authorization": "Bearer owner"}
                outsider = {"Authorization": "Bearer outsider"}
                async with TestClient(TestServer(app)) as client:
                    async def wait_for_status(expected):
                        loop = asyncio.get_running_loop()
                        started = loop.time()
                        async with asyncio.timeout(6):
                            while True:
                                async with client.get("/health/ready") as response:
                                    assert response.headers["Cache-Control"] == "no-store"
                                    state = await response.json()
                                    if response.status == expected:
                                        assert state["db"]["ok"] is (expected == 200)
                                        return loop.time() - started
                                await asyncio.sleep(0.05)

                    await wait_for_status(200)
                    # Заставляем вторую запись упасть, не модифицируя код базы.
                    await pool.execute(
                        "ALTER TABLE workspace_members ADD CONSTRAINT test_member_failure "
                        "CHECK (user_id <> 101)")
                    async with client.post("/api/miniapp/workspace", headers=owner,
                                           json={"name": "Не должно остаться"}) as reply:
                        assert reply.status == 500
                    assert await pool.fetchval("SELECT count(*) FROM workspaces") == 0
                    await pool.execute(
                        "ALTER TABLE workspace_members DROP CONSTRAINT test_member_failure")
                    name, description = "А" * 100, "Б" * 500
                    async with client.post(
                        "/api/miniapp/workspace", headers=owner,
                        json={"name": name, "description": description},
                    ) as reply:
                        assert reply.status == 200
                        ws_id = (await reply.json())["ws_id"]
                    detail_path = f"/api/miniapp/workspace/{ws_id}"
                    async with client.get(detail_path, headers=outsider) as reply:
                        assert reply.status == 404
                    async with pool.acquire() as con:
                        await con.execute("CREATE TABLE restart_marker (id integer PRIMARY KEY)")
                        await con.execute("INSERT INTO restart_marker VALUES (1)")
                    await stop()
                    down = await wait_for_status(503)
                    async with client.get("/health") as alive:
                        assert alive.status == 200
                    for path in ("/api/miniapp/workspaces", detail_path):
                        async with client.get(path, headers=owner) as reply:
                            assert reply.status == 503
                            assert reply.headers["Retry-After"] == "2"
                            assert reply.headers["Cache-Control"] == "no-store"
                            assert "временно недоступны" in (await reply.json())["error"]
                    await start()
                    recovered = await wait_for_status(200)
                    assert await pool.fetchval("SELECT count(*) FROM restart_marker") == 1
                    async with client.get("/api/miniapp/workspaces", headers=owner) as reply:
                        assert reply.status == 200
                        ws, = (await reply.json())["workspaces"]
                        assert (ws["id"], ws["role"], ws["member_count"]) == (ws_id, "owner", 1)
                        assert (ws["name"], ws["description"]) == (name, description)
                    async with client.get(detail_path, headers=owner) as reply:
                        assert reply.status == 200
                        assert (await reply.json())["my_role"] == "owner"
                    async with client.get(detail_path, headers=outsider) as reply:
                        assert reply.status == 404
                    print(f"readiness: stopped→503={down:.3f}s restarted→200={recovered:.3f}s")
            finally:
                await pool.close()
        finally:
            await stop(check=False)
