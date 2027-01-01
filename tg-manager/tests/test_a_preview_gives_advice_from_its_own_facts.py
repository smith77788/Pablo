"""Предпросмотр советует перед запуском, и только по своим фактам.

ТЗ 27.05, раздел 05, «Operation simulation: recommendations». Совет берётся
из того, что предпросмотр уже посчитал: неготовые аккаунты и каналы и прогноз
неудач. Нет фактов — нет советов; совет про пересечение с идущими
операциями даёт _conflicts.
"""
import inspect

from services import op_preview

A = op_preview._advice


def test_no_facts_no_advice():
    assert A(None, None, 100) == []
    assert A({"accounts": {"total": 5, "not_ready": 0}}, {"expected_failed": 1}, 100) == []


def test_all_accounts_down_is_said_plainly():
    out = A({"accounts": {"total": 3, "not_ready": 3}}, None, 10)
    assert len(out) == 1 and "ни один из выбранных аккаунтов" in out[0]


def test_some_accounts_and_channels_not_ready():
    out = A({"accounts": {"total": 10, "not_ready": 2}, "channels": {"total": 4, "not_ready": 1}}, None, 10)
    assert out[0].startswith("Совет: неготовые аккаунты") and "аккаунта-админа" in out[1]


def test_many_expected_failures_suggest_a_trial_run():
    assert "на части целей" in A(None, {"expected_failed": 20}, 100)[0]
    assert A(None, {"expected_failed": 19}, 100) == []
    assert A(None, {"expected_failed": 5}, 10) == []  # мелкий запуск — пробовать незачем


def test_summarize_puts_advice_after_the_facts():
    src = inspect.getsource(op_preview.summarize)
    assert src.index("_conflicts(pool") < src.index("advice = _advice(readiness, forecast")
    assert '"advice": advice' in src
