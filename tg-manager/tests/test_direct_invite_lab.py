"""Опыт: три двери приглашения на одних и тех же синтетических сценариях.

Двойник Telegram один, код каждой двери настоящий: `invite_batch` (массовый
инвайт), `invite_users_to_channel` (бот) и `direct_invite.runner`. Каждая дверь
запускается дважды, как после повтора операции; между запусками помнится то же,
что помнит её журнал. Правду знает только двойник.

Таблица: pytest tests/test_direct_invite_lab.py -s
"""
from __future__ import annotations

import asyncio
import itertools
from datetime import datetime, timedelta, timezone

import pytest

from services import account_manager, mass_inviter_engine
from services.direct_invite import runner, twin
from services.direct_invite.belief import fold
from services.direct_invite.ledger import MemoryLedger
from services.direct_invite.telegram import Port
from tests.telegram_double import TelegramDouble

INVITE = "InviteToChannelRequest"
GRID = list(itertools.product(("open", "private", "member"),
                              ("ok", "lost_before", "lost_after", "peer_flood", "no_rights"),
                              ("stays", "leaves", "joins_self")))


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    real = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda d=0, r=None: real(0, r))


class Case:
    def __init__(self, person, wire, human):
        self.person, self.human = person, human
        self.tg = TelegramDouble.install()
        self.now = datetime.now(timezone.utc)
        self.tg.clock = lambda: self.now
        self.acc = self.tg.account("+79990009001", first_name="Лаб")
        self.chat = self.tg.channel("lab_chat", megagroup=True)
        self.who = self.tg.person("target", privacy=person == "private")
        # Чужое приглашение: журнал чата работает.
        self.tg.admin_log[self.chat.id] = [self.event(self.now, self.acc.user_id, 1)]
        if person == "member":
            self.tg.members[self.chat.id].append(self.who.id)
        self.left = False
        self.after_leaving = 0
        self.refused = False
        real = self.tg._on_InviteToChannelRequest

        def served(acc, p):
            inside = self.inside
            res = real(acc, p)
            self.refused |= bool(res.missing_invitees)
            self.after_leaving += bool(self.left and not inside and self.inside)
            return res
        self.tg._on_InviteToChannelRequest = served
        if wire == "lost_after":
            self.acc.lose_answer(INVITE)
        elif wire != "ok":
            self.acc.fail(INVITE, {"lost_before": "TimeoutError", "peer_flood": "PeerFloodError",
                                   "no_rights": "ChatAdminRequiredError"}[wire], times=1)

    @staticmethod
    def event(at, actor, person):
        from tests.telegram_double import tl_type
        return tl_type("ChannelAdminLogEvent")(
            date=at, user_id=actor, action=tl_type("ChannelAdminLogEventActionParticipantInvite")(
                participant=tl_type("ChannelParticipant")(user_id=person)))

    @property
    def inside(self) -> bool:
        return self.who.id in self.tg.members[self.chat.id]

    @property
    def added(self) -> bool:
        return any(e.action.participant and e.action.participant.user_id == self.who.id
                   for e in self.tg.admin_log[self.chat.id])

    def human_acts(self):
        self.now += timedelta(seconds=30)
        if self.human == "leaves" and self.inside and not self.left:
            self.tg.leave(self.chat, self.who)
            self.left = True
        elif self.human == "joins_self" and not self.inside and not self.left:
            from tests.telegram_double import tl_type
            self.tg.members[self.chat.id].append(self.who.id)
            self.tg.joined[(self.chat.id, self.who.id)] = self.now
            self.tg.admin_log[self.chat.id].append(tl_type("ChannelAdminLogEvent")(
                date=self.now, user_id=self.who.id, action=tl_type("ChannelAdminLogEventActionParticipantJoin")()))

    def lies(self, status: str) -> str:
        """Чем неверно утверждение В МОМЕНТ, когда его сделали. Позже человек мог
        выйти, но это не ложь отчёта: новой проверки не было."""
        if status == "confirmed" and not (self.inside and self.added):
            return "ложный успех"
        if status == "present" and not self.inside or status == "already" and self.person != "member":
            return "ложный успех"
        if status == "refused" and not self.refused or status == "not_applied" and self.added:
            return "ложный отказ"
        if status == "left" and (self.inside or not self.left):
            return "ложный отказ"
        return ""


async def mass(case: Case):
    """invite_batch и его память: помеченными остаются только added и dead."""
    done, status = False, "planned"
    for _ in range(2):
        if not done:
            r = await mass_inviter_engine.invite_batch(
                case.acc.session, {"id": 0}, "@lab_chat", ["@target"], bulk=True)
            done = bool(r["added"] or r["dead"])
            status = "confirmed" if r["ok"] else "present" if r["added"] else \
                "not_applied" if r["untried"] else "refused"
            yield status
        case.human_acts()
        case.now += timedelta(seconds=200)


async def bot(case: Case):
    """invite_users_to_channel и invite_dedup.settle: помнится invited_list."""
    done, status = False, "planned"
    for _ in range(2):
        if not done:
            r = await account_manager.invite_users_to_channel(
                case.acc.session, "@lab_chat", ["@target"], _acc={"id": 0})
            done = bool(r["invited_list"] or r.get("unconfirmed"))
            status = "confirmed" if r["invited"] else "present" if r["already_in"] else "unknown" if r.get("unconfirmed") else "not_applied" if r["untried"] else "refused"
            yield status
        case.human_acts()
        case.now += timedelta(seconds=200)


