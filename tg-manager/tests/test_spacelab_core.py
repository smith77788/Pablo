"""Проекты пространств: законы модели и смысловые проверки без базы (services/spacelab)."""
from __future__ import annotations

import copy
from datetime import date

import pytest

from services import community_templates as ct
from services.spacelab import advisor, bridge, check, facts, intent, life, review, script, twin, workbench
from services.spacelab import model as md
from services.spacelab import registry as rg

TODAY = date(2026, 12, 24)


def _set(i, f, v):
    return {"op": "set", "id": i, "field": f, "value": v}


def _space(key="marketplace"):
    return bridge.from_config(ct.builtin(key))


def test_registry_is_closed():
    """Каждая обещанная возможность описана, каждую цель роли кто-то может дать."""
    given = {c for f in rg.FUNCS.values() for c in f.gives}
    assert given == set(rg.CAPS)
    assert {c for p in rg.PERSONAS.values() for c in p.goals} <= given
    assert {c for f in rg.FUNCS.values() for c in f.needs} <= given
    # Подпись с двоеточием ломала разбор текста проекта: «Частые сообщения: сколько: 7».
    assert not [f.label for t in rg.TYPES.values() for f in t["fields"] if ":" in f.label]


def test_one_bad_op_cancels_the_whole_set():
    s = _space()
    before = md.digest(s)
    with pytest.raises(md.SpaceError):
        md.apply(s, [_set("group", "title", "Новое"), _set("s:нет", "title", "x")])
    assert md.digest(s) == before


@pytest.mark.parametrize("op", [
    {"op": "del", "id": "guard"}, _set("group", "owner_id", 1), {"op": "add", "id": "s:x", "node": {"type": "tile", "key": "x"}},
    {"op": "add", "id": "S X", "node": {"type": "section", "key": "x"}}, _set("s:offers", "pos", float("nan")),
    _set("s:offers", "func", "unknown"), "мусор", {"op": "exec"}, {"op": "add", "id": "p:x", "node": {"type": "post", "key": "x"}},
])
def test_wrong_ops_are_refused_in_russian(op):
    with pytest.raises(md.SpaceError) as e:
        md.apply(_space(), [op])
    assert any("а" <= c <= "я" for c in str(e.value).lower())


def test_edit_in_text_reaches_every_other_view():
    s = _space()
    text = script.get(s).replace("Предложения [offers]", "Витрина [offers]")
    out = script.put(s, text)
    assert out["nodes"]["s:offers"]["title"] == "Витрина"
    assert out["nodes"]["s:offers"]["color"] == s["nodes"]["s:offers"]["color"], "скрытое поле потеряно"
    assert next(x for x in bridge.to_config(out)["sections"] if x["key"] == "offers")["title"] == "Витрина"
    assert any("Витрина" in f["title"] for f in check.run(md.apply(out, [_set("s:offers", "purpose", ""), _set("s:offers", "description", ""), _set("s:offers", "welcome", "")])))


def test_text_adds_section_and_names_the_bad_line():
    s = _space("blank")
    out = script.put(s, script.get(s).replace("\n== Группа ==", "\nРаздел 🎨 Галерея\n  Зачем раздел: показываем работы\n\n== Группа ==", 1))
    new = [n for i, n in out["nodes"].items() if i not in s["nodes"]]
    assert [(n["title"], n["emoji"], n["purpose"]) for n in new] == [("Галерея", "🎨", "показываем работы")]
    with pytest.raises(md.SpaceError, match="Строка 2"):
        script.put(s, "Название проекта: x\nабракадабра\n")


def test_every_component_has_a_reason_and_bans_hold():
    r = intent.compile_text("Маркетплейс дизайнеров: услуги, заявки. Отзывы и вакансии не нужны. Единороги по пятницам. Соседи помогают друг другу")
    nodes = r["space"]["nodes"].values()
    funcs = {n["func"] for n in nodes if n["type"] == "section"}
    assert {"offers", "requests", "chat"} <= funcs and not funcs & {"reviews", "jobs"}
    assert all(n["why"]["text"] for n in nodes)
    own = next(n for n in nodes if n.get("title") == "Единороги по пятницам")
    assert own["func"] == "topic" and "ваша тема" in own["why"]["text"], "незнакомая тема владельца — раздел, а не отказ"
    assert r["unclear"] == ["Соседи помогают друг другу"], "непонятое обязано вернуться владельцу"
    # Предложениям нужны отзывы, но владелец их запретил: показываем спор, а не добавляем молча.
    assert any("проверить отзывы" in c["title"] for c in r["conflicts"])


def test_same_text_gives_the_same_project():
    t = "Клуб: знакомства, встречи, кейсы, без спама"
    assert intent.compile_text(t) == intent.compile_text(t)


