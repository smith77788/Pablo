"""Collect local synthetic release evidence for a pinned, pristine Git snapshot."""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
GATE = "deploy/scripts/check_bulk_contact_fields.py"
REVISION = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
COUNTS = ("batch", "changed", "no_rewrite", "concurrent_retries")


class EvidenceError(Exception):
    pass


def git(*args):
    # Do not let a caller's Git overrides select a different checkout or index.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    try:
        return subprocess.check_output(
            ["git", "--no-optional-locks", *args], cwd=ROOT, env=env, text=True,
            timeout=30,
        ).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise EvidenceError(f"Git preflight failed: {exc}") from exc


def verify_snapshot(commit, tree):
    actual_commit, actual_tree = git("rev-parse", "HEAD", "HEAD^{tree}").splitlines()
    if actual_commit != commit or actual_tree != tree:
        raise EvidenceError(f"snapshot mismatch: HEAD={actual_commit} tree={actual_tree}")
    if git("status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none"):
        raise EvidenceError("working tree is dirty (staged, unstaged, or untracked paths)")


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def parse_gate(stdout):
    try:
        result = json.loads(stdout, object_pairs_hook=unique_keys)
    except ValueError as exc:
        raise EvidenceError("synthetic gate emitted invalid JSON") from exc
    if not isinstance(result, dict):
        raise EvidenceError("synthetic gate did not emit a JSON object")
    counts = tuple(result.get(key) for key in COUNTS)
    if (
        any(type(value) is not int for value in counts)
        or counts != (2000, 400, 1600, 12)
        or result.get("rollback_verified") is not True
    ):
        raise EvidenceError("synthetic gate emitted unexpected fixture counts or rollback result")
    metrics = result.get("median_ms")
    if (
        not isinstance(metrics, dict)
        or set(metrics) != {"previous", "current"}
        or any(type(value) not in (int, float) or not 0 <= value <= sys.float_info.max
               or not math.isfinite(value) for value in metrics.values())
    ):
        raise EvidenceError("synthetic gate emitted malformed timing metrics")
    return {key: result[key] for key in (*COUNTS, "rollback_verified", "median_ms")}


def revision(value):
    if not REVISION.fullmatch(value):
        raise argparse.ArgumentTypeError("expected a full lowercase Git object ID")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", required=True, type=revision)
    parser.add_argument("--tree", required=True, type=revision)
    parser.add_argument("--pg-bin", required=True, type=Path)
    args = parser.parse_args()
    evidence = {
        "schema_version": 1,
        "snapshot": {"commit": args.commit, "tree": args.tree, "verified_clean": False},
        "synthetic": {"status": "not_run", "gate": GATE},
        "railway": {"status": "not_checked"},
    }
    try:
        verify_snapshot(args.commit, args.tree)
        evidence["synthetic"]["status"] = "failed"
        # -E ignores inherited Python overrides (including PYTHONOPTIMIZE);
        # assertions in the existing gate must remain enabled.
        child = subprocess.run(
            [sys.executable, "-E", "-B", GATE, "--pg-bin", str(args.pg_bin.resolve())],
            cwd=ROOT, stdout=subprocess.PIPE, text=True, timeout=300,
        )
        verify_snapshot(args.commit, args.tree)
        evidence["snapshot"]["verified_clean"] = True
        if child.returncode:
            raise EvidenceError(f"synthetic gate exited {child.returncode}")
        evidence["synthetic"].update(status="passed", result=parse_gate(child.stdout))
    except (EvidenceError, OSError, subprocess.SubprocessError) as exc:
        evidence["error"] = str(exc)
    print(json.dumps(evidence, sort_keys=True, allow_nan=False))
    return int("error" in evidence)


if __name__ == "__main__":
    raise SystemExit(main())
