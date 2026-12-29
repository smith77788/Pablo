"""Отдача роста подключена к организму (замысел п.1 — единый организм).

Агент роста уже учился на исходах публикаций ЛОКАЛЬНО (growth_learning:
отсеивал мёртвые запросы). Но организм (мир-снимок + мозг + сердцебиение) этого
не видел: он знал только про безопасность (не словить бан), а про РЕЗУЛЬТАТ
роста — нет. Здесь отдача роста становится частью организма: сводка входит в
секцию growth мир-снимка, мозг предупреждает об обвале, а точка публикации
эмитит событие growth_yield_low в память организма.
"""
from __future__ import annotations

import os

from services import growth_learning as gl
from services.organism import brain

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _src(rel):
    return open(os.path.join(ROOT, rel), encoding="utf-8").read()


# ── Чистые функции сводки отдачи ─────────────────────────────────────────────

def test_yield_summary_counts_dead_and_rate():
    stats = {
        "ниша а": {"tries": 5, "good": 0, "deleted": 0},   # выдохся (≥3, 0 живых)
        "ниша б": {"tries": 4, "good": 0, "deleted": 2},   # выдохся
        "ниша в": {"tries": 2, "good": 1, "deleted": 0},   # живой
    }
    s = gl.yield_summary(stats)
    assert s["keywords"] == 3
    assert s["dead_keywords"] == 2
    assert s["tries"] == 11 and s["good"] == 1 and s["deleted"] == 2
    assert s["yield_rate"] == round(1 / 11, 3)


def test_yield_summary_empty():
    s = gl.yield_summary({})
    assert s == {"keywords": 0, "dead_keywords": 0, "tries": 0,
                 "good": 0, "deleted": 0, "yield_rate": None}


def test_yield_is_low_on_many_tries_no_posts():
    # 10 попыток, ни одной живой публикации — ниша не заходит.
    stats = {f"к{i}": {"tries": 2, "good": 0, "deleted": 0} for i in range(5)}
    assert gl.yield_is_low(gl.yield_summary(stats)) is True


def test_yield_is_low_when_most_keywords_dead():
    # Запросов было 5, выдохлись 4 (осталось < MIN_KEYWORDS=3), отдача низкая.
    stats = {f"d{i}": {"tries": 4, "good": 0, "deleted": 1} for i in range(4)}
    stats["alive"] = {"tries": 3, "good": 0, "deleted": 0}  # тоже выдохся
    assert gl.yield_is_low(gl.yield_summary(stats)) is True


def test_single_failure_is_not_low():
    # Один-два промаха и живой запрос — это НЕ обвал ниши (защита от ложного).
    stats = {
        "ок": {"tries": 3, "good": 2, "deleted": 0},
        "промах": {"tries": 1, "good": 0, "deleted": 0},
    }
    assert gl.yield_is_low(gl.yield_summary(stats)) is False


def test_healthy_growth_is_not_low():
    stats = {f"к{i}": {"tries": 4, "good": 3, "deleted": 0} for i in range(4)}
    assert gl.yield_is_low(gl.yield_summary(stats)) is False


def test_no_data_is_not_low():
    # Нет попыток — нечего судить, не паникуем.
    assert gl.yield_is_low(gl.yield_summary({})) is False


# ── Мозг реагирует на обвал отдачи ───────────────────────────────────────────

def test_brain_warns_on_low_yield():
    snap = {"growth": {"channels": 3, "growth_ops_7d": 5,
                       "yield_low": True, "yield_rate": 0.04, "dead_keywords": 6}}
    ids = [s["id"] for s in brain.build_suggestions(snap)]
    assert "growth_yield_low" in ids
    s = next(s for s in brain.build_suggestions(snap) if s["id"] == "growth_yield_low")
    assert s["severity"] == "warn" and s["action"] == {"kind": "growth"}


def test_brain_silent_when_yield_ok():
    snap = {"growth": {"channels": 3, "growth_ops_7d": 5, "yield_low": False}}
    ids = [s["id"] for s in brain.build_suggestions(snap)]
    assert "growth_yield_low" not in ids


def test_brain_suggestion_can_be_dismissed():
    snap = {"growth": {"yield_low": True, "yield_rate": 0.0, "dead_keywords": 4}}
    ids = [s["id"] for s in brain.build_suggestions(snap, dismissed=["growth_yield_low"])]
    assert "growth_yield_low" not in ids


# ── Проводка: мир читает отдачу, публикация эмитит событие ────────────────────

def test_world_growth_section_reads_yield():
    src = _src("services/organism/world.py")
    body = src[src.index("async def _growth("):]
    body = body[:body.index("async def _seo(")]
    assert "yield_summary(" in body and "yield_is_low(" in body
    assert '"yield_low"' in body and "niche_growth_targets" in body


def test_publish_emits_yield_low_to_organism():
    src = _src("services/op_drivers/content.py")
    assert 'spine.emit(pool, owner_id, "growth_yield_low"' in src
    assert "yield_is_low(" in src