def test_merge_joins_different_fields_and_reports_real_conflicts():
    b = _space()
    o = md.apply(b, [_set("s:offers", "title", "Витрина"), _set("rules", "text", "Мои правила")])
    t = md.apply(b, [_set("s:offers", "purpose", "Товары"), _set("rules", "text", "Их правила")])
    m, conflicts = md.merge(b, o, t)
    assert (m["nodes"]["s:offers"]["title"], m["nodes"]["s:offers"]["purpose"]) == ("Витрина", "Товары")
    assert [c["ref"] for c in conflicts] == ["rules.text"]
    m, conflicts = md.merge(b, o, t, {"rules.text": "theirs"})
    assert not conflicts and m["nodes"]["rules"]["text"] == "Их правила"


def test_delete_against_edit_is_a_question_not_a_loss():
    b = _space("business_club")
    pid, post = next((i, n) for i, n in b["nodes"].items() if n["type"] == "post")
    o = md.apply(b, [_set(pid, "body", "Важная правка")])
    t = md.apply(b, [{"op": "del", "id": post["parent"]}])
    m, conflicts = md.merge(b, o, t)
    assert conflicts and m["nodes"][pid]["body"] == "Важная правка"
    refs = {c["ref"]: "theirs" for c in conflicts}
    gone, left = md.merge(b, o, t, refs)
    assert not left and pid not in gone["nodes"] and post["parent"] not in gone["nodes"]


def test_two_harmless_edits_can_break_the_meaning_together():
    """Поля не пересеклись, а общих чатов стало два — это обязана увидеть проверка."""
    b = md.apply(_space("education"), [_set("s:general", "general", False)])
    o, t = md.apply(b, [_set("s:general", "general", True)]), md.apply(b, [_set("s:questions", "general", True)])
    m, conflicts = md.merge(b, o, t)
    assert not conflicts
    codes = [{f["code"] for f in review.errors(x)} for x in (o, t, m)]
    assert "two_generals" in codes[2] and not (codes[0] | codes[1])


def test_moving_one_section_is_one_edit():
    s = _space("infragram_society")
    cfg = bridge.to_config(s)
    cfg["sections"].insert(0, cfg["sections"].pop())
    assert len(md.diff(s, bridge.from_config(cfg, s))) == 1


def test_pull_keeps_what_the_old_editor_does_not_know():
    f = {"цена": {**facts.clean({"key": "цена", "value": "100"}), "checked_on": TODAY}}
    s = md.apply(_space(), [_set("s:offers", "purpose", "От {{цена}} ₽"), _set("s:offers", "func", "topic")])
    synced = bridge.to_config(s, f)
    live = copy.deepcopy(synced)
    live["sections"][0]["title"] = "Правка в сообществе"
    out = bridge.pull(s, synced, live)
    assert out["nodes"]["s:offers"]["purpose"] == "От {{цена}} ₽", "ссылка на факт заменилась значением"
    assert out["nodes"]["s:offers"]["func"] == "topic"
    assert "Правка в сообществе" in [n.get("title") for n in out["nodes"].values()]


def test_facts_have_four_honest_states():
    s = md.apply(_space(), [_set("rules", "text", "{{цена}} {{срок}} {{адрес}} {{нет}}")])
    mk = lambda k, src, on, days=0, ref="": {**facts.clean({"key": k, "value": "x", "source": src, "ref": ref, "valid_days": days}), "checked_on": on}  # noqa: E731
    f = {"цена": mk("цена", "owner", TODAY), "срок": mk("срок", "owner", date(2026, 1, 1), 30), "адрес": mk("адрес", "guess", TODAY)}
    assert {x["key"]: x["status"] for x in facts.report(s, f, TODAY)} == {
        "цена": "known", "срок": "stale", "адрес": "assumed", "нет": "missing"}
    levels = {x["code"]: x["level"] for x in review.run(s, f, TODAY) if x["code"].startswith("fact_")}
    assert levels == {"fact_missing": "error", "fact_stale": "warn", "fact_assumed": "warn"}
    with pytest.raises(md.SpaceError):
        facts.clean({"key": "цена", "value": "1", "source": "url", "ref": "javascript:alert(1)"})


def test_twin_uses_the_real_stopword_rule():
    s = md.apply(_space(), [_set("guard", "stopwords", ["продам"])])
    run = next(r for r in twin.simulate(s)["runs"] if r["cap"] == "place_offer")
    assert not run["ok"] and "продам" in run["why"]
    f = next(x for x in review.run(s) if x["code"] == "blocked_path")
    assert next(r for r in twin.simulate(md.apply(s, f["fixes"][0]["ops"]))["runs"] if r["cap"] == "place_offer")["ok"]


def test_every_offered_fix_applies_and_advice_never_hurts_people():
    s = md.apply(_space(), [_set("guard", "antispam_links", True), _set("commands", "enabled", False),
                            _set("guard", "captcha_timeout", 3), _set("s:requests", "func", "offers")])
    for f in review.run(s):
        for x in f["fixes"]:
            md.apply(s, x["ops"])
    a = advisor.advise(s)
    assert a["options"]
    for o in a["options"]:
        assert md.digest(md.apply(s, o["ops"])) != md.digest(s)
        assert not [p for p in o["people"] if p["kind"] == "lost" and not p.get("spam")], "совет отнял у роли возможность"
    gone = advisor.advise(s, rejected={o["id"] for o in a["options"]})
    assert not gone["options"], "отклонённый совет вернулся"


