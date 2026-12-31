"""Исходное ТЗ построчно в виду: каждый пункт раздела — в трассе, сделанное — с якорем.

09.08.2026 ТЗ уже выпадало из вида агентов, и продукт месяцами уходил не туда.
Трасса (docs/TZ_TRACE_*.json, deploy/scripts/tz_trace.py) держит три вещи:
новый пункт ТЗ не проходит мимо, сделанное не пропадает молча, откат виден.
"""
from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _mod():
    spec = importlib.util.spec_from_file_location("tz_trace", ROOT / "deploy/scripts/tz_trace.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _trace():
    return json.loads((ROOT / "docs/TZ_TRACE_05.json").read_text(encoding="utf-8"))


def test_the_trace_matches_the_spec_and_the_code():
    m = _mod()
    assert m.traces(), "нет ни одной трассы ТЗ"
    for path in m.traces():
        assert m.problems(json.loads(path.read_text(encoding="utf-8"))) == [], path.name


def test_a_spec_line_left_out_of_the_trace_is_caught():
    m = _mod()
    t = _trace()
    t["items"] = [i for i in t["items"] if i["requirement"] != "scale up"]
    assert any("scale up" in p for p in m.problems(t))


def test_a_done_requirement_whose_code_is_gone_is_caught():
    m = _mod()
    t = _trace()
    done = next(i for i in t["items"] if i["status"] == "done")
    done["anchors"] = [{"file": done["anchors"][0]["file"], "has": "этой строки в коде нет"}]
    assert any("пропал" in p for p in m.problems(t))


def test_marking_done_needs_an_anchor_and_a_rollback_is_caught():
    m = _mod()
    t = _trace()
    miss = next(i for i in t["items"] if i["status"] == "missing")
    t2 = copy.deepcopy(t)
    next(i for i in t2["items"] if i["requirement"] == miss["requirement"]
         and i["section"] == miss["section"])["status"] = "done"
    assert any("без якоря" in p for p in m.problems(t2))
    t3 = copy.deepcopy(t)
    for i in t3["items"]:
        if i["status"] == "done":
            i["status"] = "missing"
            break
    assert any("меньше пола" in p for p in m.problems(t3))


def test_the_intent_points_to_the_trace():
    assert "TZ_TRACE" in (ROOT / "docs/INTENT.md").read_text(encoding="utf-8")
