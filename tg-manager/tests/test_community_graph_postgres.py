"""Граф сообщества и подбор возможностей на ЖИВОЙ базе.

Что доказываем:
  1. Профиль /me становится графом: участник, компетенции, компания,
     потребности («Ищу») и услуги («Предлагаю»); повтор не плодит узлов, а
     удалённое из профиля снимается.
  2. Подтверждение владельца не переживает правку: изменённое заявление
     снова «заявлено».
  3. Видимость: узел «только администрации» не виден участнику.
  4. Подбор объясняет причину и для участника не показывает тех, кто не
     открыт к знакомствам.
  5. Взаимодополняющая пара находится; команда под проект собирается из
     ролей, непокрытая роль называется.
  6. Знакомство: один открытый запрос на пару, решает только адресат,
     доставка отмечается до отправки и повтор её не шлёт, итог «сделка»
     ставит связь «сотрудничал».
"""
from __future__ import annotations

from tests.test_community_builder_deploy_postgres import (  # noqa: F401 — фикстуры
    _run, community, pool,
)


class FakeDM:
    def __init__(self):
        self.sent = []

    async def call(self, method, **p):
        self.sent.append((method, p))
        return {"message_id": len(self.sent)}


def _profile(pool, cid, tg, name, text, **extra):
    from services import community_society as soc
    _run(soc.touch_member(pool, cid, tg, username=f"u{tg}", full_name=name, joined=True))
    fields = soc.parse_profile_text(text)
    fields.update(extra)
    return _run(soc.update_profile(pool, cid, tg, fields))


def _graph_people(pool, cid):
    _profile(pool, cid, 1, "Анна", "Специализация: закупка трафика\nКомпания: TrafficLab\n"
                                  "Ищу: разработчика ботов\nПредлагаю: аудит рекламы\nЗнакомства: да")
    _profile(pool, cid, 2, "Борис", "Специализация: разработка ботов, mini apps\nКомпания: BotForge\n"
                                   "Ищу: аудит рекламы\nЗнакомства: да")
    _profile(pool, cid, 3, "Вера", "Специализация: разработка ботов\nЗнакомства: нет")


def test_profile_becomes_graph_and_resync_is_clean(pool, community):
    from services import community_graph as cg
    cid = community["id"]
    _graph_people(pool, cid)
    st = _run(cg.stats(pool, cid))
    assert st["by_kind"]["member"] == 3
    assert st["by_kind"]["need"] == 2 and st["by_kind"]["service"] == 1
    skills = {s["title"].lower() for s in st["top_skills"]}
    assert "разработка ботов" in skills
    before = _run(pool.fetchval("SELECT COUNT(*) FROM cb_entities WHERE community_id=$1", cid))
    _run(cg.sync_community(pool, cid))
    assert _run(pool.fetchval("SELECT COUNT(*) FROM cb_entities WHERE community_id=$1", cid)) == before
    # Анна больше ничего не ищет — потребность уходит в архив, связь снимается.
    _profile(pool, cid, 1, "Анна", "Ищу: -")
    from services import community_society as soc
    _run(soc.update_profile(pool, cid, 1, {"looking_for": ""}))
    act = _run(pool.fetchval("SELECT COUNT(*) FROM cb_entities WHERE community_id=$1 AND kind='need' "
                             "AND owner_tg_user_id=1 AND status='active'", cid))
    assert act == 0


def test_verification_does_not_survive_an_edit_and_visibility_holds(pool, community):
    from services import community_graph as cg
    cid = community["id"]
    _graph_people(pool, cid)
    e = _run(cg.add_entity(pool, cid, kind="asset", title="Канал о трафике 120К", owner_tg_user_id=1,
                           description="120 000 подписчиков", visibility="admins"))
    assert _run(cg.verify_entity(pool, cid, e["id"], verified=True, note="скрин статистики"))
    again = _run(cg.add_entity(pool, cid, kind="asset", title="Канал о трафике 120К", owner_tg_user_id=1,
                               description="120 000 подписчиков", visibility="admins"))
    assert again["provenance"] == "verified", "тот же текст — подтверждение остаётся"
    changed = _run(cg.add_entity(pool, cid, kind="asset", title="Канал о трафике 120К", owner_tg_user_id=1,
                                 description="500 000 подписчиков", visibility="admins"))
    assert changed["provenance"] == "declared", "изменённое заявление не может оставаться подтверждённым"
    assert _run(cg.get_entity(pool, cid, e["id"], viewer="member")) is None
    assert _run(cg.get_entity(pool, cid, e["id"], viewer="owner"))["id"] == e["id"]
    owner_view = _run(cg.search(pool, cid, kinds=["asset"], viewer="owner"))
    member_view = _run(cg.search(pool, cid, kinds=["asset"], viewer="member"))
    assert owner_view["total"] == 1 and member_view["total"] == 0


