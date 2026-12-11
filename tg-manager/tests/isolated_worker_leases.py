"""Create a fresh in-process lease registry for an isolated test database."""
import asyncio

import pytest


@pytest.fixture
def fresh_worker_leases(monkeypatch):
    from services import op_worker as worker

    # A new DB can reuse IDs while CI still uses the same Python process.
    # Swap the registries, never overwrite another fixture's mutable state.
    # All durable claims, arbitration and release still use real PostgreSQL.
    for name, value in {
        "_accounts_lock": asyncio.Lock(),
        "_daily_lease_snapshot_gate": asyncio.Lock(),
        "_accounts_in_use": set(),
        "_daily_provisional_leases": {},
        "_daily_releases_in_flight": {},
        "_daily_uncertain_releases": set(),
        "_daily_uncertain_release_overflow": False,
        "_operation_account_locks": {},
        "_op_shares": {},
        "_shutting_down": False,
    }.items():
        monkeypatch.setattr(worker, name, value)
    yield worker
