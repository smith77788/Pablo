"""Safe, exact-tree gate for fleet changes, using only disposable databases."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SUITES = ("check_bulk_contact_fields.py", "check_bulk_contact_restart.py",
          "check_workspace_remove_race.py", "check_fleet_registry.py",
          "check_saved_views_integrity.py", "check_channel_description_intents.py",
          "check_channel_canary_probe.py")


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def verify(expected_tree: str, pg_bin: Path) -> dict:
    tree = git("rev-parse", "HEAD^{tree}")
    if expected_tree != tree or git("status", "--porcelain", "--untracked-files=normal"):
        raise SystemExit("Expected a clean checkout of the exact release tree")
    ran = []
    for script, extra in (("lock_migrations.py", ["--check"]),
                          *((name, ["--pg-bin", str(pg_bin)]) for name in SUITES)):
        subprocess.run([sys.executable, str(ROOT / "deploy/scripts" / script), *extra],
                       cwd=ROOT, check=True, timeout=120)
        ran.append(script)
    if git("rev-parse", "HEAD^{tree}") != tree or git("status", "--porcelain", "--untracked-files=normal"):
        raise SystemExit("Checkout changed during verification")
    return {"verified_tree": tree, "checkout_commit": git("rev-parse", "HEAD"), "passed": ran,
            "scope": "synthetic PostgreSQL; no Telegram or production traffic"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--expect-tree", required=True)
    parser.add_argument("--pg-bin", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(verify(args.expect_tree, args.pg_bin.resolve())))
