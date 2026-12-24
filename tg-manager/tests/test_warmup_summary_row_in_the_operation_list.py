"""Сводная строка прогрева в списке операций (S1).

Ходы прогрева в чатах список операций не отдаёт (#946): при активной сессии
их сотни в сутки. Список показывает над строками операций сводку — строку на
сессию за сутки из /api/miniapp/operations/warmup_sessions: ходов, удачных,
ошибок, последняя причина; тап открывает ходы по типу. С фильтром или в
журнале проекта сводки нет. Код — в ленивом модуле, главная страница не растёт.
"""
from __future__ import annotations

from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "mini_app"
VIEW = (APP / "queue_notifications_view.js").read_text(encoding="utf-8")
INDEX = (APP / "index.html").read_text(encoding="utf-8")


def test_the_summary_reads_the_session_route():
    assert "export async function renderWarmupSummary(revision)" in VIEW
    assert "/api/miniapp/operations/warmup_sessions?days=1" in VIEW


def test_the_list_loader_draws_the_summary():
    load = INDEX[INDEX.index("async function loadOps()"):INDEX.index("function renderOps()")]
    assert "m.renderWarmupSummary(revision)" in load


def test_a_filtered_list_or_a_project_journal_has_no_summary():
    body = VIEW[VIEW.index("export async function renderWarmupSummary"):]
    assert "OPS_TYPE || OPS_FILTER || OPS_SEARCH || OPS_ERRORS_ONLY || OPS_PROJECT_ID" in body
    assert "box.replaceChildren();" in body


def test_a_tap_opens_the_turns_and_no_text_goes_through_html():
    body = VIEW[VIEW.index("function warmupRow"):]
    assert "window.onOpsType('chat_warmup')" in VIEW
    assert "innerHTML" not in body, "причина хода — чужой текст, только textContent"


def test_a_stale_answer_is_dropped():
    assert "if (revision !== OPS_LOAD_REVISION) return;" in VIEW
