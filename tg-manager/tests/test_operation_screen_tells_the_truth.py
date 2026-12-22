"""Экран операции говорит правду о состоянии и даёт управлять идущей работой.

Что было (01.12.2026). Сервер уже умел три вещи, которых экран не давал:

* паузу ИДУЩЕЙ операции на ходу (pause_requested → «Приостанавливается»),
  а карточка писала «Запущенную операцию можно только отменить»;
* снятие отдельных аккаунтов с операции (POST .../stop_accounts) — ни один
  экран эту ручку не звал;
* честный статус «Остановка запрошена» до подтверждения исполнителя
  (op_status.lifecycle_state), а карточка рисовала значок по колонке status
  и сразу после нажатия писала «Отменено», хотя исполнитель ещё работал.

Плюс счётчики журнала считали СТРОКИ: цель с повтором шла в два среза, а
цели, до которых очередь не дошла, не было видно вовсе. Теперь сервер
считает цели (op_status.target_breakdown), каждую ровно в одном состоянии.
"""
from __future__ import annotations

import re
from pathlib import Path

from services import op_status

from tests.miniapp_source import miniapp_source
from tests.worker_source import worker_source

ROOT = Path(__file__).resolve().parent.parent
HTML = miniapp_source()
OPS = (ROOT / "services" / "mini_app_operations.py").read_text(encoding="utf-8")


def _fn(name: str) -> str:
    m = re.search(r"(?:async\s+)?function\s+" + re.escape(name) + r"\s*\(", HTML)
    assert m, f"нет функции {name}"
    i = HTML.index("{", m.end())
    depth = 0
    for j in range(i, len(HTML)):
        if HTML[j] == "{":
            depth += 1
        elif HTML[j] == "}":
            depth -= 1
            if depth == 0:
                return HTML[m.start(): j + 1]
    raise AssertionError(name)


def _states(res: dict) -> dict:
    return {x["key"]: x["n"] for x in res["states"]}


# ── Счётчики по целям ───────────────────────────────────────────────────────

def test_every_target_lands_in_exactly_one_state():
    res = op_status.target_breakdown(
        {"ok": 5, "error": 2, "started": 1}, 10, "running")
    assert _states(res) == {"waiting": 2, "running": 1, "done": 5, "failed": 2}
    assert sum(_states(res).values()) == res["total"] == 10


def test_unanswered_request_of_a_finished_op_needs_check_not_success():
    res = op_status.target_breakdown({"ok": 3, "started": 2}, 5, "done")
    st = _states(res)
    assert st.get("needs_check") == 2
    assert st.get("done") == 3


def test_untouched_targets_of_a_cancelled_op_are_cancelled_not_errors():
    res = op_status.target_breakdown({"ok": 2}, 6, "cancelled")
    st = _states(res)
    assert st == {"done": 2, "cancelled": 4}
    assert "failed" not in st


def test_unprocessed_targets_are_not_counted_as_errors():
    res = op_status.target_breakdown({"ok": 1}, 4, "partial")
    assert _states(res) == {"done": 1, "untouched": 3}


def test_targets_processed_without_a_log_row_are_not_called_untouched():
    """У части операций журнал пишет не каждую цель: done_items больше."""
    res = op_status.target_breakdown({"error": 1}, 10, "done", done_items=10)
    st = _states(res)
    assert "untouched" not in st
    assert st["unlogged"] == 9
    assert sum(st.values()) == 10


def test_unknown_outcome_is_neither_success_nor_error():
    st = _states(op_status.target_breakdown({"joined": 2}, 2, "done"))
    assert st == {"other": 2}


def test_counter_opens_only_a_log_filter_the_log_understands():
    res = op_status.target_breakdown({"ok": 1, "joined": 1}, 2, "done")
    f = {x["key"]: x["filter"] for x in res["states"]}
    assert f["done"] == "ok"
    assert f["other"] == ""
    assert op_status.LOG_FILTERS <= {
        "ok", "fail", "failed", "error", "skip", "skipped", "started"}


