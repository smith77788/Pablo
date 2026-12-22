"""Check destination parsing without opening any database connection."""
import pytest

from tests.isolated_migrated_pg import _loopback_uri


@pytest.mark.parametrize("dsn", [
    "postgresql://test:fake@127.0.0.1:5432/work",
    "postgres://test:fake@[::1]:5643/work",
    "postgresql://localhost/work",
    "postgresql://user:p%40ss@localhost:5432/work",
])
def test_single_loopback_dsn_allowed(dsn):
    assert _loopback_uri(dsn).geturl() == dsn


@pytest.mark.parametrize("dsn", [
    "postgresql://test:fake@127.0.0.1:5432,localhost:5433/work",
    "postgresql://test:fake@[::1]:5432,localhost:5433/work",
    "postgresql://localhost,localhost/work",
    "postgresql://localhost:not_a_port/work",
    "postgresql://localhost:70000/work",
    "postgresql://localhost/work?host=localhost",
    "postgresql://127.0.0.1/work#partial",
    "postgresql:///work",
    "postgresql://db.invalid/work",
    "http://127.0.0.1/work",
])
def test_noncanonical_or_multiple_destinations_refused(dsn):
    with pytest.raises(ValueError):
        _loopback_uri(dsn)
