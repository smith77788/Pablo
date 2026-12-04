"""Local release rehearsal. Starts a disposable Postgres and synthetic app copies."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

import asyncpg


# Run real startup and migrations, but deny outbound connections in the child.
# Override the Telegram client only: a slow cosmetic RPC and failed other RPCs.
_CHILD = r"""
import asyncio, ipaddress, os, runpy, socket
from pathlib import Path

def loopback(address):
    if isinstance(address, tuple):
        host = address[0]
        if host == 'localhost':
            return
        try:
            allowed = ipaddress.ip_address(host).is_loopback
        except ValueError:
            allowed = False
        if not allowed:
            raise OSError('External network disabled in release rehearsal')

def guarded(method):
    def connect(sock, address):
        loopback(address)
        return method(sock, address)
    return connect

socket.socket.connect = guarded(socket.socket.connect)
socket.socket.connect_ex = guarded(socket.socket.connect_ex)
bind = socket.socket.bind
def local_bind(sock, address):
    if isinstance(address, tuple):
        if address[0] in ("", "0.0.0.0", "::"):
            address = (("::1" if sock.family == socket.AF_INET6 else "127.0.0.1"), *address[1:])
        loopback(address)
    return bind(sock, address)
socket.socket.bind = local_bind
resolve = socket.getaddrinfo
def local_resolve(host, port, *args, **kwargs):
    if host is not None:
        loopback((host, port))
    return resolve(host, port, *args, **kwargs)
socket.getaddrinfo = local_resolve

from aiogram.client.session.aiohttp import AiohttpSession

async def offline(self, bot, method, timeout=None):
    if type(method).__name__ == 'SetMyCommands':
        Path(os.environ['REHEARSAL_COMMAND_STARTED']).touch()
        await asyncio.sleep(float(os.environ['REHEARSAL_COMMAND_DELAY']))
        Path(os.environ['REHEARSAL_COMMAND_FINISHED']).touch()
    raise ConnectionError('Synthetic Telegram outage')

