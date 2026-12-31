"""Пересборка генома не «отмывает» потерю, а перенос поля не считается потерей.

Раскопки по истории git (deploy/scripts/genome_history.py, 28.12.2026)
показали две слабости сторожа функционального генома:

* `functional_genome.py --write` записывал только то, что видит в коде.
  Агент, получив красного сторожа, мог пересобрать реестр — и пропавшая
  функция исчезала из него, спрятанная записывалась с новой глубиной, а
  выключенный ИИ — мёртвым. Красное становилось зелёным без возврата функции.
* Перенос поля в другой файл (ключ «control:id@место») или переименование
  вызова ИИ (suggest → _suggest) сторож считал потерей — ложная тревога,
  которая приучает отмахиваться от настоящих.

Плюс план изменений продукта для PR: владелец видит не строки кода, а что
добавилось, переехало, спряталось или потерялось.
"""
from __future__ import annotations

import importlib.util
import json
import pathlib
import sys

import pytest

_PATH = pathlib.Path(__file__).resolve().parents[1] / "deploy" / "scripts" / "functional_genome.py"
_spec = importlib.util.spec_from_file_location("functional_genome_nf", _PATH)
fg = importlib.util.module_from_spec(_spec)
sys.modules["functional_genome_nf"] = fg
_spec.loader.exec_module(fg)


def _g(**features):
    return {"features": features}


@pytest.fixture()
def genome_file(tmp_path, monkeypatch):
    path = tmp_path / "genome.json"
    monkeypatch.setattr(fg, "GENOME_PATH", path)
    monkeypatch.setattr(fg, "_sync_js", lambda moves: None)

    def put(**features):
        path.write_text(json.dumps(_g(**features), ensure_ascii=False), encoding="utf-8")
    return path, put


def test_a_rebuild_keeps_a_lost_feature_so_the_guard_stays_red(genome_file):
    path, put = genome_file
    tile = {"kind": "catalogue_tile", "title": "Архив", "opener": "openArchiveX", "depth": 1}
    put(**{"tile:Архив": tile})
    fg.write(_g(), depths={}, today="2026-12-28")
    kept = json.loads(path.read_text(encoding="utf-8"))
    assert kept["features"]["tile:Архив"] == tile, "пересборка забыла потерянную плитку"
    assert fg.diff(kept, _g(), {})["lost"], "после пересборки сторож должен остаться красным"


def test_a_rebuild_keeps_the_old_depth_of_a_buried_setting(genome_file):
    path, put = genome_file
    put(**{"control:arcFind": {"kind": "control", "title": "Поиск по архиву", "depth": 1}})
    deeper = _g(**{"control:arcFind": {"kind": "control", "title": "Поиск по архиву", "depth": 4}})
    fg.write(deeper, depths={}, today="2026-12-28")
    kept = json.loads(path.read_text(encoding="utf-8"))["features"]["control:arcFind"]
    assert kept["depth"] == 1, "глубина спрятанного поля переписана — потеря отмыта"


def test_a_rebuild_keeps_ai_alive_in_the_record(genome_file):
    path, put = genome_file
    put(**{"ai:services/x.py:ask": {"kind": "ai_call", "dead": False, "task": "'crm'"}})
    dead = _g(**{"ai:services/x.py:ask": {"kind": "ai_call", "dead": True, "why": "local_only",
                                          "task": "'crm'"}})
    fg.write(dead, depths={}, today="2026-12-28")
    kept = json.loads(path.read_text(encoding="utf-8"))["features"]["ai:services/x.py:ask"]
    assert kept["dead"] is False


def test_the_owner_can_accept_a_change_once_and_it_is_logged(genome_file):
    path, put = genome_file
    put(**{"control:arcFind": {"kind": "control", "title": "Поиск по архиву", "depth": 1,
                               "accepted": "владелец 28.12: поиск теперь в карточке архива"}})
    deeper = _g(**{"control:arcFind": {"kind": "control", "title": "Поиск по архиву", "depth": 4}})
    fg.write(deeper, depths={}, today="2026-12-28")
    g = json.loads(path.read_text(encoding="utf-8"))
    assert g["features"]["control:arcFind"]["depth"] == 4
    assert "accepted" not in g["features"]["control:arcFind"], "разрешение разовое"
    assert g["accepted_log"][0]["fid"] == "control:arcFind"
    assert "владелец" in g["accepted_log"][0]["why"]


