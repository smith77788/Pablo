"""Ядро жизненного цикла ресурсов: чистые правила без базы и Telegram."""
from datetime import datetime, timedelta, timezone

import pytest

from services.resource_lifecycle import diagnosis, executor, genome, history, passport, readiness, staging, twin

NOW = datetime(2026, 5, 1, 12, tzinfo=timezone.utc)
OK = {"id": 1, "ok": True, "why": ""}
RUN = {"creator": OK, "backup": None, "content": {"published": 1, "unconfirmed": 0, "approved": 0}}


def fact(value=True, outcome="confirmed", age=timedelta(0), reason=""):
    return {"value": value, "outcome": outcome, "source": "тест", "reason": reason, "at": NOW - age}


def test_each_value_knows_its_layer_and_what_it_hides():
    got = genome.resolve("channel", [("profile", {"topic": "космос", "ai_share": 10}),
                                     ("job", {"public": True}), ("resource", {"ai_share": 0})])
    assert (got["ai_share"]["value"], got["ai_share"]["layer"]) == (0, "resource")
    assert [s["value"] for s in got["ai_share"]["shadowed"]] == [50, 10]
    assert got["topic"]["layer"] == "profile" and got["language"]["layer"] == "default"
    assert "short_info" not in genome.resolve("channel", [("resource", {"short_info": "x"})])


@pytest.mark.parametrize("values,word", [
    ({"username": "1abc"}, "латиница"), ({"public": 1}, "да или нет"), ({"ai_share": True}, "целое"),
    ({"about": "я" * 256}, "255"), ({"activity": "high"}, "не задаётся"), ({"language": "xx"}, "варианта"),
    ({"templates": ["ок", 5]}, "список"), ({"short_info": "x"}, "не применяется"), ({"чужое": 1}, "не задаётся")])
def test_a_wrong_value_is_named_not_replaced(values, word):
    clean, errors = genome.clean(values, layer="resource", kind="channel")
    assert not clean and word in next(iter(errors.values()))


def test_clearing_a_setting_returns_the_inherited_one():
    assert genome.apply({"topic": "а", "ai_share": 5}, {"topic": None}) == {"ai_share": 5}


def test_settings_that_cannot_work_together_are_explained():
    codes = {c["code"] for c in genome.conflicts("channel", {
        "purpose": "community", "username": "space", "public": False, "ai_share": 0, "templates": []})}
    assert codes == {"address_private", "no_content", "no_place_to_talk"}
    assert genome.conflicts("channel", {"purpose": "publish", "ai_share": 50}) == []


def test_the_history_tells_when_a_value_appeared():
    revs = [{"rev": 3, "values": {"topic": "б", "ai_share": 1}, "at": "3", "note": ""},
            {"rev": 2, "values": {"topic": "б"}, "at": "2", "note": "смена темы"},
            {"rev": 1, "values": {"topic": "а"}, "at": "1", "note": ""}]
    assert history.origin(revs, "topic")["rev"] == 2
    assert history.origin(revs, "language") is None
    assert [d["label"] for d in history.diff(revs[2]["values"], revs[0]["values"])] == [
        "Тема", "Доля текстов от ИИ, %"]


@pytest.mark.parametrize("given,state", [
    (None, "planned"), (fact(outcome="attempting"), "planned"),
    (fact(outcome="attempting", age=timedelta(hours=1)), "unknown"), (fact(), "confirmed"),
    (fact(age=timedelta(days=4)), "exists"), (fact(outcome="refused"), "missing"),
    (fact(outcome="unknown"), "unknown"), (fact(outcome="recorded"), "exists")])
def test_every_fact_has_one_honest_state(given, state):
    assert passport.state_of(given, NOW)[0] == state


def test_a_lost_answer_keeps_the_last_confirmed_value():
    after = passport.newer(fact("Космос"), {**fact(None, "unknown"), "at": NOW + timedelta(minutes=1)})
    assert after["value"] == "Космос" and after["outcome"] == "unknown"


def _assess(**facts):
    values = {**genome.defaults("channel"), "public": True}
    base = {"alive": fact(), "control": fact(), "public": fact()}
    return readiness.assess("channel", values, {**base, **facts}, RUN, NOW)


