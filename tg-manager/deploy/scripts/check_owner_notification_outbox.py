"""Run the owner-notification regressions on a disposable loopback database."""
from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import sys
from pathlib import Path

import asyncpg

from check_crm_read_path import ROOT, postgres


async def create_outbox(dsn: str) -> None:
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute((ROOT / "schema_v377_notification_outbox.sql").read_text())
    finally:
        await conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, required=True)
    args = parser.parse_args()
    with postgres(args.pg_bin) as dsn:
        asyncio.run(create_outbox(dsn))
        env = dict(os.environ, INFRAGRAM_TEST_DSN=dsn, DATABASE_URL=dsn,
                   BOT_TOKEN="1:synthetic", MANAGER_BOT_TOKEN="1:synthetic",
                   TG_API_ID="1", TG_API_HASH="fixture", PYTHON_DOTENV_DISABLED="1")
        return subprocess.run([sys.executable, "-m", "pytest", "-q", "-rA",
                               "tests/test_notify_outbox_postgres.py",
                               "tests/test_notify_outbox_pacing.py"],
                              cwd=ROOT, env=env, check=False, timeout=90).returncode


if __name__ == "__main__":
    raise SystemExit(main())