def test_a_short_acceptance_is_not_an_acceptance(genome_file):
    path, put = genome_file
    put(**{"control:arcFind": {"kind": "control", "title": "Поиск по архиву", "depth": 1,
                               "accepted": "ок"}})
    deeper = _g(**{"control:arcFind": {"kind": "control", "title": "Поиск по архиву", "depth": 4}})
    fg.write(deeper, depths={}, today="2026-12-28")
    assert json.loads(path.read_text(encoding="utf-8"))["features"]["control:arcFind"]["depth"] == 1


def test_a_field_moved_to_another_file_is_not_a_loss():
    rec = _g(**{"control:arcFind": {"kind": "control", "title": "Поиск", "where": "s-arc", "depth": 2}})
    cur = _g(**{"control:arcFind@js:renderArc": {"kind": "control", "title": "Поиск",
                                                 "where": "js:renderArc", "depth": 2}})
    d = fg.diff(rec, cur, {})
    assert not d["lost"] and not d["buried"], d
    assert d["renamed"] == ["control:arcFind → control:arcFind@js:renderArc"]


def test_a_renamed_field_with_the_same_label_on_the_same_screen_is_not_a_loss():
    rec = _g(**{"control:arcOld": {"kind": "control", "title": "Название архива", "where": "s-arc",
                                   "control": "input", "depth": 1}})
    cur = _g(**{"control:arcNew": {"kind": "control", "title": "Название архива", "where": "s-arc",
                                   "control": "input", "depth": 1}})
    assert fg.diff(rec, cur, {})["lost"] == []


def test_a_moved_field_that_went_deeper_is_still_buried():
    rec = _g(**{"control:arcFind": {"kind": "control", "title": "Поиск", "where": "s-arc", "depth": 1}})
    cur = _g(**{"control:arcFind@js:renderArc": {"kind": "control", "title": "Поиск",
                                                 "where": "js:renderArc", "depth": 4}})
    assert fg.diff(rec, cur, {})["buried"], "перенос не должен прятать закапывание"


def test_an_ambiguous_label_is_not_a_twin():
    rec = _g(**{"control:arcOld": {"kind": "control", "title": "Поиск", "where": "s-arc", "depth": 1}})
    cur = _g(**{"control:a1": {"kind": "control", "title": "Поиск", "where": "s-other", "depth": 1},
                "control:a2": {"kind": "control", "title": "Поиск", "where": "s-third", "depth": 1}})
    assert fg.diff(rec, cur, {})["lost"], "догадка по общей подписи — не перенос"


def test_a_renamed_ai_call_is_not_a_loss_but_a_dead_twin_is():
    rec = _g(**{"ai:services/x.py:suggest": {"kind": "ai_call", "task": "'crm_next'", "dead": False}})
    alive = _g(**{"ai:services/x.py:_suggest": {"kind": "ai_call", "task": "'crm_next'", "dead": False}})
    dead = _g(**{"ai:services/x.py:_suggest": {"kind": "ai_call", "task": "'crm_next'", "dead": True,
                                               "why": "local_only"}})
    assert fg.diff(rec, alive, {})["lost"] == []
    assert fg.diff(rec, dead, {})["lost"], "ИИ выключили под новым именем — это потеря"


def test_the_product_plan_names_losses_first_and_in_plain_words():
    base = _g(**{"tile:Архив": {"kind": "catalogue_tile", "title": "Архив", "where": "Разделы → Продажи",
                                "opener": "openArchiveX", "depth": 1},
                 "ai:services/x.py:ask": {"kind": "ai_call", "dead": False}})
    cur = _g(**{"tile:Витрина": {"kind": "catalogue_tile", "title": "Витрина", "where": "Разделы → Продажи",
                                 "opener": "openShowcaseX", "depth": 1},
                "ai:services/x.py:ask": {"kind": "ai_call", "dead": True, "why": "local_only"}})
    text = fg.plan(base, cur, {})
    assert "Потерь: 2" in text
    assert text.index("Потеряны") < text.index("Новые возможности")
    assert "Архив" in text and "Витрина" in text and "ИИ выключен" in text


def test_the_product_plan_is_quiet_when_nothing_changed():
    g = _g(**{"tile:Архив": {"kind": "catalogue_tile", "title": "Архив", "depth": 1}})
    assert "не изменились" in fg.plan(g, g, {})
