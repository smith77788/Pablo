"""Чистое ядро geo_os: наследование, состояния, план, разведка, советы, сценарии."""
from __future__ import annotations

import copy

import pytest

from services.geo_os import compiler, copilot, model, resilience, scout, simulator, twin
from tests.geo_os_data import account, binding, facts, raw_design

MOSCOW, CHAT = "res:ru:moscow/news", "res:ru:moscow/chat"


def design(**extra) -> dict:
    return model.normalize(raw_design(**extra))


def change(plan: dict, address: str) -> dict:
    return next(c for c in plan["changes"] if c["address"] == address)


def codes(plan: dict, address: str) -> set:
    return {x["code"] for x in change(plan, address)["conflicts"]}


# ── проект ──────────────────────────────────────────────────────────────────

def test_the_most_specific_layer_wins_and_is_named():
    d = design(overrides={
        "country:ru": {"settings": {"name": "Страна"}},
        "country:ru#news": {"settings": {"name": "Страна-новости"}},
        "region:ru/Тверская область": {"settings": {"name": "Регион"}},
        MOSCOW: {"settings": {"name": "Свой"}},
    })
    by = {r.address: r for r in model.expand(d)}
    assert (by[MOSCOW].name, by[MOSCOW].origin["name"]) == ("Свой", MOSCOW)
    assert (by[CHAT].name, by[CHAT].origin["name"]) == ("Страна", "country:ru")
    assert by["res:ru:tver/news"].origin["name"] == "region:ru/Тверская область"
    assert by["res:de:berlin/news"].name == "Новости Берлин"
    assert by[MOSCOW].origin["timezone"] == "catalog"


def test_an_excluded_country_can_keep_one_resource():
    d = design(overrides={"country:ru": {"skip": True}, MOSCOW: {"skip": False}})
    assert {r.address for r in model.expand(d)} == {MOSCOW, "res:de:berlin/news", "res:de:berlin/chat"}


@pytest.mark.parametrize("bad", [
    {"defaults": {"colour": "red"}},
    {"defaults": {"role": "ghost"}},
    {"defaults": {"right": "god"}},
    {"laws": {"max_share": 101}},
    {"laws": {"max_share": True}},
    {"components": [{"key": "a", "kind": "channel", "needs": ["b"]}, {"key": "b", "kind": "group", "needs": ["a"]}]},
    {"components": [{"key": "a", "kind": "site"}]},
    {"places": "нет"},
    {"roles": [{"key": "main", "accounts": ["1; DROP"]}]},
])
def test_a_wrong_design_is_refused_with_a_reason(bad):
    with pytest.raises(model.DesignError) as err:
        design(**bad)
    assert str(err.value)


def test_removing_a_city_takes_its_exceptions_with_it():
    raw = raw_design(overrides={MOSCOW: {"settings": {"name": "Свой"}}})
    raw["places"] = raw["places"][1:]
    assert model.normalize(raw)["overrides"] == {}


def test_saving_order_does_not_change_the_fingerprint():
    raw = raw_design()
    turned = {**raw, "places": raw["places"][::-1]}
    assert model.digest(model.normalize(raw)) == model.digest(model.normalize(turned))
    assert model.normalize(design()) == design()


# ── модель ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize(("bound", "state", "stage"), [
    (None, "planned", "intent"),
    (binding(), "confirmed", "actual"),
    (binding(seen="2026-11-01T00:00:00+00:00"), "exists", "stale"),
    (binding(seen=None), "exists", "unchecked"),
    (binding(doubt="не нашли"), "exists", "doubt"),
    (binding(blocked=True), "missing", "blocked"),
    (binding(result=None), "unknown", "unproven"),
    (binding("running", result=None), "unknown", "interrupted"),
    (binding("running", result=None, in_flight=True), "planned", "running"),
    (binding("pending", result=None, in_flight=True), "planned", "queued"),
    (binding("pending", result=None), "planned", "stopped"),
    (binding("failed", result=None, error="CHANNELS_TOO_MUCH"), "missing", "refused"),
    (binding("failed", result=None, error="Connection timed out"), "unknown", "ambiguous"),
    # Id объекта есть, а в каталоге пусто: это не «создано» и не «пропало».
    ({**binding(), "object": None}, "unknown", "unlisted"),
    ({**binding(), "object": None, "removed": {"reason": "gone", "at": None}}, "missing", "lost"),
    ({**binding(), "object": None, "removed": {"reason": "owner", "at": None}}, "unknown", "unlisted"),
])
def test_every_state_comes_from_evidence(bound, state, stage):
    seen = twin.observe(bound, facts()["observed_at"], 14)
    assert (seen["state"], seen["stage"]) == (state, stage)
    assert seen["reason"] and seen["source"]


