"""Размер батча, заданный владельцем, не превращается в «по одному».

ЖАЛОБА. «В настройках инвайтинга указываю размер батча и лимит на аккаунт, а
аккаунт приглашает по одному пользователю».

ПРИЧИНА. Экран инвайта по умолчанию стоит в темпе «Авто». Исполнитель в этом
режиме брал `min(batch_size, auto_strategy()["batch_size"])`, а
`flood_engine.auto_strategy` при трёх и более флудах по ВСЕМУ флоту за день
отдаёт батч 1 (при одном-двух — 3). У большого флота три флуда за день — почти
каждый день, и заданный на экране батч молча становился 1: каждый аккаунт
брал из очереди по одной цели за заход.

ТЕПЕРЬ. Поле батча, заполненное на экране, — выбор владельца
(`batch_size_explicit`): «Авто» по-прежнему замедляет паузы, но батч не
уменьшает и пишет об этом в причину авто-темпа. Если поле пустое (или запуск
из бота, где батча на экране нет), «Авто» уменьшает батч, как раньше.

Стенд — харнесс test_invite_parallel_fleet: `_exec_mass_invite` напрямую с
фейковым движком, который записывает размер каждого батча.
"""
from __future__ import annotations

import asyncio

import pytest

from services import op_worker
from tests.miniapp_source import api_source


@pytest.fixture(autouse=True)
def _reset_account_claims():
    op_worker._accounts_in_use.clear()
    op_worker._operation_account_locks.clear()
    yield
    op_worker._accounts_in_use.clear()
    op_worker._operation_account_locks.clear()


class _Pool:
    async def execute(self, q, *a):
        return "OK"

    async def fetchrow(self, q, *a):
        return None

    async def fetch(self, q, *a):
        return []


ACCOUNTS = [{"id": i, "session_str": f"s{i}", "proxy_url": None} for i in (1, 2)]


async def _anoop(*a, **k):
    return None


async def _afalse(*a, **k):
    return False


def _false():
    async def _f():
        return False
    return _f()


@pytest.fixture
def stand(monkeypatch):
    import services.mass_inviter_engine as inv
    from services import flood_engine as fe

    batches: list[tuple[int, int]] = []

    async def invite_batch(session_str, acc, group, refs, pace_mult=1.0,
                           bulk=None, **_kw):
        batches.append((int(acc["id"]), len(refs)))
        return {"ok": len(refs), "failed": 0, "errors": []}

    async def _no_sleep(_):
        return None

    async def _limit(pool, acc_id):
        return {"limit": 1000, "used_today": 0, "remaining": 1000, "basis": "тест"}

    async def _floody_day(pool, owner_id):
        # Как flood_engine.auto_strategy при трёх флудах по флоту за сегодня.
        return {"pace_mult": 3.4, "batch_size": 1,
                "reason": "флудов за сегодня: 3 — замедляемся всем флотом"}

    async def _sel_all(pool, owner_id, **k):
        return ACCOUNTS

    async def _accounts(pool, q, *a):
        return ACCOUNTS if "LEFT JOIN user_proxies" in q else []

    monkeypatch.setattr(op_worker.asyncio, "sleep", _no_sleep)
    monkeypatch.setattr(op_worker, "_is_cancelled", lambda *a, **k: _false())
    monkeypatch.setattr(op_worker, "_safe_execute", _anoop)
    monkeypatch.setattr(op_worker._infra_mem, "is_account_quarantined", _afalse)
    monkeypatch.setattr(fe, "recommended_delay", lambda *a, **k: 0.0)
    monkeypatch.setattr(fe, "gaussian_delay", lambda base, **k: 0.0)
    monkeypatch.setattr(fe, "record_success", _anoop)
    monkeypatch.setattr(fe, "record_peer_flood", _anoop)
    monkeypatch.setattr(fe, "record_flood", _anoop)
    monkeypatch.setattr(fe, "recommended_daily_limit", _limit)
    monkeypatch.setattr(fe, "auto_strategy", _floody_day)
    monkeypatch.setattr(inv, "invite_batch", invite_batch)
    monkeypatch.setattr(op_worker.resource_selector, "select_all_active", _sel_all)
    monkeypatch.setattr(op_worker, "_safe_fetch", _accounts)
    monkeypatch.setenv("INVITE_PARALLEL", "2")
    return batches


def _run(refs, **params):
    p = {"group": "@g", "account_ids": [1, 2], "user_refs": refs, "pace": "auto"}
    p.update(params)
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(
            op_worker._exec_mass_invite(_Pool(), None, 78, 100, p))
    finally:
        loop.run_until_complete(op_worker.release_operation_accounts(78))
        loop.close()


TARGETS = [f"u{i}" for i in range(1, 31)]


def test_owner_batch_size_is_used_in_auto_mode(stand):
    res = _run(TARGETS, batch_size=8, batch_size_explicit=True)
    sizes = [n for _, n in stand]
    assert sizes and max(sizes) == 8, (
        f"заданный на экране батч 8 превратился в {sorted(set(sizes))} — "
        "аккаунт приглашает по одному")
    assert res["ok"] == len(TARGETS)
    assert "размер батча — ваш (8)" in res.get("summary", ""), (
        "владелец должен видеть, что авто-темп не тронул его батч")


def test_per_account_limit_still_caps_the_explicit_batch(stand):
    _run(TARGETS, batch_size=8, batch_size_explicit=True, per_account_limit=5)
    per_acc: dict[int, int] = {}
    for acc, n in stand:
        assert n <= 5, f"батч {n} больше лимита на аккаунт 5"
        per_acc[acc] = per_acc.get(acc, 0) + n
    assert per_acc and all(v <= 5 for v in per_acc.values()), (
        f"лимит на аккаунт за прогон не соблюдён: {per_acc}")
    assert any(n == 5 for _, n in stand), "лимит 5 при батче 8 — заход на 5, а не по одному"


def test_auto_still_shrinks_batch_nobody_chose(stand):
    """Запуск из бота (батча на экране нет) — «Авто» решает, как раньше."""
    _run(TARGETS[:6], batch_size=5)
    assert stand and {n for _, n in stand} == {1}


def test_api_marks_the_batch_the_owner_typed():
    api = api_source()
    assert 'params["batch_size_explicit"] = True' in api, (
        "без пометки исполнитель не отличит батч владельца от умолчания")
