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


def test_onboarding_does_not_rewrite_the_same_steps(monkeypatch):
    import asyncio

    from services import onboarding as ob

    calls = []

    async def _state(pool, uid):
        return {"accounts": 1, "first_result": None, "activated_at": object(), "goal": None}

    async def _record(pool, uid, checklist):
        calls.append(uid)

    monkeypatch.setattr(ob, "load_state", _state)
    monkeypatch.setattr(ob, "record_steps", _record)
    monkeypatch.setattr(ob, "build_checklist", lambda **kw: {"steps": [], "activated": True})
    pool = object()

    async def _go():
        for _ in range(3):
            await ob.load_checklist(pool, 31337)

    asyncio.run(_go())
    assert calls == [31337]


def test_channels_list_runs_independent_queries_together():
    from services import mini_app_channels

    src = inspect.getsource(mini_app_channels)
    body = src[src.index("    async def channels(request"):src.index("    async def post_to_channel(")]
    assert "await asyncio.gather(\n            rows_coro, total_coro, counts_coro," in body
    assert "await tg_block_watch.block_summary" not in body