def test_the_graph_counts_every_level_and_keeps_orphans():
    d, f = design(), facts(bindings={MOSCOW: binding(), "res:gone/news": binding()})
    t = twin.build(d, f)
    nodes = {n["address"]: n for n in t["nodes"]}
    assert t["total"] == 6 and sum(t["counts"].values()) == 6
    assert nodes["country:ru"]["counts"]["confirmed"] == 1 and nodes["country:ru"]["counts"]["planned"] == 3
    assert nodes["city:de:berlin"]["parent"] == "region:de/Berlin"
    assert [o["address"] for o in t["orphans"]] == ["res:gone/news"]


# ── план ────────────────────────────────────────────────────────────────────

def test_the_plan_orders_dependencies_and_spreads_accounts():
    plan = compiler.compile_plan(design(), facts())
    assert plan["counts"] == {"ready": 3, "waits": 3, "blocked": 0, "manual": 0}
    assert change(plan, CHAT)["readiness"] == "waits"
    assert change(plan, "res:de:berlin/news")["account"] == 3          # своя страна
    assert plan["load"] == {"1": 2, "2": 2, "3": 2}
    after = compiler.compile_plan(design(), facts(bindings={MOSCOW: binding()}))
    assert change(after, CHAT)["readiness"] == "ready" and after["kept"] == 1


def test_the_plan_is_reproducible_and_any_change_breaks_the_approval():
    d, f = design(), facts()
    first = compiler.compile_plan(d, f)
    later = facts(observed_at="2026-12-24T09:00:00+00:00")
    assert compiler.compile_plan(copy.deepcopy(d), later)["digest"] == first["digest"]
    assert compiler.compile_plan(design(defaults={"name": "Иное {{CITY_NAME}}", "role": "main"}), f)["digest"] != first["digest"]
    sick = facts(accounts={**f["accounts"], "2": account("RU", usable=False)})
    assert compiler.compile_plan(d, sick)["digest"] != first["digest"]
    assert compiler.compile_plan(d, facts(taken={"geo_news_tver": {"title": "Чужой", "address": None}}))["digest"] != first["digest"]


def test_conflicts_stop_only_what_they_touch():
    d = design(overrides={MOSCOW: {"settings": {"username": "geo_same_name", "timezone": "Mars/Base"}},
                          "res:ru:tver/news": {"settings": {"username": "geo_same_name", "name": ""}}})
    plan = compiler.compile_plan(d, facts())
    assert codes(plan, MOSCOW) == {"username_duplicate", "timezone_unknown"}
    assert codes(plan, "res:ru:tver/news") == {"username_duplicate", "name_empty"}
    assert change(plan, "res:de:berlin/news")["readiness"] == "ready" and plan["can_approve"]


def test_unknown_and_lost_objects_are_never_recreated():
    for bound in (binding("running", result=None), binding(blocked=True), {**binding(), "object": None}):
        row = change(compiler.compile_plan(design(), facts(bindings={MOSCOW: bound})), MOSCOW)
        assert (row["action"], row["readiness"]) == ("verify", "manual")


def test_a_refused_creation_returns_to_the_plan_with_its_reason():
    row = change(compiler.compile_plan(design(), facts(bindings={
        MOSCOW: binding("failed", result=None, error="CHANNELS_TOO_MUCH")})), MOSCOW)
    assert row["readiness"] == "ready" and "CHANNELS_TOO_MUCH" in row["reason"]


