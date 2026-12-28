"""Высокое давление флота откладывает запуск, а не отказывает.

РАЗРЫВ. Мини-апп отвечал 429 «Инфраструктура перегружена: …» на вступление,
выход и жалобы, и человек должен был ждать и нажимать «запустить» ещё раз.
Ограничение нужно (бережёт аккаунты от бана), ручной повтор — нет: операция
ставится в очередь со сдвигом (infra_orchestrator.start_time_for_op).
"""
import asyncio
import pathlib
from datetime import datetime, timezone

from services import infra_orchestrator as io

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_busy_fleet_gives_a_later_start(monkeypatch):
    async def _busy(pool, owner, op_type="default", **kw):
        return False, "Риск бана Высокий (90/100) — операция заблокирована"

    monkeypatch.setattr(io, "is_ready_for_op", _busy)
    when, why = asyncio.run(io.start_time_for_op(None, 1, "bulk_join"))
    mins = (datetime.fromisoformat(when) - datetime.now(timezone.utc)).total_seconds() / 60
    # Округлено вверх до минуты: у двух тапов подряд время одинаковое.
    assert io.DEFER_WHEN_BUSY_MIN - 1 < mins <= io.DEFER_WHEN_BUSY_MIN + 1
    assert when == asyncio.run(io.start_time_for_op(None, 1, "bulk_join"))[0]
    f = io.deferred_fields(when, why)
    assert f["deferred"] is True and "Ничего делать не нужно" in f["note"]
    assert "заблокирована" not in f["note"]


def test_ready_fleet_starts_now(monkeypatch):
    async def _ok(pool, owner, op_type="default", **kw):
        return True, ""

    monkeypatch.setattr(io, "is_ready_for_op", _ok)
    assert asyncio.run(io.start_time_for_op(None, 1)) == (None, "")
    assert io.deferred_fields(None, "") == {}


def test_a_broken_check_does_not_block(monkeypatch):
    async def _boom(*a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(io, "is_ready_for_op", _boom)
    assert asyncio.run(io.start_time_for_op(None, 1)) == (None, "")


def test_no_miniapp_route_refuses_with_overloaded():
    # mini_app_api.py — монолит: его проверяет общий разбор tests.miniapp_source
    # ниже, здесь только вынесенные блоки.
    for f in ("mini_app_invite.py", "mini_app_channels.py",
              "mini_app_protection.py", "mini_app_uch.py"):
        src = (ROOT / "services" / f).read_text(encoding="utf-8")
        assert "Инфраструктура перегружена" not in src, f
        assert "start_time_for_op" in src, f


def test_the_monolith_api_does_not_refuse_with_overloaded_either():
    from tests.miniapp_source import api_source

    src = api_source()
    assert "Инфраструктура перегружена" not in src
    assert "start_time_for_op" in src
