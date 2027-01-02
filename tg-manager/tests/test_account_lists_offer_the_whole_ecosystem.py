"""Списки аккаунтов с галочками предлагают всю экосистему (ТЗ 27.05, раздел 05).

Массовое вступление и выход из чатов, разовая рассылка в ЛС, массовый
инвайт и прогрев брали аккаунты
только галочками в списке, который доехал в экран (не больше тысячи строк,
обычно первые двести). Теперь над списком есть выбор «Все живые аккаунты
экосистемы», и запуск уходит с account_select: сервер разворачивает его тем же
решателем, что считает число в подтверждении (services/target_sets.py).

Жалобы (mass_report) этот выбор не получают намеренно: массовые жалобы не
наращиваются.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

from services import target_sets as ts

ROOT = Path(__file__).resolve().parents[1]
PICKER = (ROOT / "mini_app/screens/account_picker.js").read_text(encoding="utf-8")
PRESENCE = (ROOT / "mini_app/screens/app_presence.js").read_text(encoding="utf-8")
HTML = (ROOT / "mini_app/index.html").read_text(encoding="utf-8")
INVITE = (ROOT / "mini_app/screens/invite.js").read_text(encoding="utf-8")
CAMPAIGNS = (ROOT / "mini_app/screens/app_campaigns.js").read_text(encoding="utf-8")


def _fn(src: str, name: str) -> str:
    m = re.search(r"^(?:async )?function " + re.escape(name) + r"\s*\(", src, re.M)
    assert m, f"функция {name} не найдена"
    i = src.index("{", m.end() - 1)
    depth = 0
    for j in range(i, len(src)):
        depth += {"{": 1, "}": -1}.get(src[j], 0)
        if depth == 0:
            return src[m.start(): j + 1]
    raise AssertionError(name)


def test_the_payload_sends_the_ecosystem_or_the_marked_ids_never_both():
    body = _fn(PICKER, "accPickerPayload")
    assert "account_select: accPickerSelect(eco)" in body
    assert "account_ids: ids" in body
    sel = _fn(PICKER, "accPickerSelect")
    assert "kind: 'account'" in sel and "filter: 'active'" in sel and "ecosystem" in sel


def test_the_count_in_the_confirmation_comes_from_the_same_resolver():
    body = _fn(PICKER, "accPickerScoped")
    assert "accPickerEcoCount(a, w)" in body
    count = _fn(PICKER, "accPickerEcoCount")
    assert "/api/miniapp/targets/resolve" in count and "accPickerSelect(eco)" in count
    eco = _fn(PICKER, "accPickerEco")
    assert "scopeCount" in eco and "ещё считается" in eco, "пока число не посчитано, запуск не должен идти вслепую"


def test_mass_join_and_leave_and_adhoc_dm_launch_with_the_shared_choice():
    join = _fn(PRESENCE, "submitMassMembership")
    assert "accPickerPayload('mjAccounts', accIds)" in join
    assert "account_ids: accIds" not in join
    assert "accPickerEco('mjAccounts')" in join
    dm = _fn(PRESENCE, "submitDmAdhoc")
    assert "accPickerPayload('mjAccounts', accIds)" in dm
    assert "account_ids: accIds" not in dm
    assert "accPickerScoped('mjAccounts', _massOpsLoadAccs)" in HTML


def test_mass_complaints_do_not_get_ecosystem_scale():
    report = _fn(PRESENCE, "submitMassReport")
    assert "accPickerPayload" not in report and "account_ids: accIds" in report


def test_the_active_slice_of_an_ecosystem_resolves_through_the_account_list_condition():
    class Pool:
        def __init__(self):
            self.calls = []

        async def fetchval(self, sql, *args):
            self.calls.append((sql, args))
            return 1

        async def fetch(self, sql, *args):
            self.calls.append((sql, args))
            return [{"id": 3}, {"id": 4}]

    pool = Pool()
    sel = {"kind": "account", "slice": {"filter": "active"}, "ecosystem": 9}
    ids = asyncio.new_event_loop().run_until_complete(ts.resolve(pool, 7, sel))
    assert ids == [3, 4]
    sql, _ = pool.calls[-1]
    assert "ecosystem_members" in sql


def test_mass_invite_takes_the_whole_ecosystem_and_says_so_in_the_confirmation():
    assert "accPickerScoped('massInviteAccsWrap', _invLoadAccs)" in INVITE
    launch = _fn(INVITE, "submitMassInvite")
    assert "accPickerPayload('massInviteAccsWrap', checked)" in launch
    assert "все живые аккаунты экосистемы" in launch
    assert "accPickerEco('massInviteAccsWrap')" in launch


def test_warmup_takes_the_whole_ecosystem_within_the_server_limit():
    assert "accPickerScoped('warmupAccSel', _warmupLoadAccs)" in CAMPAIGNS
    launch = _fn(CAMPAIGNS, "submitWarmup")
    assert "accPickerPayload('warmupAccSel', ids)" in launch
    # Предел одного запроса считается по числу экосистемы, а не по отметкам.
    assert "nAcc > WARMUP_MANY_MAX" in launch


def test_campaign_chats_branch_takes_the_whole_ecosystem():
    assert "accPickerScoped('ucAccounts', _ucLoadAccs)" in CAMPAIGNS
    spec = _fn(CAMPAIGNS, "_ucSpec")
    assert "account_select: accPickerSelect(eco)" in spec
    launch = _fn(CAMPAIGNS, "launchUniCampaign")
    # Подтверждение и проверки считают аккаунты экосистемы, а не отметки.
    assert "accPickerEco('ucAccounts')" in launch


def test_campaign_resolves_the_ecosystem_into_accounts_before_the_plan(monkeypatch):
    from services import campaign_hub, target_sets

    seen = {}

    async def fake_resolve(pool, owner_id, sel):
        seen["sel"] = sel
        return [11, 12, 13]

    monkeypatch.setattr(target_sets, "resolve", fake_resolve)
    spec = {"content": {"text": "hi"}, "targets": {"chats": {
        "enabled": True,
        "account_select": {"kind": "account", "slice": {"filter": "active"}, "ecosystem": 5}}}}
    out = asyncio.run(campaign_hub.resolve_account_selects(None, 7, spec))
    assert seen["sel"]["ecosystem"] == 5
    assert out["targets"]["chats"]["acc_ids"] == [11, 12, 13]
    assert "account_select" not in out["targets"]["chats"]
    ops = campaign_hub.plan_campaign(out)
    assert [o["params"]["acc_id"] for o in ops] == [11, 12, 13]
    # Исходный спек не тронут.
    assert "acc_ids" not in spec["targets"]["chats"]


def test_campaign_refuses_an_empty_or_doubled_account_choice(monkeypatch):
    import pytest
    from services import campaign_hub, target_sets

    async def none(pool, owner_id, sel):
        return []

    monkeypatch.setattr(target_sets, "resolve", none)
    sel = {"kind": "account", "slice": {"filter": "active"}, "ecosystem": 5}
    with pytest.raises(campaign_hub.CampaignSpecError):
        asyncio.run(campaign_hub.resolve_account_selects(None, 7, {
            "targets": {"chats": {"enabled": True, "account_select": sel}}}))
    with pytest.raises(campaign_hub.CampaignSpecError):
        asyncio.run(campaign_hub.resolve_account_selects(None, 7, {
            "targets": {"chats": {"enabled": True, "account_select": sel, "acc_ids": [1]}}}))
