"""Trust score read consistency. Not an operation-admission predicate."""
from services import account_status

RESTRICTED_MAX = 0.30
COOLDOWN_MAX = 0.20


def trust_score_state_sql(alias: str) -> str:
    if alias not in {"", "a", "ta"}:
        raise ValueError("unexpected account alias for trust score")
    prefix = f"{alias}." if alias else ""
    return f"LOWER(BTRIM(COALESCE({prefix}acc_status, 'active')))"


def trust_score_valid_sql(alias: str = "") -> str:
    status = trust_score_state_sql(alias)
    prefix = f"{alias}." if alias else ""
    score = prefix + "trust_score"
    lost = account_status.sql_status_list(account_status.LOST_STATUSES)
    restricted = account_status.sql_status_list(
        account_status.RESTRICTED_STATUSES | account_status.SESSION_STATUSES
    )
    # Match the existing cap precedence. This never grants action eligibility.
    return f"""({score} BETWEEN 0.0 AND 1.0 AND CASE
        WHEN {status} IN ({lost}) THEN {score} = 0.0
        WHEN {status} IN ({restricted}) THEN {score} <= {RESTRICTED_MAX}
        WHEN {prefix}cooldown_until IS NOT NULL THEN {score} <= {COOLDOWN_MAX}
        ELSE TRUE
    END)"""