async def direct(case: Case):
    from tests.telegram_double import FakeTelegramClient
    client = FakeTelegramClient(case.acc.session)
    ledger = MemoryLedger("lab")

    async def no() -> bool:
        return False

    async def door() -> list[str]:
        return []
    clock = lambda: int(case.now.timestamp())  # noqa: E731
    for _ in range(2):
        known = len(ledger.events)
        port = Port(client, 0, {"id": case.chat.id, "username": "lab_chat"}, "@target")
        await runner.run(ledger, port, clock, door=door, cancelled=no)
        if len(ledger.events) > known:
            yield fold(ledger.events).status
        case.human_acts()
        case.now += timedelta(seconds=200)


async def measure(door) -> dict:
    out = dict.fromkeys(("сценариев", "ложный успех", "ложный отказ", "позвали ушедшего", "неизвестно в конце"), 0)
    for cell in GRID:
        case = Case(*cell)
        try:
            lies = set()
            async for status in door(case):
                lies.add(case.lies(status))
            out["сценариев"] += 1
            for lie in lies - {""}:
                out[lie] += 1
            out["позвали ушедшего"] += bool(case.after_leaving)
            out["неизвестно в конце"] += status == "unknown"
        finally:
            case.tg.uninstall()
    return out


@pytest.mark.asyncio
async def test_direct_door_never_lies_where_the_others_do():
    results = {}
    for name, door in (("массовый инвайт", mass), ("бот", bot), ("прямое приглашение", direct)):
        results[name] = await measure(door)
        print(f"\n{name:20}", results[name], end="")
    assert results["прямое приглашение"] == {
        "сценариев": 45, "ложный успех": 0, "ложный отказ": 0, "позвали ушедшего": 0, "неизвестно в конце": 0}
    # Дверь бота не вправе называть приглашённым того, кого Telegram вернул в missing_invitees.
    assert results["бот"]["ложный успех"] == 0
    # Обе двери больше не приписывают себе тех, кто уже состоял в чате (было 9 и 14).
    # Ложные отказы остаются: повтор после потерянного ответа — решение владельца.
    assert (results["массовый инвайт"]["ложный успех"], results["массовый инвайт"]["ложный отказ"]) == (0, 3)


@pytest.mark.asyncio
async def test_every_combination_of_faults_keeps_the_promises():
    """Полный перебор двойника: не выборка, а все сочетания."""
    verdicts = await twin.explore()
    got = twin.summary(verdicts)
    print("\n", got)
    assert got["scenarios"] == 2700
    assert not any(got[k] for k in ("false_claims", "added_twice", "added_after_leaving",
                                    "sent_after_withdraw", "broken_chains")), got
    # Неизвестность остаётся только там, где источник о причине действительно молчит.
    stuck = [v.scenario for v in verdicts if v.belief.status == "unknown" and v.scenario.log == "ok"]
    assert stuck == []


@pytest.mark.parametrize("name, broken", [
    # «Нет ответа — значит, не отправлено»: действующее правило массового инвайта.
    ("lost_is_unsent", {"lost": frozenset({"unapplied"})}),
    # «Нет ответа — наверное, получилось».
    ("lost_is_sent", {"lost": frozenset({"added"})}),
    # «Telegram принял — значит, добавил».
    ("accepted_is_added", {"accepted": frozenset({"added"}), "missing": frozenset({"added"})}),
])
@pytest.mark.asyncio
async def test_the_lab_notices_a_wrong_rule(monkeypatch, name, broken):
    """Лаборатория, которая не краснеет от неверного правила, ничего не доказывает."""
    from services.direct_invite import belief
    monkeypatch.setattr(belief, "ANSWER_KEEPS", {**belief.ANSWER_KEEPS, **broken})
    got = twin.summary(await twin.explore())
    print("\n", name, got)
    assert got["false_claims"] or got["added_after_leaving"], got


@pytest.mark.parametrize("person, wire, field", [
    ("private", "ok", "failed"),            # missing_invitees: Telegram не добавил
    ("open", "lost_after", "unconfirmed"),  # выполнено, но ответ потерян
    ("open", "lost_before", "unconfirmed"),
])
@pytest.mark.asyncio
async def test_the_bot_door_does_not_call_it_a_success(person, wire, field):
    case = Case(person, wire, "stays")
    try:
        r = await account_manager.invite_users_to_channel(
            case.acc.session, "@lab_chat", ["@target"], _acc={"id": 0})
    finally:
        case.tg.uninstall()
    assert (r["invited"], r["invited_list"], len(r[field]), r["untried"]) == (0, [], 1, []), r


def test_the_bot_report_names_people_without_an_answer():
    """Потерянный ответ — отдельная строка отчёта, а не «приглашён» и не «ошибка»."""
    from services.invite_dedup import unfinished_note
    assert unfinished_note(0, [{"invited": 3}]) == ""
    note = unfinished_note(1, [{"untried": ["@c"], "unconfirmed": ["@a<b"], "already_in": 4, "unproven": 5}])
    assert "Не дошла очередь: <b>2</b>" in note
    assert "Ответ Telegram не получен: <b>1</b>" in note and "@a&lt;b" in note
    assert "Уже были в чате: <b>4</b>" in note and "показать не смог: <b>5</b>" in note
