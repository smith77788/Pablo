"""Отчёт по операции советует следующий шаг (ТЗ 27.05, раздел 14: «what to do next»).

Отчёт говорил, что произошло, что удалось, упало и пропущено, но шаг оставлял
владельцу. Совет выводится из тех же записей по целям, что идут в отчёт:
сначала то, что мешает повтору (сессия, прокси, флуд, права), потом сам повтор.
"""
from __future__ import annotations

from services import operation_report_pdf as rpdf


def _ev(state, message=""):
    return {"target": "@t", "state": state, "message": message}


def test_a_clean_run_needs_nothing():
    assert rpdf.next_steps([_ev("done"), _ev("done")]) == ["Делать ничего не нужно: прошли все (2 цели)."]


def test_failures_name_the_cause_to_fix_before_the_retry():
    steps = rpdf.next_steps([
        _ev("failed", "сессия аккаунта недействительна — войдите в аккаунт заново"),
        _ev("failed", "не удалось подключиться к Telegram"),
        _ev("failed", "Telegram просит подождать 30 с"),
        _ev("done"),
    ])
    assert steps[0].startswith("Упавших по этой причине — 1: перезайдите")
    assert any("прокси" in s for s in steps) and any("позже" in s for s in steps)
    # Сам повтор — после причин, и только упавших.
    assert steps[-1].startswith("Повторите только упавшие (3)")


def test_unanswered_targets_are_checked_by_hand_not_retried():
    steps = rpdf.next_steps([_ev("needs_check"), _ev("done")])
    assert steps == ["Сверьте вручную 1 цель: Telegram не ответил, действие могло пройти. "
                     "Повтор по ним может дать дубль."]


def test_a_running_operation_says_the_report_is_partial():
    steps = rpdf.next_steps([_ev("done")], finished=False)
    assert steps == ["Операция ещё идёт: отчёт неполный. Скачайте его снова, когда она завершится."]


def test_skips_alone_need_no_retry():
    steps = rpdf.next_steps([_ev("skipped", "уже в группе"), _ev("done")])
    assert steps and "Повторять их не нужно" in steps[0]


def test_the_endpoint_passes_whether_the_operation_finished():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "services/mini_app_operations.py").read_text(encoding="utf-8")
    assert '"finished": lifecycle not in' in src


def test_counts_read_as_russian():
    assert [rpdf._targets(n) for n in (1, 2, 5, 11, 12, 21, 22, 25)] == [
        "1 цель", "2 цели", "5 целей", "11 целей", "12 целей", "21 цель", "22 цели", "25 целей"]
