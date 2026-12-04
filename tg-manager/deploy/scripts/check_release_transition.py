"""Local release rehearsal. Starts a disposable Postgres and synthetic app copies."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", required=True, type=Path)
    parser.add_argument("--previous", required=True, type=Path, help="prior checkout's tg-manager directory")
    parser.add_argument("--delay", type=float, default=8.0, help="simulated command registration wait (seconds)")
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
            print(json.dumps(baseline), flush=True)
            asyncio.run(marker(dsn, seed=True))
            fresh_dsn = asyncio.run(isolated_candidate_db(dsn))
            fresh = run_phase(candidate, tmp, "candidate-fresh-db", fresh_dsn, opts.delay)
            print(json.dumps(fresh), flush=True)
            upgrade = run_phase(candidate, tmp, "candidate", dsn, opts.delay)
            print(json.dumps(upgrade), flush=True)
            asyncio.run(marker(dsn))
            rollback = run_phase(previous, tmp, "rollback", dsn, opts.delay)
            print(json.dumps(rollback), flush=True)
            asyncio.run(marker(dsn))
            assert not fresh["menu_finished_at_readiness_check"], "cold candidate waits for Telegram menu"
            assert not upgrade["menu_finished_at_readiness_check"], "candidate waits for Telegram menu"
            print("OK: release and rollback are ready; database marker survived.")
        finally:
            pg("pg_ctl", "-D", str(db), "-m", "fast", "-w", "-t", "10", "stop", check=False)


if __name__ == "__main__":
    main()