def test_readiness_is_a_conclusion_not_a_score():
    assert _assess()["verdict"] == "ready"
    assert _assess(public=fact(False))["verdict"] == "not_ready"
    assert _assess(public=fact(outcome="unknown"))["verdict"] == "unknown"
    both = _assess(public=fact(False), alive=fact(outcome="unknown"))
    assert both["verdict"] == "not_ready" and both["probes"] == []
    assert _assess(alive=fact(age=timedelta(days=9)))["probes"] == ["card"]


def test_age_and_engagement_are_not_requirements():
    words = " ".join(r["title"] + r["why"] for r in _assess()["requirements"]).lower()
    assert not any(w in words for w in ("возраст", "просмотр", "реакц", "подписчик"))


def test_a_dead_account_hides_its_consequences():
    dead = {**RUN, "creator": {"id": 7, "ok": False, "why": "аккаунт #7 отключён"}}
    got = readiness.assess("channel", {**genome.defaults("channel"), "public": True}, {}, dead, NOW)
    assert [p["cause"] for p in diagnosis.problems(got)] == ["account:7"]


def test_the_only_executor_is_reported_as_a_single_point():
    one = {"key": "farm:1", "kind": "channel", "runtime": RUN}
    two = {"key": "farm:2", "kind": "channel", "runtime": {**RUN, "backup": {"id": 2, "ok": True, "why": ""}}}
    assert diagnosis.single_points([one, two]) == [{"account": 1, "resources": ["farm:1"]}]


# Пост фермы — до 50 символов (слово владельца 29.12.2026): черновик с утверждением тоже короткий.
TEXT = "По данным клуба, 70% берут сложный телескоп."
VALUES = {"purpose": "publish", "topic": "космос", "language": "ru"}


def test_a_claim_needs_a_source_before_approval():
    got = staging.review(TEXT, VALUES, {}, [])
    assert [c["kinds"] for c in got["claims"]] == [["доля", "ссылка на источник"]] and not got["can_approve"]
    proofs = {got["claims"][0]["id"]: "https://example.org/survey"}
    assert staging.review(TEXT, VALUES, proofs, [])["can_approve"]
    # Утверждение переписали — прежний источник к нему больше не относится.
    assert not staging.review(TEXT.replace("70", "90"), VALUES, proofs, [])["can_approve"]


@pytest.mark.parametrize("text,code", [("", "empty"), ("а" * 4097, "long"), ("а" * 51, "long"),
                                       ("{Привет|Здравствуйте}, друзья", "spin")])
def test_a_text_telegram_or_a_reader_cannot_take_is_blocked(text, code):
    assert code in {i["code"] for i in staging.review(text, VALUES, {}, [])["issues"] if i["blocking"]}


def test_a_repeated_opening_is_blocked():
    text = "Как выбрать первый телескоп и не пожалеть о покупке: разбираем по шагам вместе с наблюдателями клуба."
    assert "repeat" in {i["code"] for i in staging.review(text, VALUES, {}, [text[:160]])["issues"]}


def test_only_an_answer_becomes_a_fact():
    assert executor.card_facts({"outcome": "flood", "seconds": 5}) == []
    facts = {f["field"]: f["value"] for f in executor.card_facts(
        {"outcome": "ok", "creator": False, "admin": True, "title": "Космос", "about": None, "username": ""})}
    assert facts == {"alive": True, "control": True, "title": "Космос", "username": "", "public": False}
    assert executor.card_facts({"outcome": "not_found"})[0]["outcome"] == "refused"
    assert [executor.outcome_of(e) for e in ("", "TimeoutError", "USERNAME_OCCUPIED")] == [
        "confirmed", "unknown", "refused"]


def test_the_twin_uses_the_product_rules_and_shows_what_a_backup_buys():
    got = twin.compare("channel", [{"name": "А", "values": {"public": True}},
                                   {"name": "Б", "values": {"public": True, "backup_admin": True, "templates": ["т"]}}],
                       list(twin.FAULTS))
    a, b = got["variants"]
    cell = {(v["name"], c["fault"]): c["verdict"] for v in got["variants"] for c in v["cells"]}
    assert cell["А", "none"] == cell["Б", "none"] == "ready"
    assert cell["А", "creator_lost"] == "not_ready" and cell["Б", "creator_lost"] == "ready"
    assert cell["Б", "answer_lost"] == cell["Б", "restart"] == "unknown"
    assert b["survives"] > a["survives"] and got == twin.compare(
        "channel", [{"name": "А", "values": {"public": True}},
                    {"name": "Б", "values": {"public": True, "backup_admin": True, "templates": ["т"]}}],
        list(twin.FAULTS))
