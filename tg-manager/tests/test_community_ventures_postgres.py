"""Venture Engine на ЖИВОЙ базе.

Доказываем:
  1. Проект заводит только участник; роли становятся потребностями проекта
     в графе; лимит открытых проектов на автора.
  2. Заявка: не в свой проект, не на занятую роль, одна живая на роль.
  3. Роль занимает ровно один человек: второй «взять» на ту же роль не
     проходит, остальные живые заявки отклоняются; решает только автор;
     принятый получает связь «участвует» в графе.
  4. Веха закрывается только с подтверждением и один раз; лента пишет этапы.
  5. Подбор кандидатов: по навыкам из графа, другим участникам — только
     открытые к знакомствам.
"""
from __future__ import annotations

import pytest

from tests.test_community_builder_deploy_postgres import (  # noqa: F401 — фикстуры
    _run, community, pool,
)

LEAD, ANNA, BORIS, STRANGER = 801, 802, 803, 899


def _setup(pool, cid):
    from services import community_society as soc
    for tg, name in ((LEAD, "Лида"), (ANNA, "Анна"), (BORIS, "Борис")):
        _run(soc.touch_member(pool, cid, tg, username=f"u{tg}", full_name=name, joined=True))
    _run(soc.update_profile(pool, cid, ANNA, {"specialization": "дизайнер интерфейсов", "open_to_intro": True}))
    _run(soc.update_profile(pool, cid, BORIS, {"specialization": "дизайнер логотипов", "open_to_intro": False}))


def test_create_apply_decide_once(pool, community):
    from services import community_ventures as cv
    cid = community["id"]
    _setup(pool, cid)
    with pytest.raises(ValueError, match="только участник"):
        _run(cv.create_venture(pool, cid, lead_tg=STRANGER, title="Чужой"))
    v = _run(cv.create_venture(pool, cid, lead_tg=LEAD, title="Бот для записи", problem="салоны теряют клиентов",
                               roles=["дизайнер", "разработчик"]))
    assert [r["title"] for r in v["roles"]] == ["дизайнер", "разработчик"] and v["entity_id"]
    needs = _run(pool.fetchval("SELECT COUNT(*) FROM cb_edges WHERE src_id=$1 AND rel='needs'", v["entity_id"]))
    assert needs == 2
    with pytest.raises(ValueError, match="ваш проект"):
        _run(cv.apply(pool, cid, v["id"], tg_user_id=LEAD, role_title="дизайнер"))
    with pytest.raises(ValueError, match="Открыты"):
        _run(cv.apply(pool, cid, v["id"], tg_user_id=ANNA, role_title="юрист"))
    a1 = _run(cv.apply(pool, cid, v["id"], tg_user_id=ANNA, role_title="диз", note="делала интерфейсы"))
    with pytest.raises(ValueError, match="уже подали"):
        _run(cv.apply(pool, cid, v["id"], tg_user_id=ANNA, role_title="дизайнер"))
    a2 = _run(cv.apply(pool, cid, v["id"], tg_user_id=BORIS, role_title="дизайнер"))
    assert _run(cv.decide(pool, a1["id"], accept=True, by_tg=ANNA)) is None, "решает только автор"
    assert _run(cv.decide(pool, a1["id"], accept=True, community_id=cid + 999)) is None
    r = _run(cv.decide(pool, a1["id"], accept=True, by_tg=LEAD))
    assert r["status"] == "accepted"
    assert _run(cv.decide(pool, a2["id"], accept=True, by_tg=LEAD)) is None, "роль уже занята"
    assert _run(cv.decide(pool, a1["id"], accept=False, by_tg=LEAD)) is None, "повтор решения не проходит"
    full = _run(cv.get_venture(pool, cid, v["id"]))
    role = next(x for x in full["roles"] if x["title"] == "дизайнер")
    assert role["status"] == "filled" and role["filled_by_tg"] == ANNA
    st = {a["tg_user_id"]: a["status"] for a in full["applications"]}
    assert st == {ANNA: "accepted", BORIS: "declined"}
    assert _run(pool.fetchval(
        """SELECT COUNT(*) FROM cb_edges x JOIN cb_entities m ON m.id=x.src_id
           WHERE x.dst_id=$1 AND x.rel='participates' AND m.owner_tg_user_id=$2""", v["entity_id"], ANNA)) == 1
    with pytest.raises(ValueError, match="Открыты"):
        _run(cv.apply(pool, cid, v["id"], tg_user_id=BORIS, role_title="дизайнер"))
    for i in range(2):
        _run(cv.create_venture(pool, cid, lead_tg=LEAD, title=f"Ещё {i}"))
    with pytest.raises(ValueError, match="открытых проекта"):
        _run(cv.create_venture(pool, cid, lead_tg=LEAD, title="Четвёртый"))


def test_milestones_stage_feed_and_candidates(pool, community):
    from services import community_graph as cg
    from services import community_ventures as cv
    cid = community["id"]
    _setup(pool, cid)
    _run(cg.sync_community(pool, cid))
    v = _run(cv.create_venture(pool, cid, lead_tg=LEAD, title="Лендинг", roles=["дизайнер"]))
    owner_view = _run(cv.suggest_candidates(pool, cid, v["id"], viewer="owner"))
    member_view = _run(cv.suggest_candidates(pool, cid, v["id"], viewer="member"))
    assert {c["tg_user_id"] for c in owner_view} == {ANNA, BORIS}
    assert {c["tg_user_id"] for c in member_view} == {ANNA}, "закрытый к знакомствам не предлагается участникам"
    assert all(c["why"] for c in owner_view)
    assert _run(cv.add_milestone(pool, cid, v["id"], "Макет", actor_tg=ANNA)) is None, "не автор"
    ms = _run(cv.add_milestone(pool, cid, v["id"], "Макет", actor_tg=LEAD))
    with pytest.raises(ValueError, match="что именно сделано"):
        _run(cv.complete_milestone(pool, cid, ms["id"], evidence="ок", actor_tg=LEAD))
    assert _run(cv.complete_milestone(pool, cid, ms["id"], evidence="figma.com/file/x — 5 экранов", actor_tg=LEAD))
    assert _run(cv.complete_milestone(pool, cid, ms["id"], evidence="второй раз", actor_tg=LEAD)) is None
    _run(cv.set_stage(pool, cid, v["id"], "mvp"))
    got = _run(cv.get_venture(pool, cid, v["id"]))
    assert got["stage"] == "mvp" and got["progress"] == {"done": 1, "total": 1}
    assert [e["kind"] for e in got["events"]][:3] == ["stage", "milestone", "created"]
    lst = _run(cv.list_ventures(pool, cid, stage="active", viewer="member"))
    assert lst["total"] >= 1 and lst["items"][0]["ms_done"] == 1
    a = _run(cv.apply(pool, cid, v["id"], tg_user_id=ANNA, role_title="дизайнер"))
    _run(cv.set_stage(pool, cid, v["id"], "closed"))
    assert _run(pool.fetchval("SELECT status FROM cb_venture_applications WHERE id=$1", a["id"])) == "declined"
