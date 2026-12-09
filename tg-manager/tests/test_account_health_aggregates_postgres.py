"""Check local health read parity and row fanout on synthetic PostgreSQL only."""
import json
import os
from statistics import median

import pytest

from services import account_health

DSN = os.getenv("INFRAGRAM_TEST_DSN")
LEGACY = """
SELECT a.id, a.trust_score, COALESCE(a.flood_count_7d,0) AS flood_count_7d,
       COALESCE(a.acc_status,'active') AS acc_status,
       EXTRACT(DAY FROM NOW()-a.added_at)::int AS days_active,
       COUNT(DISTINCT fl.id) FILTER (WHERE fl.created_at > NOW()-INTERVAL '7d') AS floods_7d,
       COUNT(DISTINCT oa.id) FILTER (WHERE oa.result='success') AS ops_ok,
       COUNT(DISTINCT oa.id) FILTER (WHERE oa.result!='success' AND oa.result IS NOT NULL) AS ops_fail,
       EXISTS (SELECT 1 FROM account_warmup_plans wp WHERE wp.account_id=a.id AND wp.status='active')
           AS has_active_warmup
FROM tg_accounts a LEFT JOIN account_flood_log fl ON fl.account_id=a.id
LEFT JOIN operation_audit oa ON oa.account_id=a.id
WHERE a.owner_id=$1 AND a.is_active IS TRUE
GROUP BY a.id,a.trust_score,a.flood_count_7d,a.acc_status,a.added_at
"""
DDL = """
CREATE TEMP TABLE tg_accounts(id bigint PRIMARY KEY, owner_id bigint, trust_score numeric,
                              flood_count_7d integer, acc_status text, added_at timestamptz, is_active boolean);
CREATE TEMP TABLE account_flood_log(id bigint PRIMARY KEY, account_id bigint, created_at timestamptz);
CREATE INDEX ON account_flood_log(account_id, created_at DESC);
CREATE TEMP TABLE operation_audit(id bigint PRIMARY KEY, account_id bigint, owner_id bigint,
                                  action text, occurred_at timestamptz, result text);
CREATE INDEX ON operation_audit(account_id, action, occurred_at DESC);
CREATE TEMP TABLE account_warmup_plans(id bigint PRIMARY KEY, account_id bigint, status text);
CREATE INDEX ON account_warmup_plans(account_id);
"""
DATA = """
INSERT INTO tg_accounts
SELECT i, CASE WHEN i=14 THEN 2 ELSE 1 END, trunc(i/10.0,2), NULL,
       CASE WHEN i=2 THEN 'spamblock' WHEN i=3 THEN 'cooldown' ELSE NULL END,
       NOW()-i*INTERVAL '1 day', i<>15
FROM generate_series(1,15) AS s(i);
-- Ten current accounts have skewed independent histories; 11/12 have only
-- one flavor, 13 none, 14 belongs to another owner and 15 is inactive.
INSERT INTO account_flood_log
SELECT a*1000+f,a,NOW()-(f%15)*INTERVAL '1 day'
FROM unnest(ARRAY[1,2,3,4,5,6,7,8,9,10,11,14,15]) q(a), generate_series(1,160) x(f);
INSERT INTO operation_audit
SELECT a*1000+o,a,CASE WHEN a=14 THEN 2 ELSE 1 END,'fixture',NOW(),
       CASE o%3 WHEN 0 THEN 'success' WHEN 1 THEN 'error' ELSE NULL END
FROM unnest(ARRAY[1,2,3,4,5,6,7,8,9,10,12,14,15]) q(a), generate_series(1,800) x(o);
INSERT INTO account_warmup_plans VALUES(1,1,'active'), (2,1,'active'), (3,2,'paused'), (4,11,'active');
ANALYZE tg_accounts;
ANALYZE account_flood_log;
ANALYZE operation_audit;
ANALYZE account_warmup_plans;
"""


async def current_query():
    class QueryCapture:
        async def fetch(self, query, owner):
            self.query = query
            return []

    fixture = QueryCapture()
    await account_health.load_from_db(fixture, 1)
    return fixture.query


def largest_plan_rows(node):
    return max(node["Actual Rows"] * node["Actual Loops"],
               *(largest_plan_rows(child) for child in node.get("Plans", [])), 0)


@pytest.mark.asyncio
@pytest.mark.skipif(not DSN, reason="isolated synthetic PostgreSQL required")
async def test_health_aggregation_has_exact_parity_without_multiplicative_plan():
    import asyncpg

    db = await asyncpg.connect(DSN, command_timeout=20)
    try:
        async with db.transaction():
            await db.execute(DDL)
            await db.execute(DATA)
            query = await current_query()
            legacy = {r["id"]: dict(r) for r in await db.fetch(LEGACY, 1)}
            current = {r["id"]: dict(r) for r in await db.fetch(query, 1)}
            assert current == legacy and set(current) == set(range(1, 14))
            assert current[1]["has_active_warmup"] is True and not current[2]["has_active_warmup"]
            assert current[11]["floods_7d"] > 0 and current[11]["ops_ok"] == 0
            assert current[12]["floods_7d"] == 0 and current[12]["ops_ok"] > 0
            assert current[13]["floods_7d"] == current[13]["ops_ok"] == current[13]["ops_fail"] == 0

            async def plan(sql):
                return json.loads(await db.fetchval("EXPLAIN (ANALYZE, FORMAT JSON, TIMING OFF) " + sql, 1))[0]

            baseline, candidate = await plan(LEGACY), await plan(query)
            baseline_rows = largest_plan_rows(baseline["Plan"])
            candidate_rows = largest_plan_rows(candidate["Plan"])
            print(f"fixture max actual node rows: legacy={baseline_rows}, current={candidate_rows}")
            if os.getenv("INFRAGRAM_HEALTH_QUERY_BENCH") == "1":
                samples = [(await plan(LEGACY), await plan(query)) for _ in range(3)]
                print(f"fixture median server ms: legacy={median(x[0]['Execution Time'] for x in samples):.2f}, "
                      f"current={median(x[1]['Execution Time'] for x in samples):.2f}")
            assert baseline_rows >= 1_280_000
            assert candidate_rows <= 30_000
    finally:
        await db.close()
