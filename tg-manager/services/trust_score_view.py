"""Trust score read consistency. Not an operation-admission predicate."""
from services import account_status

RESTRICTED_MAX = 0.30
COOLDOWN_MAX = 0.20


def trust_score_state_sql(alias: str) -> str:
    if alias not in {"", "a", "ta"}:
        raise ValueError("unexpected account alias for trust score")
    prefix = f"{alias}." if alias else ""
    return f"LOWER(BTRIM(COALESCE({prefix}acc_status, 'active')))"


# Explicit marker from trusted local pause writers. A later durable Telegram
# signal invalidates it even when that writer did not change the deadline.
def trust_neutral_pause_sql(alias: str) -> str:
    trust_score_state_sql(alias)  # validate the internal SQL alias
    p = f"{alias}." if alias else ""
    return f"""(
        {p}trust_neutral_pause_at IS NOT NULL
        AND EXISTS (
            SELECT 1 FROM public.trust_protective_pause_gate gate
            WHERE gate.id=1 AND gate.enabled_since IS NOT NULL
              AND {p}trust_neutral_pause_at >= gate.enabled_since
        )
        AND ({p}last_flood_at IS NULL OR {p}last_flood_at < {p}trust_neutral_pause_at)
        AND {p}cooldown_until IS NOT NULL
    )"""


def mark_trust_neutral_pause_sql() -> str:
    # Called inside the same account UPDATE that writes cooldown_until;
    # no ability to shorten a deadline or reclassify an unknown prior wait.
    return """CASE
        WHEN cooldown_until IS NULL OR cooldown_until <= NOW()
             OR """ + trust_neutral_pause_sql("") + """
        THEN GREATEST(clock_timestamp(), trust_neutral_pause_at + INTERVAL '1 microsecond')
        ELSE NULL END"""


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
        WHEN {prefix}cooldown_until IS NOT NULL AND NOT {trust_neutral_pause_sql(alias)}
            THEN {score} <= {COOLDOWN_MAX}
        ELSE TRUE
    END)"""