def test_matching_explains_and_respects_consent(pool, community):
    from services import community_opportunities as opp
    cid = community["id"]
    _graph_people(pool, cid)
    owner_rows = _run(opp.match_needs(pool, cid, viewer="owner"))
    anna = [r for r in owner_rows if r["seeker_id"] == 1]
    assert {r["candidate_id"] for r in anna} == {2, 3}
    assert all("разработ" in r["why"] for r in anna)
    member_rows = _run(opp.match_needs(pool, cid, viewer="member"))
    assert 3 not in {r["candidate_id"] for r in member_rows}, "Вера не открыта к знакомствам"
    pairs = _run(opp.mutual_pairs(pool, cid))
    assert pairs and {pairs[0]["a_id"], pairs[0]["b_id"]} == {1, 2}


def test_team_for_a_project_names_the_gap(pool, community):
    from services import community_graph as cg
    from services import community_opportunities as opp
    cid = community["id"]
    _graph_people(pool, cid)
    p = _run(cg.add_entity(pool, cid, kind="project", title="Сеть каналов с ботом", owner_tg_user_id=1,
                           attrs={"roles": ["разработка ботов", "юрист"]}))
    team = _run(opp.assemble_team(pool, cid, p["id"]))
    assert team["roles"] == 2
    assert [t["role"] for t in team["team"]] == ["разработка ботов"]
    assert team["missing"] == ["юрист"]


def test_intro_lifecycle_is_consent_based_and_idempotent(pool, community):
    from services import community_builder as cb
    from services import community_opportunities as opp
    cid = community["id"]
    _graph_people(pool, cid)
    i = _run(opp.create_intro(pool, cid, from_tg=1, to_tg=2, reason="Нужен бот для сети каналов"))
    try:
        _run(opp.create_intro(pool, cid, from_tg=1, to_tg=2, reason="Нужен бот для сети каналов"))
        raise AssertionError("второй открытый запрос на ту же пару")
    except ValueError:
        pass
    try:
        _run(opp.create_intro(pool, cid, from_tg=1, to_tg=3, reason="Нужен бот для сети каналов"))
        raise AssertionError("Вера не открыта к знакомствам")
    except ValueError:
        pass
    tg = FakeDM()
    com = _run(cb.get_community(pool, community["owner_id"], cid))
    r1 = _run(cb._run_intro(pool, tg, com, i["id"]))
    r2 = _run(cb._run_intro(pool, tg, com, i["id"]))
    assert r1["status"] == "done" and r1["ok"] == 1
    assert r2.get("skipped") == 1 and len(tg.sent) == 1, "повтор операции не шлёт запрос второй раз"
    assert tg.sent[0][1]["chat_id"] == 2
    assert tg.sent[0][1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == f"cbin:ok:{i['id']}:{cid}"
    assert _run(opp.decide_intro(pool, cid, i["id"], by_tg=1, accept=True)) is None, "решает только адресат"
    assert _run(opp.record_outcome(pool, cid, i["id"], outcome="deal")) is None, "итог — только принятому"
    assert _run(opp.decide_intro(pool, cid, i["id"], by_tg=2, accept=True))["status"] == "accepted"
    assert _run(opp.decide_intro(pool, cid, i["id"], by_tg=2, accept=False)) is None
    assert _run(opp.record_outcome(pool, cid, i["id"], outcome="deal", note="бот за 2 недели"))
    n = _run(pool.fetchval("SELECT COUNT(*) FROM cb_edges WHERE community_id=$1 AND rel='collaborated'", cid))
    assert n == 2
    st = _run(opp.outcome_stats(pool, cid))
    assert st["accepted"] == 1 and st["success"] == 1 and st["success_rate"] == 100


def test_emoji_only_name_does_not_break_the_rebuild(pool, community):
    """Имя участника из одних эмодзи раньше обрывало sync_community «Пустое
    название» (прод, 25–27.12.2026); теперь участник становится узлом."""
    from services import community_graph as cg
    cid = community["id"]
    _profile(pool, cid, 77, "🔥🔥", "Специализация: дизайн")
    n = _run(cg.sync_community(pool, cid))
    assert n["members"] >= 1
    title = _run(pool.fetchval(
        "SELECT title FROM cb_entities WHERE community_id=$1 AND kind='member' AND owner_tg_user_id=77",
        cid))
    assert title == "@u77"
