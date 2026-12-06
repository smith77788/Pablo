"""Ограниченные аккаунты выполняют безопасные операции.

ЧТО ЛОМАЛОСЬ. Спам-блок, заморозка и карантин риск-пульса выводили аккаунт из
ВСЕХ операций сразу, хотя Telegram ограничивает такой аккаунт только в части
действий: со спам-блоком нельзя писать незнакомым в ЛС и приглашать людей, но
смотреть, ставить реакции, вступать и выходить можно. Флот, где половина
аккаунтов «ограничена», простаивал целиком. Теперь допуск
(`services/account_clearance.py`) решает по классу операции.

Тесты держат обе стороны: безопасное пропускается, рискованное — нет, и
неразмеченная операция ведёт себя как раньше.
"""
from __future__ import annotations

import inspect
import re

import pytest

from services import account_clearance as clr
from services import resource_selector as rsel


# ── Модель ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("op", ["read", "react", "join", "leave", "cleanup",
                                "bot_start", "profile", "channel_post",
                                "group_message"])
def test_spamblock_does_safe_ops(op):
    ok, why = clr.check(clr.conditions_of("spamblock"), op)
    assert ok, why


@pytest.mark.parametrize("op", ["dm", "invite", "contacts", "create", "report"])
def test_spamblock_never_does_risky_ops(op):
    ok, why = clr.check(clr.conditions_of("spamblock"), op)
    assert not ok
    assert "спам-блок" in why


def test_closed_public_groups_block_only_group_messages():
    conds = clr.conditions_of("spamblock", groups_limited=True)
    assert not clr.check(conds, "group_message")[0]
    assert clr.check(conds, "react")[0]
    assert clr.check(conds, "join")[0]


def test_groups_flag_means_nothing_without_spamblock():
    assert clr.conditions_of("active", groups_limited=True) == [clr.C_HEALTHY]


def test_quarantine_allows_only_quiet_ops():
    conds = clr.conditions_of("active", quarantined=True)
    for op in ("read", "react", "join", "leave", "cleanup"):
        assert clr.check(conds, op)[0], op
    for op in ("group_message", "dm", "invite", "contacts", "report", "create"):
        assert not clr.check(conds, op)[0], op


def test_frozen_is_read_only():
    conds = clr.conditions_of("frozen")
    assert clr.allowed_ops(conds) == ["read"]


def test_cooldown_and_dead_allow_nothing():
    assert clr.allowed_ops(clr.conditions_of("active", cooldown=True)) == []
    for st in ("banned", "deactivated", "deleted", "session_expired"):
        assert clr.allowed_ops(clr.conditions_of(st)) == [], st
    assert clr.allowed_ops(clr.conditions_of("active", has_session=False)) == []


def test_states_intersect():
    """Свежий спам-блок почти всегда ещё и в карантине — строже из двух."""
    conds = clr.conditions_of("spamblock", quarantined=True)
    assert clr.check(conds, "react")[0]
    assert not clr.check(conds, "group_message")[0]


def test_warming_safe_by_default(monkeypatch):
    monkeypatch.delenv("WARMING_OPS_MODE", raising=False)
    conds = clr.conditions_of("warming")
    assert clr.check(conds, "join")[0]
    assert not clr.check(conds, "dm")[0]
    assert not clr.check(conds, "invite")[0]
    assert not clr.check(conds, "group_message")[0]


def test_warming_modes(monkeypatch):
    conds = clr.conditions_of("warming")
    monkeypatch.setenv("WARMING_OPS_MODE", "groups")
    assert clr.check(conds, "group_message")[0]
    assert not clr.check(conds, "dm")[0]
    monkeypatch.setenv("WARMING_OPS_MODE", "full")
    assert clr.check(conds, "invite")[0]


def test_unclassified_operation_keeps_old_behaviour():
    assert clr.check(clr.conditions_of("active"), None)[0]
    assert clr.check(clr.conditions_of("warming"), None)[0]
    assert not clr.check(clr.conditions_of("spamblock"), None)[0]
    assert not clr.check(clr.conditions_of("active", quarantined=True), None)[0]


