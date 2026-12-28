"""Пороги экспериментов проектов пространств: числа из docs/SPACE_LAB.md не должны ухудшаться."""
from __future__ import annotations

import importlib.util
from pathlib import Path

_P = Path(__file__).resolve().parents[1] / "deploy/scripts/space_lab_experiments.py"
_spec = importlib.util.spec_from_file_location("space_lab_experiments", _P)
lab = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lab)


def test_views_lose_nothing():
    r = lab.views(60)
    assert r["lossless"] == r["templates"] == 10
    assert (r["text_fail"], r["diff_fail"], r["config_fail"]) == (0, 0, 0)


def test_descriptions_are_understood():
    for name in ("space_intents", "space_intents_fresh"):
        r = lab.intents(name)
        assert r["precision"] >= .95 and r["recall"] >= .95, r["misses"]
        assert (r["ban_broken"], r["invalid"], r["without_reason"]) == (0, 0, 0)


def test_known_defects_are_caught_without_false_alarms():
    r = lab.defects()
    assert r["false_alarms"] == 0
    assert r["total"]["both"] == r["total"]["healed"] == r["total"]["n"] >= 80
    assert r["total"]["check"] < r["total"]["n"] > r["total"]["twin"], "по отдельности способы неполны — нужны оба"


def test_merge_loses_nothing_silently_and_facts_name_exact_materials():
    assert lab.merges(80)["lost_silently_merge"] == 0
    f = lab.fact_impact(30)
    assert f["exact"] == f["runs"] and f["stale_seen"]
