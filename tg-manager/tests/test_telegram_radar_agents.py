"""Конвейер четырёх агентов Telegram Behavior Radar целиком, без базы.

Детективу вместо SQL подставляется прогон инструментов с синтетическими
групповыми строками (tests/telegram_radar_synthetic.group_rows: те же сдвиги,
что заложены в синтетический флот). ИИ — подставная функция, которая
отвечает по-разному Стратегу и Редактору и может выдумывать цифры и жаргон.
Проверяется граф: Детектив → Стратег → Редактор ⇄ Критик (до двух кругов
правок) → шаблон, журнал шагов и то, что ничто похожее на персональные данные
не проходит ни в отчёт, ни в пост.
"""
from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timezone

import pytest

from services import telegram_radar_agents as G
from services import telegram_radar_aggregator as A
from services import telegram_radar_editor as E
from services import telegram_radar_snapshot as S
from tests import telegram_radar_synthetic as syn

END = datetime(2026, 12, 28, 7, 0, tzinfo=timezone.utc)


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _tools(win):
    return syn.group_rows(), {t.name: 3 for t in A.TOOLS}


async def _thin_tools(win):
    rows = syn.group_rows()
    rows["actions"] = [dict(r, answered=20, restrained=2) for r in rows["actions"]]
    return rows, {t.name: 1 for t in A.TOOLS}


def _report() -> G.BehaviorAnomaliesReport:
    steps: list[G.StepLog] = []
    return _run(G.DataDetective(_tools).run(None, "7d", END, steps))


def _good_post(report) -> str:
    return E.render_template(report.snapshot).replace("<b>", "**").replace("</b>", "**")


class FakeLLM:
    """Отвечает Стратегу JSON-тезисами, Редактору — по сценарию."""

    def __init__(self, editor_answers, insights=None):
        self.editor_answers = list(editor_answers)
        self.insights = insights
        self.prompts: list[tuple[str, str]] = []

    async def __call__(self, prompt, system):
        self.prompts.append((system, prompt))
        if system == G.STRATEGIST_SYSTEM:
            return json.dumps(self.insights or [], ensure_ascii=False)
        return self.editor_answers.pop(0) if self.editor_answers else None


# ── Детектив ──────────────────────────────────────────────────────────────────
def test_detective_reports_only_significant_shifts_and_anchor_facts():
    rep = _report()
    assert rep.enough_data
    topics = [(f.topic, f.direction) for f in rep.facts]
    assert ("action", "stricter") in topics and ("action", "softer") in topics
    assert ("pace", "stricter") in topics and ("hours", "info") in topics
    # «Приглашения» без значимого сдвига в отчёт как сдвиг не попадают.
    assert not any("приглашения" in f.statement for f in rep.facts if f.topic == "action")
    assert [f.id for f in rep.facts] == [f"F{i}" for i in range(1, len(rep.facts) + 1)]
    S.assert_zero_pii(rep.model_dump(mode="json"), max_len=400)


def test_detective_tool_output_outside_the_whitelist_is_refused():
    with pytest.raises(A.UnsafeToolOutput):
        A.safe_rows("action_restraint", [{"is_cur": True, "answered": 10, "acc_id": 9100001}])


def test_every_detective_tool_is_read_only_text():
    for tool in A.TOOLS:
        head = re.sub(r"\s+", " ", tool.sql).upper()
        assert not re.search(r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|GRANT)\b", head), tool.name
        assert tool.name in A.TOOL_FIELDS and tool.purpose


# ── Полный конвейер ───────────────────────────────────────────────────────────
def test_pipeline_without_llm_uses_rules_and_template_and_passes_the_critic():
    res = _run(G.Orchestrator(use_llm=False, tool_runner=_tools).run(None, "7d", END))
    assert res.status == "approved"
    assert res.insights.source == "rules" and res.draft.source == "template"
    assert [v.approved for v in res.verdicts] == [True]
    agents = [s.agent for s in res.steps]
    assert agents[:len(A.TOOLS)] == ["detective"] * len(A.TOOLS)
    assert {"detective", "strategist", "editor", "critic", "orchestrator"} <= set(agents)
    assert all(s.duration_ms >= 0 for s in res.steps)
    S.assert_zero_pii([s.model_dump() for s in res.steps], max_len=200)


def test_thin_data_stops_after_the_detective():
    res = _run(G.Orchestrator(use_llm=False, tool_runner=_thin_tools).run(None, "7d", END))
    assert res.status == "skipped" and res.draft is None
    assert not any(s.agent in ("strategist", "editor", "critic") for s in res.steps)