def test_every_op_class_has_russian_label():
    for code, meta in clr.OP_CLASSES.items():
        assert re.search("[а-я]", meta["label"]), code
    for code in clr.OP_TYPE_CLASS.values():
        assert code in clr.OP_CLASSES


def test_describe_tells_what_can_be_done():
    d = clr.describe(clr.conditions_of("spamblock"))
    assert d["limited"]
    can = {x["code"] for x in d["can"]}
    cannot = {x["code"] for x in d["cannot"]}
    assert {"read", "react", "join", "leave"} <= can
    assert {"dm", "invite"} <= cannot
    text = clr.describe_text(clr.conditions_of("spamblock"))
    assert "Можно" in text and "Нельзя" in text


def test_spambot_and_error_markers():
    assert clr.spambot_limits_public_groups(
        "…you will not be able to send messages in public groups…")
    assert clr.spambot_limits_public_groups("…не сможете писать в публичных группах…")
    assert not clr.spambot_limits_public_groups(
        "you can't write to people who don't have your number")
    assert clr.is_public_groups_ban_error(
        "You're banned from sending messages in supergroups/channels "
        "(caused by SendMessageRequest)")
    assert not clr.is_public_groups_ban_error("A wait of 30 seconds is required")


def test_excluded_statuses_never_drop_lost_accounts():
    for op in list(clr.OP_CLASSES) + [None]:
        lst = clr.sql_excluded_statuses(op)
        for st in ("banned", "deactivated", "deleted", "session_expired"):
            assert f"'{st}'" in lst, (op, st)


# ── Единая дверь выбора ─────────────────────────────────────────────────────

class _Pool:
    """Флот с заданными статусами; условие NOT IN из запроса исполняется."""

    def __init__(self, statuses: dict, quarantined=(), groups_limited=()):
        self._st = dict(statuses)
        self._quar = set(quarantined)
        self._glim = set(groups_limited)

    async def fetch(self, q, *a):
        if "restriction_events" in q:
            asked = a[0] if a else []
            src = self._glim if clr.GROUPS_LIMITED_EVENT in a else self._quar
            return [{"account_id": i} for i in asked if i in src]
        m = re.search(r"acc_status, 'active'\) NOT IN \(([^)]*)\)", q)
        excluded = set(re.findall(r"'([a-z_]+)'", m.group(1))) if m else set()
        return [self._row(i, st) for i, st in self._st.items() if st not in excluded]

    @staticmethod
    def _row(i, st):
        return {
            "id": i, "owner_id": 1, "tg_user_id": None, "phone": f"+7900{i:04d}",
            "first_name": None, "username": None, "session_str": "sess",
            "is_active": True, "device_model": None, "system_version": None,
            "app_version": None, "lang_code": None, "system_lang_code": None,
            "proxy_id": None, "cf_relay_url": None, "tags": None, "pool": None,
            "labels": None, "warnings": None, "project": None, "trust_score": 1.0,
            "cooldown_until": None, "is_premium": None, "acc_status": st,
            "proxy_url": None, "geo_country": None, "proxy_alive": True,
            "proxy_fail_streak": 0,
        }


def _ids(rows):
    return sorted(int(r["id"]) for r in rows)


_FLEET = {1: "active", 2: "spamblock", 3: "frozen", 4: "warming", 5: "banned"}


async def test_door_gives_spamblock_to_views():
    rows = await rsel.select_all_active(_Pool(_FLEET), 1, min_trust_score=0.0,
                                        op_class="read")
    assert _ids(rows) == [1, 2, 3, 4]


async def test_door_keeps_spamblock_and_warming_out_of_dm(monkeypatch):
    monkeypatch.delenv("WARMING_OPS_MODE", raising=False)
    rows = await rsel.select_all_active(_Pool(_FLEET), 1, min_trust_score=0.0,
                                        op_class="dm")
    assert _ids(rows) == [1]


async def test_door_without_class_is_unchanged():
    rows = await rsel.select_all_active(_Pool(_FLEET), 1, min_trust_score=0.0)
    assert _ids(rows) == [1, 4]


