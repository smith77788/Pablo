"""Пороги опытов Парсера материалов: числа из docs/PARSER_LAB.md не должны ухудшаться."""
from __future__ import annotations

import importlib.util
from pathlib import Path

from services.doclab import source as src

_P = Path(__file__).resolve().parents[1] / "deploy/scripts/parser_lab_experiments.py"
_spec = importlib.util.spec_from_file_location("parser_lab_experiments", _P)
lab = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lab)
CORPUS = (33, "9f784376bf1f99f9")


def test_the_corpus_is_frozen():
    """Числа в отчёте относятся ровно к этому набору. Меняете набор — меняйте отпечаток и таблицы отчёта вместе."""
    docs = [src.digest([d.layer(), d.truth]) for name in lab.DRIFTS for d, _, _ in lab.corpus(1, name)]
    assert (len(docs), src.digest(docs)[:16]) == CORPUS


def test_format_drift_is_survived_or_asked():
    r = lab.drift(2)
    assert r["ours"]["precision"] >= .99 and r["ours"]["silent"] <= .005 and r["ours"]["recall"] >= .92
    assert r["base"]["silent"] >= .08, "базовый способ тоже справляется — выигрыша нет"
    assert r["by"]["названия потеряны"]["ours"]["silent"] == 0


def test_links_recognise_columns_without_names():
    r = lab.links(6)
    assert r["+ связи"]["right"] > r["+ содержимое"]["right"] > r["+ тип"]["right"]
    assert r["+ связи"]["wrong"] == 0


def test_ambiguity_is_asked_and_answers_settle_it():
    r = lab.readings(30)
    assert r["ours_wrong"] == 0 < r["base_wrong"] and r["after_answers_right"] == r["all"]


def test_misreads_and_losses():
    r = lab.misread(6)
    assert r["false_alarms"] == 0 and r["fix_right"] == r["fix_offered"] >= .5 * r["hurt"]
    x = lab.loss(6)
    assert all(v["false"] == 0 for v in x.values()) and x["итог"]["found"] == 1 and x["ничего"]["found"] == 0


def test_two_readers_agree_and_tampering_is_caught():
    r = lab.proofs(1500)
    assert r["rejected_right"] == 0 and r["caught"] == r["tampered"] and r["readers_agree"] == r["readers_total"]


def test_contradictions_goals_and_copies():
    assert lab.contradictions(15)["accuracy"] >= .97
    g = lab.goals()
    assert g["precision"] >= .95 and g["recall"] >= .95 and g["silent"] == 0
    c = lab.copies(150)
    assert c["clusters"] > c["majority"] + .1 and c["no_copy_clusters"] >= c["no_copy_majority"] - .01