AiohttpSession.make_request = offline
runpy.run_path('main.py', run_name='__main__')
"""
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def get(port: int, path: str) -> tuple[int, bytes]:
    try:
        with _OPENER.open(f"http://127.0.0.1:{port}{path}", timeout=0.75) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as err:
        with err:
            return err.code, err.read()
    except (OSError, urllib.error.URLError):
        return 0, b""


def run_phase(root: Path, tmp: Path, name: str, dsn: str, delay: float) -> dict:
    port = free_port()
    menu_start = tmp / f"{name}-menu-start"
    menu_end = tmp / f"{name}-menu-end"
    log = tmp / f"{name}.log"
    env = {
        "PATH": os.defpath, "HOME": str(tmp), "TMPDIR": str(tmp),
        "PYTHON_DOTENV_DISABLED": "1", "PYTHONUNBUFFERED": "1",
        "MANAGER_BOT_TOKEN": "1:synthetic-release-rehearsal", "TG_API_ID": "1",
        "TG_API_HASH": "synthetic", "TOKEN_ENCRYPTION_KEY": "synthetic-release-key",
        "DATABASE_URL": dsn, "PORT": str(port), "INFRAGRAM_ROLE": "web",
        "REHEARSAL_COMMAND_STARTED": str(menu_start),
        "REHEARSAL_COMMAND_FINISHED": str(menu_end),
        "REHEARSAL_COMMAND_DELAY": str(delay),
    }
    with log.open("wb") as out:
        started = time.monotonic()
        child = subprocess.Popen([sys.executable, "-c", _CHILD], cwd=root,
                                 env=env, stdout=out, stderr=subprocess.STDOUT)
        try:
            first_live = None
            saw_starting = False
            while time.monotonic() - started < 90 and child.poll() is None:
                status, payload = get(port, "/health/ready")
                elapsed = time.monotonic() - started
                if status:
                    first_live = elapsed if first_live is None else first_live
                if status == 503:
                    saw_starting |= bool(json.loads(payload).get("starting"))
                if status == 200:
                    assert json.loads(payload)["db"]["ok"] is True
                    assert get(port, "/health")[0] == 200
                    # A body-size floor rules out the startup placeholder.
                    shell_status, shell = get(port, "/miniapp/")
                    assert shell_status == 200 and len(shell) > 100_000
                    assert get(port, "/api/miniapp/workspaces")[0] in (401, 403)
                    # The background RPC may be scheduled just before the next
                    # probe. Wait briefly for its start without extending ready time.
                    until = time.monotonic() + 1
                    while not menu_start.exists() and time.monotonic() < until:
                        time.sleep(0.025)
                    assert menu_start.exists(), "cosmetic RPC was never attempted"
                    return {"phase": name, "first_http_s": round(first_live, 3),
                            "ready_s": round(elapsed, 3), "saw_bootstrap_503": saw_starting,
                            "menu_finished_at_readiness_check": menu_end.exists()}
                time.sleep(0.1)
            raise RuntimeError(f"{name} did not become ready (exit={child.poll()})")
        except Exception as exc:
            raise RuntimeError(f"{name}: {exc}\n{log.read_text(errors='replace')[-6000:]}") from exc
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)


async def isolated_candidate_db(dsn: str) -> str:
    conn = await asyncpg.connect(dsn, timeout=4)
    try:
        await conn.execute("CREATE DATABASE candidate_fresh")
    finally:
        await conn.close()
    return dsn.rsplit("/", 1)[0] + "/candidate_fresh"


async def marker(dsn: str, *, seed: bool = False) -> None:
    conn = await asyncpg.connect(dsn, timeout=4)
    try:
        if seed:
            await conn.execute("CREATE TABLE rehearsal_marker (id bigint PRIMARY KEY)")
            await conn.execute("INSERT INTO rehearsal_marker VALUES (2026)")
        assert await conn.fetchval("SELECT id FROM rehearsal_marker") == 2026
    finally:
        await conn.close()


_TABLE_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}(?:\.[a-z_][a-z0-9_]{0,62})?")


def added_table_arg(value: str) -> tuple[str, str]:
    """Accept ordinary PostgreSQL identifiers, defaulting to public."""
    if not _TABLE_NAME.fullmatch(value):
        raise argparse.ArgumentTypeError("expected table or schema.table (lowercase identifiers)")
    return tuple(value.split(".", 1)) if "." in value else ("public", value)


async def check_added_tables(
    dsn: str, phase: str, tables: list[tuple[str, str]], *, present: bool,
) -> dict[str, bool]:
    """Check the real catalogs of the disposable DB without changing schema."""
    if not tables:
        return {}
    conn = await asyncpg.connect(dsn, timeout=4)
    try:
        states = {}
        for schema, table in tables:
            kind = await conn.fetchval(
                """SELECT c.relkind::text
                   FROM pg_catalog.pg_class c
                   JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                   WHERE n.nspname=$1 AND c.relname=$2""",
                schema, table,
            )
            name = f"{schema}.{table}"
            valid = kind in {"r", "p"} if present else kind is None
            if not valid:
                expected = "a table" if present else "no existing relation"
                found = f"relation of kind {kind!r}" if kind is not None else "nothing"
                raise RuntimeError(f"{phase}: expected {expected} at {name}; found {found}")
            states[name] = present
        return states
    finally:
        await conn.close()


def report_phase(result: dict, dsn: str, tables: list[tuple[str, str]], *, present: bool) -> None:
    checked = asyncio.run(check_added_tables(dsn, result["phase"], tables, present=present))
    if checked:
        result["added_table_present"] = checked
    print(json.dumps(result), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", required=True, type=Path)
    parser.add_argument("--previous", required=True, type=Path, help="prior checkout's tg-manager directory")
    parser.add_argument("--delay", type=float, default=8.0, help="simulated command registration wait (seconds)")
    parser.add_argument("--expect-added-table", action="append", type=added_table_arg, default=[],
                        metavar="SCHEMA.TABLE", help="additive table absent before upgrade and present "
                        "after clean startup, upgrade, and rollback; repeat as needed")
    opts = parser.parse_args()
    if not 1 <= opts.delay < 15:
        parser.error("--delay must be >= 1 and < 15 seconds")
    previous = opts.previous.resolve(strict=True)
    candidate = Path(__file__).resolve().parents[2]
    if previous == candidate or not (previous / "main.py").is_file():
        parser.error("--previous must be a separate tg-manager checkout")
    pg_bin = opts.pg_bin.resolve(strict=True)

    with tempfile.TemporaryDirectory(prefix="infra-release-") as folder:
        tmp = Path(folder)
        db = tmp / "pg"
        password = secrets.token_urlsafe(24)
        pwfile = tmp / "pw"
        pwfile.touch(mode=0o600)
        pwfile.write_text(password + "\n")
        port = free_port()
        dsn = f"postgresql://rehearsal:{password}@127.0.0.1:{port}/postgres"

        def pg(cmd: str, *args: str, check: bool = True) -> None:
            subprocess.run([str(pg_bin / cmd), *args], check=check, timeout=25,
                           stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)

        pg("initdb", "-D", str(db), "-U", "rehearsal", "-A", "scram-sha-256",
           f"--pwfile={pwfile}", "--no-locale", "--no-sync")
        pwfile.unlink()
        try:
            pg("pg_ctl", "-D", str(db), "-l", str(tmp / "postgres.log"),
               "-o", f"-h 127.0.0.1 -p {port} -c unix_socket_directories=''",
               "-w", "-t", "15", "start")
            baseline = run_phase(previous, tmp, "previous-fresh-db", dsn, opts.delay)
            report_phase(baseline, dsn, opts.expect_added_table, present=False)
            asyncio.run(marker(dsn, seed=True))
            fresh_dsn = asyncio.run(isolated_candidate_db(dsn))
            fresh = run_phase(candidate, tmp, "candidate-fresh-db", fresh_dsn, opts.delay)
            report_phase(fresh, fresh_dsn, opts.expect_added_table, present=True)
            upgrade = run_phase(candidate, tmp, "candidate", dsn, opts.delay)
            report_phase(upgrade, dsn, opts.expect_added_table, present=True)
            asyncio.run(marker(dsn))
            rollback = run_phase(previous, tmp, "rollback", dsn, opts.delay)
            report_phase(rollback, dsn, opts.expect_added_table, present=True)
            asyncio.run(marker(dsn))
            assert not fresh["menu_finished_at_readiness_check"], "cold candidate waits for Telegram menu"
            assert not upgrade["menu_finished_at_readiness_check"], "candidate waits for Telegram menu"
            if opts.expect_added_table:
                print("OK: release and rollback are ready; database marker and added tables survived.")
            else:
                print("OK: release and rollback are ready; database marker survived.")
        finally:
            pg("pg_ctl", "-D", str(db), "-m", "fast", "-w", "-t", "10", "stop", check=False)


if __name__ == "__main__":
    main()
