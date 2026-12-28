"""Ядро сообщества на ЖИВОЙ базе; Telegram подменён, наш код настоящий.

Доказываем: последнее место не продаётся дважды; повтор списания не продлевает
второй раз; чужой не платит по чужому счёту; исключают только не продливших и
после двух напоминаний; бывшие возвращаются, посторонние — нет; статусы
выдаются за вклад, а метки ставятся один раз.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.test_community_builder_deploy_postgres import (  # noqa: F401 — фикстуры
    CHAT, OWNER, _hooks, _run, community, pool,
)

BOT = 5550001


@pytest.fixture(autouse=True)
def _stars_on(monkeypatch):
    """Эти наборы проверяют поток оплаты звёздами: он сохранён за рубильником
    services/stars_payments (по умолчанию выключен). USDT — в
    tests/test_usdt_checkout_postgres.py."""
    monkeypatch.setenv("STARS_PAYMENTS_ENABLED", "1")


class FakeTg:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.errors: dict[str, str] = {}

    async def call(self, method, **p):
        from services.community_builder import TgError
        self.calls.append((method, p))
        if method in self.errors:
            raise TgError(self.errors[method])
        if method == "getChatMember":
            return {"can_invite_users": True, "can_restrict_members": True, "can_manage_tags": True}
        if method == "createChatInviteLink":
            return {"invite_link": "https://t.me/+gate"}
        if method == "getChat":
            return {"permissions": {"can_send_messages": True, "can_edit_tag": True}}
        return True

    def of(self, method):
        return [p for m, p in self.calls if m == method]


async def _invoice_call(method, **p):
    assert method == "createInvoiceLink" and p["currency"] == "XTR"
    return {"ok": True, "result": "https://t.me/$" + p["payload"]}


@pytest.fixture
def core(pool, community):  # noqa: F811
    from services import community_core as c
    cid = community["id"]
    _run(pool.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT))
    _run(pool.execute("INSERT INTO managed_bots(token, bot_id, username, added_by) VALUES('t:core',$1,'shop',$2)",
                      BOT, OWNER))
    _run(c.save_settings(pool, OWNER, cid, {"founder_limit": 2, "join_stars": 1000, "renew_stars": 800,
                                            "autonomy": "review", "auto_remove": False,
                                            "bot_id": BOT}))
    tg = FakeTg()
    _run(c.enable(pool, tg, community, 1))
    yield cid, tg
    _run(pool.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT))


def _s(pool, cid):  # noqa: F811
    from services import community_core as c
    return _run(c.get_settings(pool, cid))


def _bill(pool, cid, tg, **kw):  # noqa: F811
    from services import community_core as c
    return _run(c.open_invoice(pool, None, _s(pool, cid), tg, "Клуб", call=_invoice_call, **kw))


def _pcq(inv, frm, amount=None):
    return {"invoice_payload": f"cbcore:{inv['id']}", "from": {"id": frm}, "currency": "XTR",
            "total_amount": amount or inv["stars"]}


def _pay(pool, inv, tg, charge):  # noqa: F811
    from services import community_core as c
    return _run(c.on_payment(pool, BOT, {"invoice_payload": f"cbcore:{inv['id']}", "total_amount": inv["stars"],
                                         "telegram_payment_charge_id": charge}, tg))


def _member(pool, cid, tg, name="Участник", **kw):  # noqa: F811
    from services import community_society as soc
    _run(soc.touch_member(pool, cid, tg, username=f"u{tg}", full_name=name, **kw))


def test_enable_closes_self_made_tags(pool, core):  # noqa: F811
    cid, tg = core
    assert tg.of("createChatInviteLink")[0]["creates_join_request"] is True
    assert tg.of("setChatPermissions")[0]["permissions"] == {"can_send_messages": True, "can_edit_tag": False}
    assert _s(pool, cid)["gate_link"] == "https://t.me/+gate"


def test_first_enable_seats_who_is_already_here(pool, community):  # noqa: F811
    from services import community_core as c
    cid = community["id"]
    _member(pool, cid, 11, joined=True)
    s = _s(pool, cid)
    assert s["autonomy"] == "auto" and s["auto_remove"], "по умолчанию движок работает сам"
    _run(c.enable(pool, FakeTg(), community, 1))
    assert _run(c.standing(pool, _s(pool, cid), 11))["seat_no"] == 1
    _member(pool, cid, 12, joined=True)
    _run(c.disable(pool, cid))
    _run(c.enable(pool, FakeTg(), community, 1))
    assert _run(c.standing(pool, _s(pool, cid), 12))["seat_no"] is None, "повторное включение места не раздаёт"


def test_enable_names_missing_right(pool, community):  # noqa: F811
    from services import community_core as c

    class NoTags(FakeTg):
        async def call(self, method, **p):
            return {"can_invite_users": True, "can_restrict_members": True} if method == "getChatMember" \
                else await super().call(method, **p)
    with pytest.raises(ValueError, match="Метки участников"):
        _run(c.enable(pool, NoTags(), community, 1))


def test_last_seat_is_held_while_paying(pool, core):  # noqa: F811
    from services import community_core as c
    cid, _ = core
    assert _run(c.grant_seat(pool, cid, 1)) == 1
    a = _bill(pool, cid, 2)
    assert a["kind"] == "founder" and _bill(pool, cid, 2)["id"] == a["id"], "повтор не плодит счета"
    b = _bill(pool, cid, 3)
    assert b["kind"] == "join", "последнее место держится за вторым"
    assert _run(c.grant_seat(pool, cid, 4)) is None
    # Держать место вечно нельзя: истёк счёт — место ушло, старый счёт не оплатить.
    _run(pool.execute("UPDATE cb_core_invoices SET hold_until=now()-interval '1 min' WHERE id=$1", a["id"]))
    assert _run(c.grant_seat(pool, cid, 4)) == 2
    ok, err = _run(c.check_pre_checkout(pool, BOT, _pcq(a, 2)))
    assert not ok and "закончились" in err


def test_parallel_seats_never_exceed_limit(pool, core):  # noqa: F811
    from services import community_core as c
    cid, _ = core

    async def race():
        return await asyncio.gather(*(c.grant_seat(pool, cid, 100 + i) for i in range(8)))
    got = _run(race())
    assert sorted(x for x in got if x) == [1, 2]


def test_precheckout_and_payment_once(pool, core):  # noqa: F811
    from services import community_core as c
    cid, _ = core
    inv = _bill(pool, cid, 7)
    assert _run(c.check_pre_checkout(pool, BOT, _pcq(inv, 7))) == (True, None)
    assert not _run(c.check_pre_checkout(pool, BOT, _pcq(inv, 8)))[0], "чужой счёт не оплатить"
    assert not _run(c.check_pre_checkout(pool, BOT, _pcq(inv, 7, 1)))[0]
    assert not _run(c.check_pre_checkout(pool, BOT + 1, _pcq(inv, 7)))[0]
    assert _pay(pool, inv, 7, "ch1")["seat_no"] == 1
    assert _pay(pool, inv, 7, "ch1") is None, "повтор того же списания"
    assert _run(pool.fetchval("SELECT COUNT(*) FROM cb_core_charges WHERE community_id=$1", cid)) == 1
    assert "уже закрыт" in _run(c.check_pre_checkout(pool, BOT, _pcq(inv, 7)))[1]


def _sold_out(pool, cid):  # noqa: F811
    _run(pool.execute("UPDATE cb_core_settings SET founder_limit=0 WHERE community_id=$1", cid))


def test_join_then_recurring_renewal_extends(pool, core):  # noqa: F811
    from services import community_core as c
    cid, _ = core
    _sold_out(pool, cid)
    first = _pay(pool, _bill(pool, cid, 9), 9, "j1")
    assert first["seat_no"] is None and _run(c.standing(pool, _s(pool, cid), 9))["allowed"]
    renew = _bill(pool, cid, 9)
    assert renew["kind"] == "renew" and renew["stars"] == 800 and renew["subscription"]
    second = _pay(pool, renew, 9, "r1")
    third = _pay(pool, renew, 9, "r2")   # следующее автосписание по тому же счёту
    assert (second["until"] - first["until"]).days == 30 and (third["until"] - second["until"]).days == 30


def _expire(pool, cid, tg, days):  # noqa: F811
    _run(pool.execute("UPDATE cb_core_access SET until=now()-make_interval(days => $3) "
                      "WHERE community_id=$1 AND tg_user_id=$2", cid, tg, days))


def test_removal_only_after_reminder_and_only_payers(pool, core, community):  # noqa: F811
    from services import community_core as c
    cid, tg = core
    _sold_out(pool, cid)
    for u in (20, 21, 22):
        _member(pool, cid, u, joined=True)
    for u in (20, 21):
        _pay(pool, _bill(pool, cid, u), u, f"x{u}")
        _expire(pool, cid, u, 40)
    assert _run(c.expired_members(pool, _s(pool, cid))) == [], "без напоминания не исключают"
    _run(pool.execute("UPDATE cb_core_access SET remind_stage=2 WHERE community_id=$1", cid))
    # 21 держит статус за вклад и от платы освобождён; 22 никогда не платил.
    _run(c.decide_status(pool, cid, 21, "core", "grant"))
    assert [e["tg_user_id"] for e in _run(c.expired_members(pool, _s(pool, cid)))] == [20]
    res = _run(c.run_action(pool, tg, owner_id=OWNER, params={"community_id": cid, "action": "remove"},
                            hooks=_hooks()))
    ban = tg.of("banChatMember")
    assert res["ok"] == 1 and [b["user_id"] for b in ban] == [20] and ban[0]["until_date"], "бан обязан быть срочным"
    # Статус сняли — есть две недели, чтобы оплатить, а не исключение в тот же день.
    _run(c.decide_status(pool, cid, 21, "core", "revoke"))
    assert _run(c.expired_members(pool, _s(pool, cid))) == []
    assert _run(c.standing(pool, _s(pool, cid), 21))["allowed"]


def test_failed_kick_is_not_recorded_as_done(pool, core):  # noqa: F811
    from services import community_core as c
    cid, tg = core
    _sold_out(pool, cid)
    _member(pool, cid, 23, joined=True)
    _pay(pool, _bill(pool, cid, 23), 23, "k1")
    _expire(pool, cid, 23, 40)
    _run(pool.execute("UPDATE cb_core_access SET remind_stage=2 WHERE community_id=$1", cid))
    tg.errors["banChatMember"] = "Bad Request: not enough rights"
    res = _run(c.run_action(pool, tg, owner_id=OWNER, params={"community_id": cid, "action": "remove"},
                            hooks=_hooks()))
    assert res["status"] == "failed" and res["ok"] == 0
    assert _run(pool.fetchval("SELECT removed_at FROM cb_core_access WHERE community_id=$1", cid)) is None


def test_reminders_go_once_per_stage(pool, core, community, monkeypatch):  # noqa: F811
    from services import community_core as c
    cid, tg = core
    _sold_out(pool, cid)
    _member(pool, cid, 30, joined=True)
    _pay(pool, _bill(pool, cid, 30), 30, "m1")
    real = c.open_invoice

    async def fake(pool_, http, s, u, title, **kw):
        return await real(pool_, http, s, u, title, call=_invoice_call, **kw)
    monkeypatch.setattr(c, "open_invoice", fake)

    async def no_token(*_):
        return ""
    monkeypatch.setattr(c, "_bot_token", no_token)

    def remind():
        return _run(c._remind(pool, None, tg, community, _s(pool, cid)))
    assert remind() == 0, "до срока далеко"
    _expire(pool, cid, 30, -3)
    assert (remind(), remind()) == (1, 0)
    _expire(pool, cid, 30, 0)
    assert (remind(), remind()) == (1, 0)
    assert "Продлите в течение" in tg.of("sendMessage")[-1]["text"]


def test_former_members_return_strangers_do_not(pool, core):  # noqa: F811
    from services import community_core as c
    cid, _ = core
    assert _run(c.add_returnees(pool, cid, "@Old_Friend, https://t.me/second_one 123456789 !!")) == 3
    s = _s(pool, cid)
    assert _run(c.claim_return(pool, s, 41, "stranger")) is None
    assert _run(c.claim_return(pool, s, 42, "old_friend")) == 1
    assert _run(c.claim_return(pool, s, 43, "Old_Friend")) is None, "одна строка списка — один человек"
    # Был в группе до включения и вышел — помним без списка.
    _member(pool, cid, 44, left=True)
    _run(pool.execute("UPDATE cb_members SET joined_at=now()-interval '90 days' WHERE community_id=$1 "
                      "AND tg_user_id=44", cid))
    assert _run(c.claim_return(pool, s, 44)) == 2
    # Отозванное владельцем место само не возвращается.
    assert _run(c.revoke_seat(pool, cid, 42))
    _run(c.add_returnees(pool, cid, "42000 old_friend2"))
    assert _run(c.claim_return(pool, s, 42, "old_friend2")) is None


def test_launch_seats_by_seniority(pool, core):  # noqa: F811
    from services import community_core as c
    cid, _ = core
    for i, u in enumerate((50, 51, 52)):
        _member(pool, cid, u, joined=True)
        _run(pool.execute("UPDATE cb_members SET joined_at=now()-make_interval(days => $3) "
                          "WHERE community_id=$1 AND tg_user_id=$2", cid, u, i))
    assert _run(c.seat_everyone(pool, cid)) == {"seated": 2, "left": 1}
    rows = _run(pool.fetch("SELECT seat_no, tg_user_id FROM cb_core_seats WHERE community_id=$1 ORDER BY 1", cid))
    assert [tuple(r) for r in rows] == [(1, 52), (2, 51)]


def _helpful(pool, cid, hero):  # noqa: F811
    from services import community_society as soc
    _member(pool, cid, hero, "Герой", joined=True)
    for g in range(60, 67):
        _member(pool, cid, g, joined=True)
        _run(soc.give_rep(pool, cid, g, hero))
    _run(pool.execute("UPDATE cb_members SET joined_at=now()-interval '60 days', messages=50 WHERE community_id=$1", cid))
    _run(pool.execute("INSERT INTO cb_core_activity(community_id, tg_user_id, day) "
                      "SELECT $1, $2, CURRENT_DATE - 7*i FROM generate_series(0,7) i", cid, hero))


def test_status_is_proposed_then_tagged_once(pool, core, community):  # noqa: F811
    from services import community_core as c
    cid, tg = core
    _helpful(pool, cid, 70)
    assert _run(c.score_community(pool, _s(pool, cid)))["proposed"] == 1
    assert _run(c._notify_proposals(pool, tg, community, _s(pool, cid))) == 1
    assert _run(c._notify_proposals(pool, tg, community, _s(pool, cid))) == 0
    assert _run(c.tag_diff(pool, _s(pool, cid))) == [], "до решения владельца метки нет"
    assert _run(c.decide_status(pool, cid, 70, "core", "approve"))
    assert not _run(c.decide_status(pool, cid, 70, "core", "approve"))

    def run():
        return _run(c.run_action(pool, tg, owner_id=OWNER, params={"community_id": cid, "action": "tags"},
                                 hooks=_hooks()))
    assert run()["ok"] == 1 and run()["ok"] == 0
    assert [(p["user_id"], p["tag"], p["chat_id"]) for p in tg.of("setChatMemberTag")] == [(70, "Ядро", CHAT)]
    over = _run(c.overview(pool, OWNER, cid))
    assert over["people"][0]["state"] == "active" and over["people"][0]["evidence"]
    import json
    json.dumps(over)


def test_auto_mode_lapses_after_a_month_not_at_once(pool, core):  # noqa: F811
    from services import community_core as c
    cid, _ = core
    _run(c.save_settings(pool, OWNER, cid, {"autonomy": "auto"}))
    _helpful(pool, cid, 71)
    assert _run(c.score_community(pool, _s(pool, cid)))["granted"] == 1
    _run(pool.execute("DELETE FROM cb_reputation_events WHERE community_id=$1", cid))
    assert _run(c.score_community(pool, _s(pool, cid)))["lapsed"] == 0
    _run(pool.execute("UPDATE cb_core_statuses SET below_since=now()-interval '31 days' WHERE community_id=$1", cid))
    assert _run(c.score_community(pool, _s(pool, cid)))["lapsed"] == 1


def test_needless_subscription_is_stopped(pool, core):  # noqa: F811
    from services import community_core as c
    cid, _ = core
    _sold_out(pool, cid)
    _member(pool, cid, 80, joined=True)
    _pay(pool, _bill(pool, cid, 80), 80, "s1")
    _pay(pool, _bill(pool, cid, 80), 80, "s2")
    seen = []

    async def call_as(bot_id, method, **p):
        seen.append((bot_id, method, p["user_id"], p["telegram_payment_charge_id"], p["is_canceled"]))
    assert _run(c.stop_needless_subscriptions(pool, call_as)) == 0
    _run(c.decide_status(pool, cid, 80, "node", "grant"))
    assert _run(c.stop_needless_subscriptions(pool, call_as)) == 1
    assert _run(c.stop_needless_subscriptions(pool, call_as)) == 0
    assert seen == [(BOT, "editUserStarSubscription", 80, "s2", True)]


def test_foreign_owner_cannot_run_or_pick_bot(pool, core):  # noqa: F811
    from services import community_core as c
    cid, tg = core
    res = _run(c.run_action(pool, tg, owner_id=OWNER + 1, params={"community_id": cid, "action": "remove"},
                            hooks=_hooks()))
    assert res["status"] == "failed"
    with pytest.raises(ValueError, match="не подключён"):
        _run(c.save_settings(pool, OWNER, cid, {"bot_id": BOT + 99}))
    for bad in ("🔥 Топ", "", "слишком длинная метка"):
        with pytest.raises(ValueError):
            _run(c.save_settings(pool, OWNER, cid, {"label_core": bad}))


def test_connect_needs_both_and_credits_after_result(pool, core, community):  # noqa: F811
    from services import community_connect as cn
    cid, tg = core
    for u in (90, 91, 92):
        _member(pool, cid, u, joined=True)
    why = "оба строят маркетплейсы"
    with pytest.raises(ValueError, match="не открыт"):
        _run(cn.create(pool, cid, broker=90, first=91, second=92, reason=why))
    _run(pool.execute("UPDATE cb_members SET open_to_intro=TRUE WHERE community_id=$1", cid))
    with pytest.raises(ValueError):
        _run(cn.create(pool, cid, broker=90, first=90, second=92, reason=why))
    c = _run(cn.create(pool, cid, broker=90, first=92, second=91, reason=why))
    with pytest.raises(ValueError, match="уже знакомили"):
        _run(cn.create(pool, cid, broker=90, first=91, second=92, reason=why))
    assert _run(cn.send_requests(pool, tg, community, c))
    assert {p["chat_id"] for p in tg.of("sendMessage")} - {CHAT} == {91, 92}
    assert _run(cn.decide(pool, c["id"], 90, True)) is None, "связной за других не решает"
    assert _run(cn.decide(pool, c["id"], 91, True))["status"] == "pending"
    assert _run(cn.decide(pool, c["id"], 91, True)) is None, "второе нажатие той же стороны"
    assert _run(cn.decide(pool, c["id"], 92, True))["status"] == "accepted"
    assert not _run(cn.set_result(pool, c["id"], 91, "deal")), "итог раньше вопроса не принимаем"
    _run(pool.execute("UPDATE cb_connects SET decided_at=now()-interval '8 days' WHERE id=$1", c["id"]))
    assert (_run(cn.tick(pool, tg, community)), _run(cn.tick(pool, tg, community))) == (1, 0)
    assert _run(cn.set_result(pool, c["id"], 91, "deal")) and not _run(cn.set_result(pool, c["id"], 91, "none"))
    from services import community_contribution as cc
    _run(pool.execute("UPDATE cb_members SET joined_at=now()-interval '30 days', messages=20 "
                      "WHERE community_id=$1", cid))
    got = _run(cc.collect(pool, cid))[90]["connects"]
    assert got[0]["results"] == ["deal", ""]


def test_tick_and_card_run_end_to_end(pool, core, community, monkeypatch):  # noqa: F811
    from services import community_core as c, operation_bus
    cid, tg = core
    _helpful(pool, cid, 73)
    _run(c.grant_seat(pool, cid, 73))
    sent = []

    async def submit(_pool, owner, op, params, **kw):
        sent.append((owner, op, params["action"]))
    monkeypatch.setattr(operation_bus, "submit", submit)
    n = _run(c.tick(pool, None, tg))
    assert n["communities"] >= 1 and n["proposed"] == 1 and (OWNER, "community_core", "tags") in sent
    text = _run(c.card(pool, _s(pool, cid), 73, "Герой <b>"))
    assert "Основатель №1" in text and "&lt;b&gt;" in text and "Связной</b>: 0 из 30" in text