async def test_door_takes_class_from_action_type():
    rows = await rsel.select_all_active(_Pool(_FLEET), 1, min_trust_score=0.0,
                                        action_type="join")
    assert _ids(rows) == [1, 2, 4]


async def test_quarantine_does_not_hold_reactions_but_holds_dm():
    pool = _Pool({1: "active", 2: "active"}, quarantined=[2])
    rows = await rsel.select_all_active(pool, 1, min_trust_score=0.0, op_class="react")
    assert _ids(rows) == [1, 2]
    rows = await rsel.select_all_active(pool, 1, min_trust_score=0.0, op_class="dm")
    assert _ids(rows) == [1]


async def test_closed_groups_keep_spamblock_out_of_group_messages():
    pool = _Pool({1: "active", 2: "spamblock", 3: "spamblock"}, groups_limited=[3])
    rows = await rsel.select_all_active(pool, 1, min_trust_score=0.0,
                                        op_class="group_message")
    assert _ids(rows) == [1, 2]


class _GroupAdmissionUnavailable(_Pool):
    async def fetch(self, q, *a):
        if "restriction_events" in q and clr.GROUPS_LIMITED_EVENT in a:
            raise RuntimeError("Проверка ограничений недоступна")
        return await super().fetch(q, *a)


async def test_closed_groups_check_failure_never_admits_restricted_candidates(caplog):
    pool = _GroupAdmissionUnavailable({1: "active", 2: "spamblock"})
    rows = await rsel.select_all_active(pool, 1, min_trust_score=0.0,
                                        op_class="group_message")
    assert _ids(rows) == [1]
    assert "не удалось проверить допуск к групповым сообщениям" in caplog.text


async def test_closed_groups_check_failure_leaves_no_executor_for_a_restricted_fleet():
    pool = _GroupAdmissionUnavailable({2: "spamblock", 3: "spamblock"})
    rows = await rsel.select_all_active(pool, 1, min_trust_score=0.0,
                                        op_class="group_message")
    assert rows == []


# ── Объяснение отказа ───────────────────────────────────────────────────────

class _ExplainPool:
    async def fetch(self, q, *a):
        if "restriction_events" in q:
            return []
        return [{"id": 1, "acc_status": "spamblock", "is_active": True,
                 "cooldown_until": None, "has_session": True},
                {"id": 2, "acc_status": "spamblock", "is_active": True,
                 "cooldown_until": None, "has_session": True}]


async def test_refusal_explains_which_state_blocked():
    text = await clr.explain_unavailable(_ExplainPool(), 1, "dm")
    assert "2 аккаунта" in text and "спам-блок" in text
    assert await clr.explain_unavailable(_ExplainPool(), 1, "react") == ""


# ── Одиночные операции гигиены ──────────────────────────────────────────────

class _OnePool:
    def __init__(self, st):
        self.st = st

    async def fetchrow(self, q, *a):
        return {"st": self.st, "cd_left": 0}


async def test_single_hygiene_op_runs_on_spamblock():
    from services import op_worker

    assert await op_worker._single_account_parked(
        _OnePool("spamblock"), 7, op_class="leave") is None
    refused = await op_worker._single_account_parked(_OnePool("spamblock"), 7)
    assert refused and refused["status"] == "failed"
    refused = await op_worker._single_account_parked(
        _OnePool("spamblock"), 7, op_class="dm")
    assert refused and "спам-блок" in refused["reason"]


# ── Разметка исполнителей ───────────────────────────────────────────────────

@pytest.mark.parametrize("fn, cls", [
    ("_exec_boost_views", "read"),
    ("_exec_boost_reactions", "react"),
    ("_exec_boost_stories", "read"),
    ("_exec_boost_subscribers", "join"),
    ("_exec_boost_bot_starts", "bot_start"),
    ("_exec_bulk_dm_adhoc", "dm"),
    ("_exec_mass_invite", "invite"),
    ("_exec_ai_comment", "group_message"),
    ("_exec_leave_all_chats", "leave"),
])
def test_executor_declares_its_class(fn, cls):
    from services import op_worker

    src = inspect.getsource(getattr(op_worker, fn))
    assert f'op_class="{cls}"' in src, f"{fn} не объявил класс операции {cls}"
