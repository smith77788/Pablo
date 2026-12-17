"""Прод 17.12.2026: база в другом регионе, каждый запрос ~145 мс. Экраны,
которые делали независимые запросы по очереди, складывали задержки (список
аккаунтов — 12 запросов, 1,8 с). Независимые запросы должны идти разом."""
import inspect

from services import mini_app_accounts


def test_accounts_list_runs_independent_queries_together():
    src = inspect.getsource(mini_app_accounts)
    body = src[src.index("    async def accounts(request"):src.index("    async def accounts_tags(")]
    assert "asyncio.gather(\n            rows_coro, count_coro, st_coro, stages_coro)" in body
    assert "await asyncio.gather(_health_and_verdict(), _budget())" in body
    # ни один из независимых запросов не ждётся отдельно
    for name in ("st = await _safe", "stage_rows = await _safe", "filtered_total = await _safe_count"):
        assert name not in body, name
