"""Экран операции по ТЗ владельца: модель `services/op_screen.extras`.

Проверяется то, что экран РЕШАЕТ, без базы и часов:

* «Остановить» спрашивает с точными целями и последствиями, а у идущей
  операции честно предупреждает: «Остановлена» — только после исполнителя;
* у завершённой операции нет подтверждения остановки и живых предупреждений;
* допуск исполнителей — «выбрано / допущено / реально участвовало»;
* рекомендация отделена от фактов и не обещает отсутствия блокировок;
* «Что получилось?» не считает необработанное ошибкой и требует сверки там,
  где исход не подтверждён.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from services import op_screen

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)


def _op(lifecycle, states=None, total=100, **kw):
    d = {"id": "7", "op_type": "broadcast", "lifecycle": lifecycle,
         "status": {"stopped": "cancelled", "stopping": "cancelled",
                    "waiting": "pending", "pausing": "running"}.get(lifecycle, lifecycle),
         "created_at": (NOW - timedelta(hours=1)).isoformat(),
         "started_at": (NOW - timedelta(minutes=50)).isoformat(),
         "total_items": total, "done_items": 0}
    if states is not None:
        d["targets"] = {"total": total, "states": [
            {"key": k, "label": k, "n": n, "filter": k} for k, n in states.items()]}
    d.update(kw)
    return d


def test_stop_confirm_names_targets_and_the_honest_stop():
    d = _op("running", {"done": 60, "failed": 5, "waiting": 30, "running": 5})
    c = op_screen.extras(d, {}, NOW)["stop_confirm"]
    assert c["title"] == "Остановить операцию?"
    assert "выполнено 60" in c["targets"] and "Не будут выполнены: 35" in c["targets"]
    assert "Остановка запрошена" in c["consequences"]
    assert "не откатится" in c["consequences"]


def test_waiting_operation_is_cancelled_not_stopped():
    c = op_screen.extras(_op("waiting", {"waiting": 100}), {}, NOW)["stop_confirm"]
    assert c["title"] == "Отменить операцию?" and c["button"] == "Отменить"
    assert "Остановка запрошена" not in c["consequences"]


def test_finished_operation_has_no_stop_and_no_live_warnings():
    d = _op("done", {"done": 100}, executors=[
        {"id": 1, "name": "Иван", "chosen": True, "acc_status": "cooldown", "floods": 4}],
        active_wait={"kind": "telegram_limit", "until": (NOW + timedelta(hours=1)).isoformat()})
    x = op_screen.extras(d, {}, NOW)
    assert x["stop_confirm"] is None
    tones = {f["tone"] for f in x["guard"]["facts"]}
    assert "warn" not in tones, "у завершённой операции остались живые предупреждения"
    assert x["guard"]["advice"] is None


def test_admission_explains_selected_admitted_participated():
    ex = [
        {"id": 1, "name": "А", "chosen": True, "acc_status": "active", "outcome": {"ok": 3, "err": 0}},
        {"id": 2, "name": "Б", "chosen": True, "acc_status": "banned"},
        {"id": 3, "name": "В", "chosen": True, "acc_status": "active", "stopped": True},
        {"id": 4, "name": "Г", "chosen": True, "acc_status": "active", "outcome": {"ok": 0, "err": 0}},
    ]
    a = op_screen.extras(_op("running", {"done": 3}, executors=ex), {}, NOW)["admission"]
    assert (a["selected"], a["admitted"], a["participated"]) == (4, 2, 1)
    assert a["text"] == "Выбрано 4, допущено 2, реально участвовало 1."


def test_admission_does_not_invent_participation_without_a_journal():
    ex = [{"id": 1, "name": "А", "chosen": True, "acc_status": "active"}]
    a = op_screen.extras(_op("running", executors=ex), {}, NOW)["admission"]
    assert a["participated"] is None and "не пишет" in a["text"]


def test_advice_is_separate_and_never_promises_safety():
    ex = [{"id": 1, "name": "А", "chosen": True, "acc_status": "banned"}]
    g = op_screen.extras(_op("running", {"done": 5, "waiting": 95}, executors=ex), {}, NOW)["guard"]
    assert g["advice"]["action"] == "pause"
    assert any("Не допускаются" in f["text"] for f in g["facts"])
    blob = " ".join(str(v) for v in g["advice"].values()).lower()
    for promise in ("без блокир", "гарантир", "безопасно", "не заблокир"):
        assert promise not in blob


def test_outcome_counts_unstarted_as_unstarted_and_asks_to_reconcile():
    d = _op("stopped", {"done": 40, "needs_check": 3, "untouched": 57})
    out = op_screen.extras(d, {}, NOW)["outcome"]
    text = " ".join(out["lines"])
    assert "Выполнено: 40 из 100." in text
    assert "Не начаты из-за остановки: 57." in text
    assert "С ошибкой" not in text, "необработанные цели посчитаны ошибками"
    assert "сверьте" in out["next"]


def test_live_operation_has_no_outcome_yet():
    assert op_screen.extras(_op("running", {"done": 1}), {}, NOW)["outcome"] is None


def test_history_marks_a_telegram_deferral_and_the_confirmed_stop():
    d = _op("waiting", {"waiting": 100}, scheduled_for=(NOW + timedelta(minutes=30)).isoformat(),
            error_msg="FloodWait 1800s", started_at=None)
    kinds = [e["kind"] for e in op_screen.extras(d, {}, NOW)["history"]]
    assert kinds[0] == "created" and "deferred" in kinds
    stopped = op_screen.extras(_op("stopped", {"done": 1}, finished_at=NOW.isoformat()), {}, NOW)
    texts = [e["text"] for e in stopped["history"]]
    assert "Исполнитель подтвердил остановку" in texts


def test_params_policy_follows_the_state():
    assert "не меняются" in op_screen.params_policy({"lifecycle": "running"})
    assert "аннулируются" in op_screen.params_policy({"lifecycle": "paused"})
    assert "новую операцию" in op_screen.params_policy({"lifecycle": "done"})


def test_the_status_route_hands_the_screen_model_to_the_mini_app():
    from tests.miniapp_source import api_function, js_function

    assert "_osc.extras(" in api_function("operation_status")
    body = js_function("openOpDetail")
    for part in ("opDetTabsHtml(o)", "opDetPane('history'", "opDetPane('targets'",
                 "opDetPane('executors'", "opDetPane('params'"):
        assert part in body
    assert "stop_confirm" in js_function("opDetAct")
