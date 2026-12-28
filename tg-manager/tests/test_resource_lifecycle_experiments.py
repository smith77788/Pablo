"""Выводы экспериментов держатся: каждое новое правило лучше прежнего на тех же сценариях."""
from tests import lifecycle_experiments as lab


def test_a_step_is_done_only_when_telegram_confirmed_it():
    got = lab.decoration()
    assert got["scenarios"] == 125 and got["old_false_done"] == 26
    assert got["new_false_done"] == got["new_no_trace"] == 0


def test_readiness_never_contradicts_the_evidence_and_asks_telegram_less():
    got = lab.verdicts()
    assert got["old_wrong"] > 200, "срок и регулярность постов не видят состояния ресурса"
    assert got["new_wrong"] == 0
    assert got["checks_planned"] < got["checks_naive"] / 5


def test_two_windows_never_lose_an_edit_silently():
    got = lab.concurrent_edits()
    assert got["old_lost"] == 56 and got["new_lost"] == 0
    assert got["merged"] > got["asked"], "независимые правки сливаются без вопросов"


def test_an_approval_covers_exactly_what_was_read():
    got = lab.approvals()
    assert got["flag_leaks"] == 4
    assert got["hash_leaks"] == got["needless"] == 0


def test_the_fleet_report_names_causes_not_symptoms():
    got = lab.fleet()
    assert got["symptoms"] == 220 and got["causes"] == 3 and got["covered"] == 60


def test_the_order_of_answers_does_not_change_the_state():
    got = lab.delivery_orders()
    assert got["old_states"] > 1 and got["new_states"] == 1 and got["value_lost"] == 0
