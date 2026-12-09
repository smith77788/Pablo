"""База согласий на живой базе: импорт и сверка «бот / флот / отказ».

Заглушка пула SQL не исполняет, а сверка держится на трёх запросах к чужим
таблицам (bot_users × managed_bots, tg_accounts, contact_opt_out): опечатка в
колонке или типе видна только здесь.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 994051
BOT_ID = 9940510001

_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


async def _cleanup(p):
    await p.execute("DELETE FROM dm_campaigns WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM consent_campaigns WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM consent_campaign_recipients WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM consent_contacts WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM contact_opt_out WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM bot_users WHERE bot_id=$1", BOT_ID)
    await p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID)
    await p.execute("DELETE FROM tg_accounts WHERE owner_id=$1", OWNER)


@pytest.fixture(scope="module")
def pool():
    if not DSN:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    import asyncpg

    async def _mk():
        return await asyncpg.create_pool(DSN, min_size=1, max_size=4)

    try:
        p = _run(_mk())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    _run(_cleanup(p))
    yield p
    _run(_cleanup(p))
    _run(p.close())


def test_import_and_reconcile(pool):
    from services import consent_base as cb
    from services import contact_opt_out

    async def go():
        await pool.execute(
            "INSERT INTO platform_users(user_id, username) VALUES($1,'consent_test') "
            "ON CONFLICT (user_id) DO NOTHING", OWNER)
        await pool.execute(
            "INSERT INTO managed_bots(bot_id, token, username, added_by, is_active) "
            "VALUES($1,'t','consent_test_bot',$2,TRUE)", BOT_ID, OWNER)
        await pool.execute(
            "INSERT INTO bot_users(bot_id, user_id, username) VALUES"
            "($1, 111, NULL), ($1, 222, 'Anna'), ($1, 333, NULL)", BOT_ID)
        await pool.execute(
            "INSERT INTO tg_accounts(owner_id, phone, session_str, added_at, trust_score) VALUES"
            "($1,'+70009940511','s1', now() - interval '30 days', 1.0),"
            "($1,'+70009940512','s2', now() - interval '2 hours', 1.0)", OWNER)
        await contact_opt_out.add(pool, OWNER, "333", reason="тест")

        parsed = cb.parse_rows(
            [["telegram_id", "username", "consent", "source"],
             ["111", "", "да", "бот"],
             ["", "@anna", "да", "бот"],
             ["333", "", "да", "бот"],
             ["", "@boris", "да", "форма"],
             ["", "@gleb", "нет", "форма"]], default_source=None)
        saved = await cb.import_rows(pool, OWNER, parsed["rows"])
        assert saved["saved"] == 4
        # повторный импорт не плодит дублей
        await cb.import_rows(pool, OWNER, parsed["rows"])
        rep = await cb.reconcile(pool, OWNER, "group")
        assert rep["total"] == 4
        assert rep["via_bot"] == 2          # 111 и @anna
        assert rep["opted_out"] == 1        # 333
        assert rep["via_fleet"] == 1        # @boris
        assert rep["fleet"]["accounts"] == 2
        assert rep["fleet"]["daily_capacity"] == 50 + 5
        assert rep["fleet"]["days"] == 1

    _run(go())


def test_campaign_launch_dedup_approve_and_report(pool, monkeypatch):
    from services import bot_api, consent_campaign as cc, operation_bus

    calls = []

    async def fake_call(http, token, method, **params):
        calls.append((method, params))
        if method == "getChat":
            return {"ok": True, "result": {"id": -1009940510, "title": "Клуб"}}
        if method == "createChatInviteLink":
            return {"ok": True, "result": {"invite_link": f"https://t.me/+cons{len(calls)}"}}
        if method == "approveChatJoinRequest":
            return {"ok": True, "result": True}
        return {"ok": False}

    submitted = []

    async def fake_submit(pool_, owner_id, op_type, params, **kw):
        submitted.append((owner_id, op_type, params))
        return 990000 + len(submitted)

    monkeypatch.setattr(bot_api, "_call", fake_call)
    monkeypatch.setattr(operation_bus, "submit", fake_submit)
    monkeypatch.setattr("services.token_vault.decrypt_token", lambda t: "tok")

    async def go():
        # База и подписчики — из прошлого теста: 111 и @anna (222) — ботом,
        # 333 отказался.
        res = await cc.launch(pool, None, OWNER, chat="@club", link_bot_id=BOT_ID,
                              text="Приглашаем в клуб")
        assert res["recipients"] == 2
        assert len(submitted) == 1
        owner, op_type, params = submitted[0]
        assert op_type == "run_broadcast" and owner == OWNER
        assert sorted(params["user_ids"]) == [111, 222]
        assert cc.STOP_HINT in params["text"]
        assert params["buttons"][0]["url"] == res["invite_link"]

        # Повторный запуск в тот же чат никого второй раз не зовёт.
        again = await cc.launch(pool, None, OWNER, chat="@club", link_bot_id=BOT_ID,
                                text="Ещё раз")
        assert again["recipients"] == 0
        assert len(submitted) == 1

        cjr = {"chat": {"id": -1009940510}, "from": {"id": 222, "username": "Anna"},
               "invite_link": {"invite_link": res["invite_link"]}}
        assert await cc.try_auto_approve(pool, None, "tok", cjr) is True
        # Отказавшийся по той же ссылке — не одобряется автоматически.
        cjr_no = dict(cjr, **{"from": {"id": 333}})
        assert await cc.try_auto_approve(pool, None, "tok", cjr_no) is False
        # Чужая ссылка — обычный путь.
        cjr_other = dict(cjr, invite_link={"invite_link": "https://t.me/+other"})
        assert await cc.try_auto_approve(pool, None, "tok", cjr_other) is False

        rep = await cc.report(pool, OWNER)
        first = [r for r in rep if r["id"] == res["campaign_id"]][0]
        assert first["recipients"] == 2 and first["joined"] == 1

        fleet = await cc.fleet_remainder(pool, OWNER)
        assert fleet == ["@boris"]

    _run(go())


def test_consent_from_bot_and_manager_campaign(pool, monkeypatch):
    from services import bot_api, consent_base as cb, consent_campaign as cc
    from services import dm_engine, operation_bus

    async def fake_call(http, token, method, **params):
        if method == "getChat":
            return {"ok": True, "result": {"id": -1009940520, "title": "Клуб 2"}}
        if method == "createChatInviteLink":
            links.append(1)
            return {"ok": True, "result": {"invite_link": f"https://t.me/+mgr{len(links)}"}}
        return {"ok": False}

    submitted, links = [], []

    async def fake_submit(pool_, owner_id, op_type, params, **kw):
        submitted.append((op_type, params))
        return 991000 + len(submitted)

    monkeypatch.setattr(bot_api, "_call", fake_call)
    monkeypatch.setattr(operation_bus, "submit", fake_submit)
    monkeypatch.setattr("services.token_vault.decrypt_token", lambda t: "tok")

    async def go():
        # Согласия — все подписчики бота (кроме отказавшихся в момент рассылки).
        await pool.execute("DELETE FROM consent_contacts WHERE owner_id=$1", OWNER)
        await pool.execute(
            "INSERT INTO bot_users(bot_id, user_id, username) VALUES($1, 444, 'Dina') "
            "ON CONFLICT DO NOTHING", BOT_ID)
        res = await cb.import_from_bot(pool, OWNER, BOT_ID)
        assert res["saved"] == 4  # 111, 222, 333, 444
        src = await pool.fetchval(
            "SELECT source FROM consent_contacts WHERE owner_id=$1 AND target='444'", OWNER)
        assert src == "правила бота @consent_test_bot"

        mgr = await pool.fetchval(
            "SELECT id FROM tg_accounts WHERE owner_id=$1 ORDER BY id LIMIT 1", OWNER)
        out = await cc.launch_manager(pool, None, OWNER, chat="@club2", link_bot_id=BOT_ID,
                                      manager_ids=[mgr], text="Здравствуйте!")
        # 222 (@anna) и 444 (@dina) — с ником; 111 без ника; 333 отказался.
        assert out["recipients"] == 2
        assert out["no_username"] == 1
        op_type, params = submitted[-1]
        assert op_type == "dm_campaign"
        camp = await pool.fetchrow(
            "SELECT text_template, params FROM dm_campaigns WHERE id=$1", params["campaign_id"])
        import json
        p = json.loads(camp["params"]) if isinstance(camp["params"], str) else camp["params"]
        assert p["account_ids"] == [mgr]
        assert sorted(t["user_id"] for t in p["import_list"]) == [222, 444]
        assert "https://t.me/+mgr1" in camp["text_template"]
        assert cc.STOP_HINT in camp["text_template"]

        # Повтор в тот же чат — никому второй раз.
        again = await cc.launch_manager(pool, None, OWNER, chat="@club2", link_bot_id=BOT_ID,
                                        manager_ids=[mgr], text="Ещё раз")
        assert again["recipients"] == 0

        # Чужой аккаунт менеджером назначить нельзя.
        import pytest as _pt
        with _pt.raises(cc.CampaignError):
            await cc.launch_manager(pool, None, OWNER, chat="@club2", link_bot_id=BOT_ID,
                                    manager_ids=[987654321], text="x")

        # ЛС-кампания пишет ТОЛЬКО с назначенных: менеджера нет среди живых —
        # кампания падает с понятной причиной, а не уходит с другого аккаунта.
        async def no_mgr(pool_, owner_id):
            return [{"id": 555555, "session_str": "s"}]
        monkeypatch.setattr("services.flood_engine.get_active_accounts", no_mgr)
        await dm_engine.run_campaign(pool, None, params["campaign_id"])
        st = await pool.fetchval("SELECT status FROM dm_campaigns WHERE id=$1",
                                 params["campaign_id"])
        sent = await pool.fetchval("SELECT COUNT(*) FROM dm_campaign_log WHERE campaign_id=$1",
                                   params["campaign_id"])
        assert st == "failed" and sent == 0

    _run(go())
