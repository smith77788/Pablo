"""Центр решений администратора связывает модули и объясняет выбор."""

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from tests.miniapp_source import api_source, js_function
from services import channel_admin as ca
from services import infra_memory, operation_bus, va_control


def test_plan_audit_finds_duplicate_slots_topics_and_sales_overflow():
    now = datetime.now(UTC)
    plan = [
        {"slot_at": now.isoformat(), "topic": "Одна тема", "pillar": "Продажа"},
        {"slot_at": now.isoformat(), "topic": " одна тема ", "pillar": "Акции"},
    ]
    issues = va_control.audit_plan({"business": {"sales_share": 10}}, plan, [], now)
    assert any("одно время" in issue for issue in issues)
    assert any("повторяются темы" in issue for issue in issues)
    assert any("лимит продающих" in issue for issue in issues)


def test_control_cards_explain_knowledge_sources_accounts_and_learning():
    profile = {"title": "Свежие новости", "topic": "новости", "business": {"goal": "leads"}}
    strategy = {"enabled": False, "business": {}}
    result = va_control.build(
        profile, strategy, [], [], [], [], [], None, [], [], now=datetime.now(UTC),
    )
    by_key = {card["key"]: card for card in result["cards"]}
    assert by_key["knowledge"]["level"] == "warning"
    assert by_key["sources"]["level"] == "warning"
    assert by_key["accounts"]["level"] == "warning"
    assert "минимум две" in by_key["learning"]["detail"]
    assert result["summary"]["total"] == len(result["cards"])
    assert result["summary"]["warnings"] == sum(
        card["level"] == "warning" for card in result["cards"]
    )
    assert 0 <= result["summary"]["score"] <= 100


def test_knowledge_marks_local_and_network_sources_separately():
    profile = {"business": {"facts": "местный факт", "network_role": "discovery"}}
    strategy = {"enabled": True, "destination": "@main", "action": "подписаться",
                "cta_share": 20, "business": {"faq": "общий ответ"}}
    rows = {row["key"]: row for row in va_control.knowledge(profile, strategy)}
    assert rows["facts"]["source"] == "канал"
    assert rows["faq"]["source"] == "общая стратегия"


@pytest.mark.asyncio
async def test_network_actions_do_not_demand_calendar_plan_from_newsrooms():
    pool = AsyncMock()
    pool.fetch.return_value = [
        {"channel_id": 8, "title": "Свежие новости", "topic": "", "project_info": "",
         "brief": {}, "last_error": None, "enabled": True, "review": False,
         "empty_plan": True},
        {"channel_id": 9, "title": "Магазин", "topic": "товары", "project_info": "",
         "brief": {}, "last_error": None, "enabled": True, "review": False,
         "empty_plan": True},
    ]

    actions = await va_control.network_actions(pool, 7)

    assert [item["channel_id"] for item in actions] == ["9"]
    assert actions[0]["reason"] == "Нет будущего плана"


@pytest.mark.asyncio
async def test_eligible_accounts_excludes_shared_health_quarantine(monkeypatch):
    pool = AsyncMock()
    pool.fetch.return_value = [{"id": 11}, {"id": 12}]
    # Карантин спрашивается про весь список одним запросом: раньше здесь был
    # asyncio.gather по запросу на аккаунт, и на большом канале он выедал пул.
    quar = AsyncMock(return_value={12})
    monkeypatch.setattr(infra_memory, "quarantined_accounts", quar)
    assert await va_control.eligible_accounts(pool, 7, 8) == [11]
    assert quar.await_count == 1, "карантин обязан спрашиваться одним запросом"
    assert list(quar.await_args.args[1]) == [11, 12]
    assert quar.await_args.kwargs["strict"] is True
    sql, owner, channel = pool.fetch.call_args.args
    assert "a.owner_id=mc.owner_id" in sql and "a.is_active=TRUE" in sql
    assert (owner, channel) == (7, 8)


@pytest.mark.asyncio
async def test_publish_uses_only_accounts_approved_by_shared_health(monkeypatch):
    pool = AsyncMock()
    allowed = AsyncMock(return_value=[11])
    submit = AsyncMock(return_value=44)
    monkeypatch.setattr(va_control, "eligible_accounts", allowed)
    monkeypatch.setattr(ca, "channel_row", AsyncMock(return_value={"title": "Канал"}))
    monkeypatch.setattr(operation_bus, "submit", submit)

    assert await ca.publish(pool, 7, 8, "текст", "Польза") == 44

    allowed.assert_awaited_once_with(pool, 7, 8)
    payload = submit.await_args.args[3]
    assert payload["account_ids"] == [11]
    assert payload["channel_ids"] == [8]