def test_drift_is_shown_field_by_field():
    row = change(compiler.compile_plan(design(), facts(bindings={
        MOSCOW: binding(title="Переименован")})), MOSCOW)
    assert row["action"] == "update" and row["readiness"] == "ready" and row["reversible"]
    assert row["fields"] == [{"field": "name", "label": "Название", "want": "Новости Москва", "have": "Переименован"}]
    assert row["edit"] == {"have": {"title": "Переименован"}, "want": {"title": "Новости Москва"}}


def test_an_edit_waits_for_its_owner_and_never_hides_its_price():
    def row(f, **extra):
        return change(compiler.compile_plan(design(**extra), f), MOSCOW)

    other = {MOSCOW: binding(username="old_moscow")}
    moved = row(facts(bindings=other))
    assert not moved["reversible"] and "@old_moscow" in moved["consequence"]
    assert row(facts(bindings=other, syncing={MOSCOW: 77}))["readiness"] == "waits"
    sick = facts(bindings=other, accounts={**facts()["accounts"], "1": account("RU", usable=False)})
    assert {c["code"] for c in row(sick)["conflicts"]} == {"editor_unavailable"}
    assert {c["code"] for c in row(facts(bindings={MOSCOW: binding(username="x", right="none")}))["conflicts"]} == {"editor_rights"}
    taken = facts(bindings=other, taken={"geo_news_moskva": {"title": "Чужой", "address": None}})
    assert {c["code"] for c in row(taken)["conflicts"]} == {"username_taken"}
    # Права и боты продукт не меняет: такая строка остаётся за владельцем.
    d = {"defaults": {"name": "Новости {{CITY_NAME}}", "role": "main", "right": "admin"}}
    assert row(facts(bindings={MOSCOW: binding(username="geo_news_moskva", right="none")}), **d)["readiness"] == "manual"


def test_a_broken_law_stops_new_resources_but_not_a_rename():
    plan = compiler.compile_plan(design(laws={"min_accounts": 9}), facts(bindings={MOSCOW: binding(title="Иное")}))
    assert plan["violations"] and plan["edits"] == 1 and not plan["can_approve"]
    assert [c["address"] for c in compiler.ready_changes(plan, action="update")] == [MOSCOW]


@pytest.mark.parametrize(("now", "drift"), [
    ({"title": "Было", "about": "", "username": "Old"}, []),       # то, что видел владелец
    ({"title": "Станет", "about": "", "username": "old"}, []),     # уже изменено прошлым прогоном
    ({"title": "Чужая правка", "about": "", "username": "old"}, ["title"]),
])
def test_a_foreign_edit_is_never_overwritten(now, drift):
    from services.channel_settings import card_drift

    assert card_drift(now, {"title": "Было", "username": "old"}, {"title": "Станет", "username": "new"}) == drift


def test_a_law_blocks_the_whole_plan():
    plan = compiler.compile_plan(design(laws={"max_per_account": 1, "min_accounts": 4}), facts())
    assert {v["code"] for v in plan["violations"]} == {"law_max_per_account", "law_min_accounts"}
    assert plan["counts"]["ready"] and not plan["can_approve"]


# ── собственные механизмы ───────────────────────────────────────────────────

def test_the_scout_covers_every_risk_with_fewer_objects():
    changes = compiler.ready_changes(compiler.compile_plan(design(), facts()))
    many = [{**c, "address": f"{c['address']}/{i}"} for i in range(10) for c in changes]
    got = scout.pick(many)
    chosen = [c for c in many if c["address"] in got["addresses"]]
    every = set().union(*map(scout.risks, many))
    assert set().union(*map(scout.risks, chosen)) == every
    assert got["size"] <= 3 < got["of"] == 30
    assert got["naive_covers"] < got["risks"]            # первые N строк покрыли бы меньше


def test_blast_radius_sees_a_shared_proxy():
    accounts = {"1": account("RU", proxy=4), "2": account("RU", proxy=4), "3": account("DE")}
    f = facts(accounts=accounts)
    worst = resilience.blast(design(), f, compiler.compile_plan(design(), f))["worst"]
    assert (worst["kind"], worst["lost"], worst["accounts"]) == ("proxy", 4, 2)
    assert worst["countries_lost"] == ["ru"]


