"""Приглашения на ЖИВОЙ базе: растёт за счёт живых людей, а не пустых аккаунтов."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.test_community_builder_deploy_postgres import OWNER, _run, community, pool  # noqa: F401
from tests.test_community_core_postgres import BOT, _bill, _member, _pay, _s, _sold_out, core  # noqa: F401


class Links:
    """Bot API, где у каждой личной ссылки свой адрес."""

    def __init__(self):
        self.calls = []

    async def call(self, method, **p):
        self.calls.append((method, p))
        return {"invite_link": "https://t.me/+" + str(len(self.calls))} if method == "createChatInviteLink" else True

    def of(self, method):
        return [p for m, p in self.calls if m == method]


def _bring(pool, community, api, inviter, invited):  # noqa: F811
    from services import community_growth as g
    link = _run(g.personal_link(pool, api, community, inviter))
    return _run(g.remember_inviter(pool, community["id"], invited, link))


def _set(pool, cid, **kw):  # noqa: F811
    from services import community_core as c
    _run(c.save_settings(pool, OWNER, cid, kw))


def test_outsider_earns_seat_by_paying_friends(pool, core, community):  # noqa: F811
    from services import community_core as c
    from services import community_growth as g
    cid, _ = core
    api = Links()
    _set(pool, cid, founder_limit=10, invite_seat=2)
    assert _bring(pool, community, api, 500, 501) and _bring(pool, community, api, 500, 502)
    assert len(api.of("createChatInviteLink")) == 1, "ссылка у человека одна"
    assert not _run(g.reward(pool, api, community, _s(pool, cid), 999)), "без записи о приглашении награды нет"
    for u in (501, 502):
        assert not _run(c.standing(pool, _s(pool, cid), 500))["allowed"], "заявка друга ещё ничего не даёт"
        _pay(pool, _bill(pool, cid, u), u, f"g{u}")
        assert _run(g.reward(pool, api, community, _s(pool, cid), u))
        assert not _run(g.reward(pool, api, community, _s(pool, cid), u)), "друга засчитывают один раз"
    st = _run(c.standing(pool, _s(pool, cid), 500))
    assert st["seat_no"] and st["allowed"]
    assert api.of("approveChatJoinRequest") == [{"chat_id": community["tg_chat_id"], "user_id": 500}]


def test_who_does_not_count(pool, core, community):  # noqa: F811
    cid, _ = core
    api = Links()
    _member(pool, cid, 510, joined=True)
    assert not _bring(pool, community, api, 500, 500), "себя привести нельзя"
    assert not _bring(pool, community, api, 500, 510), "участник не новый человек"
    assert _bring(pool, community, api, 500, 511)
    assert not _bring(pool, community, api, 520, 511), "считается тот, кто привёл первым"
    assert not _bring(pool, community, api, 511, 500), "взаимно привести друг друга нельзя"


def test_free_entry_counts_only_after_real_stay(pool, core, community):  # noqa: F811
    from services import community_growth as g
    cid, _ = core
    api = Links()
    _bring(pool, community, api, 500, 530)
    _member(pool, cid, 530, joined=True)

    def count():
        return _run(g.count_settled(pool, api, community, _s(pool, cid)))
    _run(pool.execute("UPDATE cb_members SET joined_at=now()-interval '20 days' WHERE community_id=$1", cid))
    assert count() == 0, "молчащий аккаунт не засчитывается"
    _run(pool.execute("INSERT INTO cb_core_activity(community_id, tg_user_id, day) "
                      "SELECT $1, 530, CURRENT_DATE - i FROM generate_series(1,3) i", cid))
    assert (count(), count()) == (1, 0)


def test_friend_extends_paid_access_and_revoked_seat_stays_revoked(pool, core, community):  # noqa: F811
    from services import community_core as c
    from services import community_growth as g
    cid, _ = core
    api = Links()
    _set(pool, cid, invite_seat=1, invite_days=7)
    assert _run(c.grant_seat(pool, cid, 541)) and _run(c.revoke_seat(pool, cid, 541))
    _sold_out(pool, cid)
    until = _pay(pool, _bill(pool, cid, 540), 540, "p540")["until"]
    for inviter, friend in ((540, 550), (541, 551)):
        _bring(pool, community, api, inviter, friend)
    assert (_run(g.credit(pool, _s(pool, cid), 550))["until"] - until).days == 7
    _set(pool, cid, founder_limit=5)
    assert _run(g.credit(pool, _s(pool, cid), 551))["seat_no"] is None


def test_milestone_once_and_only_highest(pool, core, community):  # noqa: F811
    from services import community_core as c
    from services import community_growth as g
    cid, _ = core
    api = Links()
    _set(pool, cid, founder_limit=4)
    for u in (560, 561):
        _run(c.grant_seat(pool, cid, u))
    assert [_run(g.milestone(pool, api, community, _s(pool, cid))) for _ in range(2)] == [50, 0]
    assert len(api.of("sendMessage")) == 1 and "2 из 4" in api.of("sendMessage")[0]["text"]


@pytest.fixture(autouse=True)
def _stars_on(monkeypatch):
    """Наборы ниже идут через поток оплаты звёздами: он за рубильником
    services/stars_payments (по умолчанию выключен)."""
    monkeypatch.setenv("STARS_PAYMENTS_ENABLED", "1")


@pytest.fixture
def gate(pool, core, community, monkeypatch):  # noqa: F811
    """Заявка через настоящий обработчик бота."""
    from aiogram.dispatcher.event.bases import SkipHandler
    from bot.handlers import community_core as h
    from services import community_core as c
    from tests.test_community_core_postgres import _invoice_call
    real = c.open_invoice

    async def with_call(p, http, s, u, title, **kw):
        return await real(p, http, s, u, title, call=_invoice_call, **kw)
    monkeypatch.setattr(c, "open_invoice", with_call)
    log = SimpleNamespace(approved=[], sent=[], skipped=0)

    class FakeBot:
        async def me(self):
            return SimpleNamespace(username="infra_bot")

        async def send_message(self, chat, text, reply_markup=None, **_):
            log.sent.append((chat, text, reply_markup))

    def request(uid, link="", username=None):
        async def approve():
            log.approved.append(uid)
        ev = SimpleNamespace(
            chat=SimpleNamespace(id=community["tg_chat_id"]), user_chat_id=uid, approve=approve,
            from_user=SimpleNamespace(id=uid, username=username),
            invite_link=SimpleNamespace(invite_link=link) if link else None)
        try:
            _run(h.on_gate_request(ev, FakeBot(), pool, None))
        except SkipHandler:
            log.skipped += 1
    return request, log


def test_gate_offers_then_admits(pool, core, community, gate):  # noqa: F811
    from services import community_core as c
    cid, _ = core
    request, log = gate
    api = Links()
    from services import community_growth as g
    request(601, _run(g.personal_link(pool, api, community, 600)))
    assert not log.approved and "первый состав" in log.sent[0][1]
    buttons = [b for row in log.sent[0][2].inline_keyboard for b in row]
    assert buttons[0].url and buttons[1].callback_data == f"cbgr:{cid}"
    assert _run(g.progress(pool, cid, 600)) == {"came": 1, "counted": 0}
    _run(c.grant_seat(pool, cid, 601))
    request(601)
    assert log.approved == [601] and "место №1" in log.sent[1][1]
    # Бывшего впускаем сразу, забаненного отдаём владельцу.
    _run(c.add_returnees(pool, cid, "@old_pal"))
    request(602, username="Old_Pal")
    assert log.approved == [601, 602]
    _member(pool, cid, 603, joined=True)
    _run(pool.execute("UPDATE cb_members SET banned=TRUE WHERE community_id=$1 AND tg_user_id=603", cid))
    request(603)
    assert log.skipped == 1 and log.approved == [601, 602]


def test_gate_stays_out_when_off(pool, core, gate):  # noqa: F811
    from services import community_core as c
    cid, _ = core
    request, log = gate
    _run(c.disable(pool, cid))
    request(610)
    assert log.skipped == 1 and not log.sent


class Small(Links):
    """Группа на 12 человек, где бот пока знает только администраторов."""

    async def call(self, method, **p):
        got = await super().call(method, **p)
        if method == "getChatMember":
            return {"can_invite_users": True, "can_restrict_members": True, "can_manage_tags": True}
        if method == "getChat":
            return {"permissions": {"can_send_messages": True}}
        if method == "getChatMemberCount":
            return 12
        if method == "getChatAdministrators":
            return [{"user": {"id": 700, "first_name": "Хозяин"}}, {"user": {"id": 701, "is_bot": True}}]
        return got


def test_small_group_gets_value_at_once(pool, community):  # noqa: F811
    from services import community_core as c
    from services import community_growth as g
    from services import community_society as soc
    cid, api = community["id"], Small()
    _run(c.enable(pool, api, community, 1, quick=True))
    s = _s(pool, cid)
    assert s["founder_limit"] == 30 and _run(c.standing(pool, s, 700))["seat_no"] == 1
    posts = api.of("sendMessage")
    assert len(posts) == 1 and posts[0]["chat_id"] == community["tg_chat_id"]
    assert posts[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == f"cbgr:{cid}"
    # Старожил написал после запуска — место его; вошедший после — нет.
    _run(soc.touch_member(pool, cid, 702, message=True))
    _run(soc.touch_member(pool, cid, 703, joined=True))
    _run(soc.touch_member(pool, cid, 703, message=True))
    assert _run(c.seat_oldtimers(pool, cid)) == 1
    assert _run(c.standing(pool, s, 702))["seat_no"] == 2
    assert _run(c.standing(pool, s, 703))["seat_no"] is None
    _run(c.disable(pool, cid))
    _run(c.enable(pool, api, community, 1, quick=True))
    assert len(api.of("sendMessage")) == 1, "повторное включение группу не беспокоит"
    assert "share/url" in _run(c.overview(pool, community["owner_id"], cid))["share"]
    assert _run(g.milestone(pool, api, community, _s(pool, cid))) == 0


def test_launch_limit_leaves_room():
    from services.community_core import suggest_limit
    assert [suggest_limit(n) for n in (1, 15, 16, 250, 9000)] == [30, 30, 50, 500, 18000]


def test_free_entry_is_automatic_unless_owner_decides(pool, core, gate):  # noqa: F811
    cid, _ = core
    request, log = gate
    _set(pool, cid, join_stars=0, renew_stars=0)
    request(710)
    assert log.approved == [710] and "Приведите друзей" in log.sent[0][1]
    _set(pool, cid, open_entry=False)
    request(711)
    assert log.approved == [710] and log.skipped == 1