@pytest.mark.asyncio
async def test_publish_stops_before_queue_when_no_healthy_account(monkeypatch):
    pool = AsyncMock()
    monkeypatch.setattr(va_control, "eligible_accounts", AsyncMock(return_value=[]))
    submit = AsyncMock()
    monkeypatch.setattr(operation_bus, "submit", submit)

    with pytest.raises(ca.ChannelAdminError, match="Нет доступного аккаунта"):
        await ca.publish(pool, 7, 8, "текст", "Польза")
    submit.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked_by", ["memory_cooldown", "quarantine", "pulse_unavailable"])
async def test_unsafe_publish_preserves_draft_without_contacting_telegram(monkeypatch, blocked_by):
    from services import va_links

    pool = AsyncMock()
    draft = {"id": 77, "channel_id": 8, "body": "сохранённый текст",
             "pillar": "Польза", "is_intro": False}
    pool.fetchrow.return_value = draft
    pulse_reads = 0

    async def fetch(sql, *args):
        nonlocal pulse_reads
        if "restriction_events" in sql:
            pulse_reads += 1
            if blocked_by == "pulse_unavailable":
                raise RuntimeError("временный сбой БД")
            return [{"account_id": 11}] if blocked_by == "quarantine" else []
        return [{"id": 11}]

    pool.fetch.side_effect = fetch
    monkeypatch.setattr(infra_memory, "_QUARANTINE_READ_RETRY_DELAY_S", 0)
    monkeypatch.setattr(va_control.flood_engine, "is_account_cooling",
                        lambda _account_id: blocked_by == "memory_cooldown")
    submit = AsyncMock()
    prepare_link = AsyncMock()
    monkeypatch.setattr(operation_bus, "submit", submit)
    monkeypatch.setattr(va_links, "prepare", prepare_link)

    with pytest.raises(ca.PublishSafetyBlocked, match="Попробуйте позже"):
        await ca.publish_draft(pool, 7, 77)

    assert pulse_reads == (2 if blocked_by == "pulse_unavailable" else 1)
    submit.assert_not_awaited()
    prepare_link.assert_not_awaited()
    query, draft_id, owner_id = pool.execute.await_args.args
    assert "status='pending', decided_at=NULL" in query
    assert "owner_id=$2" in query and "op_id IS NULL" in query
    assert (draft_id, owner_id) == (77, 7)


@pytest.mark.asyncio
async def test_invite_decoration_never_uses_fallback_account_for_restricted_target(monkeypatch):
    from services import account_manager, va_links

    pool = AsyncMock()
    pool.fetch.side_effect = [
        [{"id": 11}],  # target channel's only registered account
        [{"account_id": 11}],  # confirmed quarantine
    ]
    monkeypatch.setattr(ca, "get_admin", AsyncMock(return_value={"lead_contact": "@main_channel"}))
    monkeypatch.setattr(va_links, "resolve_target", AsyncMock(return_value={"channel_id": 9}))
    export = AsyncMock()
    monkeypatch.setattr(account_manager, "export_tracked_invite", export)

    original = "Наш канал @main_channel"
    assert await va_links.prepare(pool, 7, 8, original, "Польза") == (original, None)
    assert pool.fetch.await_count == 2
    export.assert_not_awaited()
    pool.fetchrow.assert_not_awaited()


@pytest.mark.asyncio
async def test_network_actions_prioritize_errors_then_owner_review():
    pool = AsyncMock()
    pool.fetch.return_value = [
        {"channel_id": 1, "title": "Первый", "last_error": "нет прав", "review": False,
         "enabled": True, "empty_plan": False},
        {"channel_id": 2, "title": "Второй", "last_error": None, "review": True,
         "enabled": True, "empty_plan": False},
        {"channel_id": 3, "title": "Третий", "last_error": None, "review": False,
         "enabled": True, "empty_plan": True},
    ]
    actions = await va_control.network_actions(pool, 77)
    assert [a["reason"] for a in actions] == [
        "Ошибка работы: нет прав", "Черновики ждут решения", "Нет будущего плана",
    ]
    assert pool.fetch.call_args.args[1:] == (77,)


def test_interface_connects_control_cards_network_actions_and_safe_rollback():
    root = Path(__file__).resolve().parents[1]
    js = (root / "mini_app/screens/va_admin.js").read_text(encoding="utf-8")
    api = api_source()
    network = js_function("_vaNetworkHtml")
    control = js_function("_vaControlHtml")

    assert "n.next_actions" in network
    assert "n.next_actions" not in control
    assert "openHealth()" in control and "openOps()" in control
    assert "openEditorialRules(_vaCid)" in control and "openVaStrategy()" in control
    assert "vaRollbackLearning" in control
    assert "control.summary" in control and "Проверки без предупреждений" in control
    assert "/learning/rollback" in js and "/learning/rollback" in api