def test_rebalance_shrinks_the_worst_loss_and_leaves_real_objects_alone():
    accounts = {"1": account("RU"), "2": account("DE"), "3": account("FR")}
    f = facts(accounts=accounts, bindings={MOSCOW: binding()})
    d = design()
    plan = compiler.compile_plan(d, f)
    better = resilience.rebalance(d, f, plan)
    assert (better["before"], better["after"]) == (4, 2)
    assert MOSCOW not in better["design"]["overrides"]
    assert max(compiler.compile_plan(better["design"], f)["load"].values()) == 2


def test_every_advice_is_proven_by_recompiling():
    d = design(components=[{"key": "news", "kind": "channel", "settings": {"username": "geo_one_name"}},
                           {"key": "info", "kind": "channel", "settings": {"username": "geo_info_{{CITY_SLUG}}"}}],
               laws={"max_per_account": 1})
    f = facts()
    before = compiler.compile_plan(d, f)["problems"]
    advice = copilot.advise(d, f)
    fixes = [x for finding in advice["findings"] for x in finding["fixes"]]
    assert fixes
    for fix in fixes:
        assert compiler.compile_plan(fix["design"], f)["problems"] < before
    law = next(x for x in advice["findings"] if x["code"] == "law_max_per_account")
    assert law["fixes"][-1]["weakens"]


def test_the_assistant_cannot_cite_what_does_not_exist():
    got = copilot.parse_answer('Вот: {"answer":"Проверьте Москву","refs":["%s","res:выдумка"]}' % MOSCOW, {MOSCOW})
    assert got == {"answer": "Проверьте Москву", "refs": [MOSCOW], "dropped_refs": 1}
    assert copilot.parse_answer("просто текст", set())["answer"] == "просто текст"


# ── сценарии ────────────────────────────────────────────────────────────────

def test_all_scenarios_hold_on_a_healthy_project_and_touch_nothing():
    d, f = design(), facts()
    kept = copy.deepcopy((d, f))
    results = simulator.run_all(d, f)
    assert [r["scenario"] for r in results] == list(simulator.SCENARIOS)
    assert all(r["ok"] for r in results), [(r["title"], r["checks"]) for r in results if not r["ok"]]
    assert (d, f) == kept


def test_the_simulator_catches_a_compiler_that_repeats_unknown_outcomes(monkeypatch):
    """Обратный контроль: сломанное правило обязано покраснить сценарий."""
    real = twin.observe

    def careless(bound, *args):
        seen = real(bound, *args)
        return {**seen, "state": "planned", "stage": "stopped"} if seen["stage"] == "interrupted" else seen

    monkeypatch.setattr(twin, "observe", careless)
    result = simulator.run(design(), facts(), "failure")
    assert not result["ok"]
    assert not next(c for c in result["checks"] if "дважды" in c["title"])["ok"]


def test_the_simulator_reports_a_single_point_of_failure():
    d = design(roles=[{"key": "main", "accounts": [1]}])
    result = simulator.run(d, facts(), "account_loss")
    assert not result["ok"] and any("100%" in c["detail"] for c in result["checks"])


def test_versions_are_compared_by_resources():
    old, new = design(), design(overrides={MOSCOW: {"settings": {"name": "Столица"}}, "city:ru:tver": {"skip": True}})
    got = model.diff(old, new)
    assert [r["address"] for r in got["removed"]] == ["res:ru:tver/news", "res:ru:tver/chat"]
    assert got["changed"][0]["fields"] == [{"field": "Название", "was": "Новости Москва", "now": "Столица"}]


def test_one_shared_username_is_untangled_in_two_taps():
    """Один адрес на все компоненты: каждый совет обязан продвигать к решению, а не к тупику."""
    raw = raw_design()
    for component in raw["components"]:
        component["settings"]["username"] = "geo_one_name"
    d, f = model.normalize(raw), facts()
    for _ in range(2):
        d = min((x for finding in copilot.advise(d, f)["findings"] for x in finding["fixes"]),
                key=lambda x: x["after"])["design"]
    assert compiler.compile_plan(d, f)["problems"] == 0