def test_strategist_drops_insights_with_made_up_numbers_or_missing_facts():
    rep = _report()
    pace = next(f for f in rep.facts if f.topic == "pace")
    good = {"observation": pace.statement, "cause": "Telegram ценит естественный ритм.",
            "advice": f"Держать паузу от {rep.snapshot.pace.current_gap_s} секунд.",
            "fact_ids": [pace.id]}
    invented = dict(good, advice="Держать паузу от 47 секунд.")
    no_fact = dict(good, fact_ids=["F99"])
    jargon = dict(good, cause="Telegram режет по FloodWait.")
    llm = FakeLLM([_good_post(rep)], insights=[good, invented, no_fact, jargon, "мусор"])
    steps: list[G.StepLog] = []
    draft = _run(G.BehaviorStrategist(llm).run(rep, steps))
    assert draft.source == "llm" and len(draft.insights) == 1 and draft.dropped == 4
    assert "ФАКТЫ" in llm.prompts[0][1] and "99911" not in llm.prompts[0][1]


def test_reflection_loop_critic_catches_a_made_up_figure_and_jargon_and_editor_fixes_it():
    rep = _report()
    bad = _good_post(rep) + "\n\nПо нашим логам FloodWait стал длиннее на 37%."
    llm = FakeLLM([bad, _good_post(rep)])
    res = _run(G.Orchestrator(complete=llm).from_report(rep))
    assert res.status == "approved" and res.draft.source == "llm" and res.draft.iteration == 1
    first = res.verdicts[0]
    assert not first.approved
    crit = {i.criterion for i in first.issues}
    assert {"grounding", "clarity"} <= crit
    assert any("37" in i.detail for i in first.issues if i.criterion == "grounding")
    assert res.verdicts[-1].approved
    revise_prompt = [p for s, p in llm.prompts if s == G.EDITOR_SYSTEM][-1]
    assert "ЗАМЕЧАНИЯ" in revise_prompt and "37" in revise_prompt
    actions = [(s.agent, s.action, s.iteration) for s in res.steps]
    assert ("editor", "revise", 1) in actions and ("critic", "review", 1) in actions


def test_stubborn_editor_gets_two_rounds_then_the_template():
    rep = _report()
    bad = _good_post(rep) + "\nНаша система обработала 120 задач."
    llm = FakeLLM([bad, bad, bad])
    res = _run(G.Orchestrator(complete=llm).from_report(rep))
    assert [v.approved for v in res.verdicts] == [False, False, False, True]
    assert sum(1 for s in res.steps if s.action == "revise") == G.MAX_REVISIONS
    assert any(s.action == "fallback" for s in res.steps)
    assert res.status == "approved" and res.draft.source == "template"
    assert E.problems(res.text, rep.snapshot) == []


def test_critic_privacy_catches_usernames_phones_and_links():
    rep = _report()
    for leak in ("Пишите @radar_admin.", "Номер +79991110000 под проверкой.",
                 "Подробнее: t.me/somechannel"):
        d = G.EditorDraft(text=E.render_template(rep.snapshot) + "\n" + leak, source="llm",
                          iteration=0)
        v = G.FactCheckerCritic().review(rep, d, 0, [])
        assert not v.approved and any(i.criterion == "privacy" for i in v.issues), leak


def test_critic_catches_a_before_after_pair_taken_from_two_facts():
    rep = _report()
    msg = next(a for a in rep.snapshot.actions if a.category == "messages")
    soft = next(a for a in rep.snapshot.actions if a.restraint.direction == "softer")
    mixed = (f"Сообщения: {E.fmt(msg.restraint.current_pct)}% против "
             f"{E.fmt(soft.restraint.baseline_pct)}% в норме.")
    d = G.EditorDraft(text=E.render_template(rep.snapshot) + "\n" + mixed, source="llm",
                      iteration=0)
    v = G.FactCheckerCritic().review(rep, d, 0, [])
    assert any(i.criterion == "grounding" and "одного факта" in i.detail for i in v.issues)


def test_critic_flags_long_sentences():
    rep = _report()
    long = "Telegram " + " ".join(["сейчас"] * 45) + "."
    d = G.EditorDraft(text=E.render_template(rep.snapshot) + "\n" + long, source="llm",
                      iteration=0)
    v = G.FactCheckerCritic().review(rep, d, 0, [])
    assert any("длинное предложение" in i.detail for i in v.issues)


def test_regeneration_rebuilds_the_report_from_the_stored_snapshot():
    rep = _report()
    again = G.report_from_snapshot(
        S.TelegramBehaviorShiftSnapshot.model_validate_json(rep.snapshot.to_json()))
    assert [f.statement for f in again.facts] == [f.statement for f in rep.facts]
