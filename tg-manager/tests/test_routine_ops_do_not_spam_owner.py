"""Фоновые операции фермы и повторяющиеся алерты ИИ-аналитика не спамят владельца.

Жалоба: каждые 15 минут «Операция #N принята исполнителем · Ферма: отлёжка» и
«Операция #N завершена… постов: 0, …», плюс одинаковые «ИИ-аналитик:
критические проблемы» каждые 30 минут.
"""
import asyncio
import inspect

from services import infra_copilot, op_worker, resource_farm_ops, resource_farm_runner
from services.infra_copilot import CopilotInsight


def _run(coro):
    return asyncio.run(coro)


def test_farm_runner_marks_its_ops_scheduled():
    src = inspect.getsource(resource_farm_runner.run_once)
    assert src.count('"scheduled": True') == 3


def test_scheduled_op_skips_accepted_notice(monkeypatch):
    called = []

    async def fake_notify(*a, **k):
        called.append((a, k))
        return True

    monkeypatch.setattr(op_worker.db, "notify_if_enabled", fake_notify)
    assert _run(op_worker._notify_operation_accepted(
        None, object(), 1, 5, "farm_tend", scheduled=True)) is True
    assert called == []


def test_zero_tend_is_silent_problems_are_reported():
    base = {"posts": 0, "post_fail": 0, "bot_posts": 0, "joins": 0, "views": 0,
            "chat": 0, "backup": 0, "checked": 0, "lost": 0}
    assert resource_farm_ops._tend_result(dict(base), cancelled=False)["notify_owner"] is False
    assert resource_farm_ops._tend_result({**base, "posts": 3}, cancelled=False)["notify_owner"] is False
    assert resource_farm_ops._tend_result({**base, "post_fail": 1}, cancelled=False)["notify_owner"] is True
    assert resource_farm_ops._tend_result({**base, "lost": 1}, cancelled=False)["notify_owner"] is True


def test_scheduled_report_rules(monkeypatch):
    seen = {}

    async def dedup(pool, uid, key, window):
        first = key not in seen
        seen[key] = window
        return first

    monkeypatch.setattr(op_worker.db, "notify_dedup_ok", dedup)
    want = op_worker._scheduled_report_wanted
    # Ручной запуск — всегда.
    assert _run(want(None, 1, "farm_tend", {}, {}, "done", "x")) is True
    # Плановый рутинный успех — тишина.
    assert _run(want(None, 1, "farm_tend", {"scheduled": True}, {}, "done", "x")) is False
    # Исполнитель попросил сказать.
    assert _run(want(None, 1, "farm_tend", {"scheduled": True},
                     {"notify_owner": True}, "done", "x")) is True
    # Отмена — тишина.
    assert _run(want(None, 1, "farm_tend", {"scheduled": True}, {}, "cancelled", "x")) is False
    # Сбой — один раз, повтор того же сбоя (с другими числами) — тишина.
    assert _run(want(None, 1, "farm_create", {"scheduled": True}, {}, "failed",
                     "Нет аккаунтов: 3")) is True
    assert _run(want(None, 1, "farm_create", {"scheduled": True}, {}, "failed",
                     "Нет аккаунтов: 4")) is False
    assert _run(want(None, 1, "farm_create", {"scheduled": True}, {}, "failed",
                     "Другая ошибка")) is True


def _ins(title, cat="account"):
    return CopilotInsight(category=cat, severity="critical", title=title,
                          explanation="e", recommendation="r")


def test_copilot_alert_key_ignores_counts_and_order():
    k = infra_copilot._critical_alert_key
    assert k([_ins("3 аккаунта в бане"), _ins("Прокси мертвы", "proxy")]) == \
        k([_ins("Прокси мертвы", "proxy"), _ins("4 аккаунта в бане")])
    assert k([_ins("3 аккаунта в бане")]) != k([_ins("Очередь стоит", "queue")])


def test_copilot_loop_gates_alert_on_dedup():
    src = inspect.getsource(infra_copilot)
    assert "_critical_alert_key(critical[:3])" in src
    assert "_CRITICAL_REPEAT_S" in src