def test_advice_takes_nothing_away_on_every_template():
    """В сумме «стало лучше» не оправдывает потерю для одной роли."""
    offered = 0
    for t in ct.builtin_templates():
        base = bridge.from_config(ct.validate_config(ct.builtin(t["key"])))
        for ops in ([], [_set("guard", "antispam_links", True)], [_set("commands", "enabled", False)]):
            for o in advisor.advise(md.apply(base, ops))["options"]:
                offered += 1
                assert not [p for p in o["people"] if p["kind"] == "lost" and not p.get("spam")], (t["key"], o["title"])
    assert offered


def test_joining_sections_keeps_every_material():
    s = _space("business_club")
    secs = [i for i, _ in md.children(s, "section")]
    a, b = [i for i in secs if md.children(s, "post", i)][:2]
    s = md.apply(s, [{"op": "add", "id": "p:dup", "node": md.make_node("post", key=md.children(s, "post", a)[0][1]["key"], parent=b, body="Второй")}])
    before = sorted(n["body"] for n in s["nodes"].values() if n["type"] == "post")
    out = md.apply(s, check.join_ops(s, a, b))
    assert sorted(n["body"] for n in out["nodes"].values() if n["type"] == "post") == before


def test_workbench_takes_only_registered_modules():
    r = workbench.compile_text("Продажи: CRM, Входящие, Взлом Пентагона")
    assert r["unclear"] == ["Взлом Пентагона"]
    tid = next(i for i, n in r["space"]["nodes"].items() if n["type"] == "tile")
    bad = md.apply(r["space"], [_set(tid, "ref", "tile:Нет такого")])
    assert [f["code"] for f in review.errors(bad, known_refs=workbench.refs())] == ["unknown_module"]
    with pytest.raises(md.SpaceError):
        bridge.to_config(r["space"])


@pytest.mark.parametrize("text, want", [
    ("Чат жильцов: объявления, жалобы в управляющую компанию", ["Жалобы в управляющую компанию"]),
    ("Поддержка магазина кофе: заказы, возвраты, новинки, акции", ["Заказы", "Возвраты", "Новинки", "Акции"]),
    ("Сообщество трейдеров: сигналы, обсуждение рынка, обучение новичков", ["Сигналы", "Обсуждение рынка", "Обучение новичков"]),
    ("Команда продукта: баги, идеи, релизы, дежурства", ["Баги", "Релизы", "Дежурства"]),
    ("Игровой клан: рейды, набор, гайды, трансляции", ["Рейды", "Набор", "Гайды", "Трансляции"]),
    ("Клуб мам: барахолка, встречи с детьми, врачи и садики", ["Барахолка", "Встречи с детьми", "Врачи", "Садики"]),
])
def test_owner_topics_keep_owner_words(text, want):
    r = intent.compile_text(text)
    titles = [n["title"] for _, n in md.children(r["space"], "section")]
    assert set(want) <= set(titles), titles
    assert len(titles) == len(set(titles)) and not [f for f in check.run(r["space"], {}, TODAY) if f["level"] == "error"]


@pytest.mark.parametrize("text", ["Биржа: вакансии. Спам и реклама запрещены", "Клуб: идеи, без баги и рейды, модерация строгая",
                                  "Чат: новости, флуд запрещён, фото"])
def test_wishes_and_bans_do_not_become_sections(text):
    titles = " ".join(n["title"].lower() for _, n in md.children(intent.compile_text(text)["space"], "section"))
    assert not any(w in titles for w in ("спам", "реклам", "баги", "модерац", "флуд", "запре")), titles


def test_life_needs_data_before_it_judges():
    s = _space("marketplace")
    threads = {n["key"]: k for k, (_, n) in enumerate(check.live_sections(s))}
    talk = next(n["key"] for _, n in check.live_sections(s) if not n["closed"] and not n["general"])
    assert not life.judge(s, threads, {0: 900}, 3)["findings"], "группе три дня — рано"
    assert not life.judge(s, threads, {0: 9}, 60)["findings"], "девять сообщений — не статистика"
    got = life.judge(s, threads, {threads["general"]: 900}, 60)
    assert [f["nodes"] for f in got["findings"] if f["code"] == "silent"] == [[f"s:{talk}"]]
    for f in got["findings"]:
        for x in f["fixes"]:
            assert not [e for e in check.run(md.apply(s, x["ops"]), {}, TODAY) if e["level"] == "error"]
    assert not [f for f in life.judge(s, threads, {threads["general"]: 90, threads[talk]: 60}, 60)["findings"]]