def test_status_endpoint_counts_targets_once_and_is_owner_scoped():
    body = OPS[OPS.index("async def operation_status"):OPS.index("async def operation_log")]
    # Запрос журнала уехал в ОБЩИЕ константы (`_JOURNAL_COLS`/`_JOURNAL_JOINS`):
    # их делят карточка операции и живой снимок, чтобы счёт целей не разошёлся
    # между ними. Окно между именами двух ручек такой переезд не видит, и тест
    # покраснел на верном коде. Судим по тому, что ручка берёт общий кусок, а
    # в самом куске стоит `DISTINCT ON` — иначе цель считалась бы по разу на
    # каждую запись журнала.
    assert "_JOURNAL_JOINS" in body, (
        "ручка собирает запрос журнала сама — счёт целей разойдётся с живым "
        "снимком")
    joins = OPS[OPS.index("_JOURNAL_JOINS = ("):]
    assert "DISTINCT ON (ol.target)" in joins[:4000], (
        "общий кусок перестал брать по одной записи на цель")
    assert "q.owner_id=$2" in body
    # Разбор журнала — тоже общий (`_apply_operation_journal`): он решает, что
    # делать с пропавшим журналом, и один ответ на это лучше двух.
    assert "_apply_operation_journal(" in body, (
        "ручка разбирает журнал сама — ответ на его пропажу разойдётся с "
        "живым снимком")
    applier = OPS[OPS.index("def _apply_operation_journal"):]
    assert "target_breakdown(" in applier[:2000], (
        "общий разбор перестал считать срез целей")
    assert "journal_unavailable" in applier[:2000], (
        "пропавший журнал снова выдаётся за пустую историю целей")
    assert 'd["executors"]' in body


# ── Экран ───────────────────────────────────────────────────────────────────

def test_status_badge_follows_the_lifecycle_not_the_raw_column():
    det = _fn("openOpDetail")
    assert "_opLifeBadge(o)" in det
    assert "stb(o.status)" not in det
    badge = _fn("_opLifeBadge")
    assert "lifecycle" in badge
    assert "Остановка запрошена" in HTML[HTML.index("const OP_LIFE_BADGE"):]


def test_running_operation_can_be_paused_and_stopped_from_its_screen():
    ctl = _fn("_opDetControlsHtml")
    running = ctl[ctl.index("lc === 'running'"):ctl.index("lc === 'pausing'")]
    assert "opDetAct('pause'" in running
    assert "opDetAct('cancel'" in running
    assert "можно только отменить" not in _fn("openOpDetail")


def test_accounts_can_be_taken_off_a_running_operation():
    stop = _fn("opDetStopAccounts")
    assert "/stop_accounts" in stop
    assert "askConfirm(" in stop
    assert "_opDetExecutorsHtml(o)" in _fn("openOpDetail")


def test_actions_keep_the_screen_open_and_reread_it():
    act = _fn("opDetAct")
    assert "openOpDetail(id)" in act
    ctl = _fn("_opDetControlsHtml")
    assert "back()" not in ctl


def test_lost_connection_is_not_shown_as_a_stopped_operation():
    w = _fn("_opDetWatch")
    assert "Данные не обновляются с" in w
    assert "Обновить" in w


def test_cancel_toast_does_not_claim_the_work_has_stopped():
    c = _fn("cancelOp")
    assert "'⚠️ Операция отменена'" not in c


def test_each_executor_shows_what_it_did_and_why_not():
    ex = _fn("_opDetExecutorsHtml")
    assert "e.outcome" in ex and "Последняя причина" in ex
    assert "не сделали ни одной цели" in ex


def test_join_and_invite_journal_who_did_the_target():
    import ast
    src = worker_source()
    tree = ast.parse(src)
    for name in ("_exec_mass_invite", "_exec_bulk_join_inner"):
        fn = next(n for n in ast.walk(tree)
                  if isinstance(n, ast.AsyncFunctionDef) and n.name == name)
        body = ast.get_source_segment(src, fn) or ""
        # R3: за acc_id может идти код итога (outcome) — исполнитель от этого
        # не пропадает.
        assert ("message, acc_id)" in body or "message, acc_id, outcome)" in body), (
            f"{name}: журнал не знает исполнителя")
