"""Коллективный разум и команда агентов на ЖИВОЙ базе.

ИИ здесь подменён (`ai_gateway.complete`) — проверяется не модель, а то, что
система делает вокруг неё: что сохраняется, что отбрасывается, что
применяется и сколько раз.

Доказываем:
  1. Сообщения сохраняются только длинные и по одному разу; без отмеченных
     разделов список разрешённых топиков пуст.
  2. Знание без ссылки на исходное сообщение отбрасывается; принятое ложится
     в базу с источниками и авторами, автор попадает в каталог опыта;
     сообщения помечаются разобранными, только если модель ответила.
  3. Ответ /ask: номера источников — только из выданных.
  4. Агент не кладёт одно предложение дважды; применение — ровно один раз;
     закрытие устаревшего объявления реально его закрывает.
  5. «Авто» применяет само только безопасное; планировщик не трогает агента
     без включённых настроек и агента «только по кнопке».
"""
from __future__ import annotations

import asyncio
import json

import pytest

from tests.test_community_builder_deploy_postgres import (  # noqa: F401 — фикстуры
    _run, community, pool,
)


def _fake_ai(monkeypatch, answer):
    from services import ai_gateway
    calls = []

    async def fake(prompt, **kw):
        calls.append(prompt)
        return answer(prompt) if callable(answer) else answer

    monkeypatch.setattr(ai_gateway, "complete", fake)
    return calls


def test_capture_is_selective_and_idempotent(pool, community):
    from services import community_brain as brain
    cid = community["id"]
    assert _run(brain.brain_threads(pool, cid, {})) == set()
    long = "Прогрев аккаунта перед рекламой: три дня активности, потом медленный старт бюджета."
    assert _run(brain.capture(pool, cid, thread_id=5, message_id=1, author_tg=11, author_name="Анна", text=long))
    assert not _run(brain.capture(pool, cid, thread_id=5, message_id=1, author_tg=11, author_name="Анна", text=long))
    assert not _run(brain.capture(pool, cid, thread_id=5, message_id=2, author_tg=11, author_name="Анна", text="ок"))
    assert not _run(brain.capture(pool, cid, thread_id=5, message_id=3, author_tg=11, author_name="Анна",
                                  text="/find " + long))
    assert _run(pool.fetchval("SELECT COUNT(*) FROM cb_brain_messages WHERE community_id=$1", cid)) == 1


def test_extraction_requires_sources_and_feeds_experts(pool, community, monkeypatch):
    from services import community_brain as brain
    from services import community_society as soc
    cid = community["id"]
    _run(soc.touch_member(pool, cid, 11, username="anna", full_name="Анна", joined=True))
    for i, t in enumerate([
        "Как прогревать аккаунт перед запуском рекламы, чтобы не словить ограничение?",
        "Прогрев: три дня обычной активности, потом бюджет с минимальной ставки и рост на 20% в сутки.",
    ], start=10):
        _run(brain.capture(pool, cid, thread_id=None, message_id=i, author_tg=11, author_name="Анна", text=t))
    com = _run(__import__("services.community_builder", fromlist=["x"]).get_community(pool, community["owner_id"], cid))
    _fake_ai(monkeypatch, None)
    assert _run(brain.extract(pool, com)) == []
    assert _run(pool.fetchval("SELECT COUNT(*) FROM cb_brain_messages WHERE community_id=$1 AND processed_at IS NULL",
                              cid)) == 2, "модель молчала — сообщения остаются на разбор"
    body = "Прогрев аккаунта: три дня обычной активности, затем запуск с минимальной ставкой и рост бюджета " \
           "не больше чем на 20% в сутки. Резкий старт чаще всего приводит к ограничениям."
    _fake_ai(monkeypatch, json.dumps([
        {"title": "Прогрев аккаунта перед рекламой", "body": body, "tags": ["реклама"], "sources": [1, 2]},
        {"title": "Выдумка без источника", "body": body, "tags": [], "sources": []},
        {"title": "Источник вне выдачи", "body": body, "tags": [], "sources": [99]},
    ], ensure_ascii=False))
    with pytest.raises(RuntimeError, match="источник|формат"):
        _run(brain.extract(pool, com))
    assert _run(pool.fetchval("SELECT COUNT(*) FROM cb_brain_messages WHERE community_id=$1 AND processed_at IS NULL", cid)) == 2
    _fake_ai(monkeypatch, json.dumps([
        {"title": "Прогрев аккаунта перед рекламой", "body": body, "tags": ["реклама"], "sources": [1, 2]},
    ], ensure_ascii=False))
    cands = _run(brain.extract(pool, com))
    assert [c["title"] for c in cands] == ["Прогрев аккаунта перед рекламой"]
    assert len(cands[0]["sources"]) == 2 and cands[0]["contributors"] == [11]
    assert cands[0]["sources"][0]["link"].startswith("https://t.me/c/")
    art = _run(brain.save_candidate(pool, cid, cands[0]))
    row = _run(pool.fetchrow("SELECT sources, contributors, source FROM cb_kb_articles WHERE id=$1", art["id"]))
    assert row["source"] == "brain" and list(row["contributors"]) == [11]
    assert len(json.loads(row["sources"])) == 2
    ex = _run(brain.experts(pool, cid))
    assert ex and ex[0]["tg_user_id"] == 11 and ex[0]["articles"] == 1


def test_answer_keeps_only_real_citations(pool, community, monkeypatch):
    from services import community_brain as brain
    from services import community_builder as cb
    from services import community_society as soc
    cid = community["id"]
    _run(soc.kb_save(pool, cid, {"title": "Лимиты рассылки ботом",
                                 "body": "Бот отправляет не больше 30 сообщений в секунду всем пользователям."}))
    com = _run(cb.get_community(pool, community["owner_id"], cid))
    _fake_ai(monkeypatch, "Не больше 30 сообщений в секунду [1], а ещё что-то [7].")
    r = _run(brain.answer(pool, com, "какие лимиты рассылки у бота"))
    assert r["found"] and "[1]" in r["answer"] and "[7]" not in r["answer"]
    assert r["used"] == [1]
    assert _run(brain.answer(pool, com, "квантовая гравитация"))["found"] is False


def test_answer_never_cites_the_question_itself(pool, community, monkeypatch):
    """Учёт активности сохраняет входящее сообщение в обсуждения раньше, чем до
    него доходит живой ответ. Без исключения вопрос находил сам себя, и бот
    отвечал эхом: «Задайте … [1]. Источники: 1. Обсуждение: МО»."""
    from services import community_brain as brain
    from services import community_builder as cb
    cid = community["id"]
    q = "Задайте какой-то вопрос по своему направлению в чате, обсудим лимиты рекламы"
    _run(brain.capture(pool, cid, thread_id=None, message_id=777, author_tg=11, author_name="МО", text=q))
    com = _run(cb.get_community(pool, community["owner_id"], cid))
    assert any(f["type"] == "message" for f in _run(brain.search(pool, com, q))), "без исключения находит себя"
    assert _run(brain.search(pool, com, q, exclude_message_id=777)) == []
    calls = _fake_ai(monkeypatch, "Эхо [1].")
    r = _run(brain.answer(pool, com, q, exclude_message_id=777))
    assert r["found"] is False and calls == []


def test_answer_sees_whole_article_not_preview(pool, community, monkeypatch):
    """Модель видела только первые 300 знаков статьи — ответ обрывался там же."""
    from services import community_brain as brain
    from services import community_builder as cb
    from services import community_society as soc
    cid = community["id"]
    body = "Лимиты рассылки ботом. " + "Подробность про лимиты. " * 40 + "Финальное правило: 30 в секунду."
    _run(soc.kb_save(pool, cid, {"title": "Лимиты рассылки ботом", "body": body}))
    com = _run(cb.get_community(pool, community["owner_id"], cid))
    calls = _fake_ai(monkeypatch, "30 в секунду [1].")
    _run(brain.answer(pool, com, "какие лимиты рассылки у бота"))
    assert "Финальное правило: 30 в секунду." in calls[0]


def test_agent_proposals_dedup_and_apply_once(pool, community):
    from services import community_agents as cag
    from services import community_builder as cb
    cid = community["id"]
    lid = _run(pool.fetchval(
        """INSERT INTO cb_listings(community_id, kind, title, body, author_user_id, status, updated_at, created_at)
           VALUES($1,'offer','Старое предложение','текст',5,'published', now()-interval '40 days', now()-interval '40 days')
           RETURNING id""", cid))
    com = _run(cb.get_community(pool, community["owner_id"], cid))
    r1 = _run(cag.run_agent(pool, com, "marketplace_manager"))
    r2 = _run(cag.run_agent(pool, com, "marketplace_manager"))
    assert r1["new"] == 1 and r2["new"] == 0
    act = _run(cag.list_actions(pool, cid, agent="marketplace_manager"))["items"][0]
    assert act["kind"] == "listing_close" and act["can_apply"]
    res = _run(cag.apply_action(pool, com, act["id"]))
    assert res["status"] == "applied" and res["result"] == "объявление закрыто"
    assert _run(cag.apply_action(pool, com, act["id"])) is None, "второе применение ничего не делает"
    assert _run(pool.fetchval("SELECT status FROM cb_listings WHERE id=$1", lid)) == "closed"
    assert _run(cag.reject_action(pool, cid, act["id"])) is False


def test_auto_applies_only_safe_kinds_and_tick_respects_settings(pool, community, monkeypatch):
    from services import community_agents as cag
    from services import community_builder as cb
    cid = community["id"]
    _run(pool.execute(
        """INSERT INTO cb_listings(community_id, kind, title, body, author_user_id, status, updated_at, created_at)
           VALUES($1,'offer','Старое','текст',5,'published', now()-interval '40 days', now()-interval '40 days')""", cid))
    _run(cag.configure(pool, cid, "marketplace_manager", {"enabled": True, "autonomy": "auto", "every_hours": 12}))
    com = _run(cb.get_community(pool, community["owner_id"], cid))
    r = _run(cag.run_agent(pool, com, "marketplace_manager"))
    assert r["new"] == 1 and r["auto_applied"] == 0, "закрытие чужого объявления — не безопасный вид"
    _run(pool.execute("UPDATE cb_communities SET status='deployed' WHERE id=$1", cid))
    _run(pool.execute("UPDATE cb_agents SET last_run_at = now() - interval '2 days' WHERE community_id=$1", cid))
    _fake_ai(monkeypatch, None)
    ran = _run(cag.tick(pool))["ran"]
    assert ran == 1, "запускается только агент с включёнными настройками"
    _run(cag.configure(pool, cid, "marketplace_manager", {"enabled": True, "autonomy": "manual", "every_hours": 12}))
    _run(pool.execute("UPDATE cb_agents SET last_run_at = now() - interval '2 days' WHERE community_id=$1", cid))
    assert _run(cag.tick(pool))["ran"] == 0
    states = {a["key"]: a for a in _run(cag.agents_state(pool, cid))}
    assert len(states) == 9 and states["marketplace_manager"]["autonomy"] == "manual"


def test_reviewed_knowledge_action_is_scoped_and_cannot_apply_other_kinds(pool, community):
    from services import community_agents as cag
    from services import community_builder as cb

    cid = community["id"]
    com = _run(cb.get_community(pool, community["owner_id"], cid))
    cases = (
        ("knowledge_curator", "kb_candidate", "Памятка для новых участников",
         {"title": "Памятка для новых участников", "body": "Поздоровайтесь в общем чате и прочитайте правила."}),
        ("knowledge_curator", "kb_review", "Черновик обновления", {"kb_article_id": 8}),
        ("business_coordinator", "intro", "Отложенный запрос знакомства", {}),
        ("chief_editor", "kb_candidate", "Другой агент", {"title": "Другой агент", "body": "Синтетическая запись."}),
    )
    for agent, kind, title, payload in cases:
        _run(cag.propose(pool, cid, agent, kind, title, payload=payload, dedup_key=f"fixture:{agent}:{kind}"))
    rows = _run(cag.list_actions(pool, cid))["items"]
    ids = {(a["agent_key"], a["kind"]): a["id"] for a in rows}
    for key in (("business_coordinator", "intro"), ("knowledge_curator", "kb_review"),
                ("chief_editor", "kb_candidate")):
        assert _run(cag.apply_action(pool, com, ids[key], knowledge_only=True)) is None
        assert _run(pool.fetchval("SELECT status FROM cb_agent_actions WHERE id=$1", ids[key])) == "proposed"
    action = ids[("knowledge_curator", "kb_candidate")]
    assert _run(cag.apply_action(pool, {**com, "id": -1}, action, knowledge_only=True)) is None
    assert _run(cag.apply_action(pool, com, action, knowledge_only=True))["status"] == "applied"
    assert _run(cag.apply_action(pool, com, action, knowledge_only=True)) is None
    assert _run(pool.fetchval(
        "SELECT count(*) FROM cb_kb_articles WHERE community_id=$1 AND title=$2",
        cid, "Памятка для новых участников",
    )) == 1


@pytest.mark.parametrize("interrupt", ["cancel-after-claim", "error-after-upsert"])
def test_curator_action_and_material_commit_together(pool, community, monkeypatch, interrupt):
    from services import community_agents as cag
    from services import community_brain as brain
    from services import community_society as soc

    async def scenario():
        cid = community["id"]
        title = "Памятка о совместной работе"
        sources = [{"message_id": 31, "author": "Тест"}]
        old = await soc.kb_save(pool, cid, {"title": title, "body": "Предыдущая редакция"})
        await cag.propose(pool, cid, "knowledge_curator", "kb_candidate", title,
                          payload={"title": title, "body": "Проверенная редакция",
                                   "sources": sources, "contributors": [17]},
                          dedup_key="atomic:curator")
        aid = (await cag.list_actions(pool, cid))["items"][0]["id"]

        async def check_pending():
            decision = await pool.fetchrow("SELECT status, result FROM cb_agent_actions WHERE id=$1", aid)
            assert decision["status"] == "proposed" and not decision["result"]
            assert await pool.fetchval("SELECT body FROM cb_kb_articles WHERE id=$1", old["id"]) == "Предыдущая редакция"

        if interrupt == "cancel-after-claim":
            entered = asyncio.Event()

            async def hold(*_):
                entered.set()
                await asyncio.Future()

            with monkeypatch.context() as m:
                m.setattr(brain, "save_candidate", hold)
                task = asyncio.create_task(cag.apply_action(pool, community, aid, knowledge_only=True))
                try:
                    await asyncio.wait_for(entered.wait(), 3)
                    await check_pending()
                finally:
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await task
        else:
            save = soc.kb_save

            async def fail_after_upsert(*args):
                await save(*args)
                raise RuntimeError("injected local fault after article upsert")

            # The older single-card route can compete for this same row.
            fault = None
            with monkeypatch.context() as m:
                m.setattr(soc, "kb_save", fail_after_upsert)
                try:
                    await cag.apply_action(pool, community, aid)
                except RuntimeError as exc:
                    fault = exc
            await check_pending()
            assert fault is not None and "injected local fault" in str(fault)
        await check_pending()

        a, b = await asyncio.wait_for(asyncio.gather(
            cag.apply_action(pool, community, aid, knowledge_only=True),
            cag.apply_action(pool, community, aid),
        ), 5)
        applied, = [row for row in (a, b) if row is not None]
        assert applied["status"] == "applied"
        assert applied["result"] == f"материал базы знаний №{old['id']}"
        row = await pool.fetchrow("SELECT body, sources, contributors FROM cb_kb_articles WHERE id=$1", old["id"])
        assert row["body"] == "Проверенная редакция"
        assert json.loads(row["sources"]) == sources and row["contributors"] == [17]
        assert await pool.fetchval("SELECT result FROM cb_agent_actions WHERE id=$1", aid) == applied["result"]

    _run(scenario())


def test_candidate_replaces_provenance_with_reviewed_revision(pool, community):
    from services import community_brain as brain, community_society as soc
    cid = community["id"]
    title = "Правила работы"
    old = _run(soc.kb_save(pool, cid, {"title": title, "body": "Старая версия", "section_key": "old"}))
    sources = [{"title": "Official documentation", "link": "https://core.telegram.org/bots/api-changelog#november-22-2026"}]
    result = _run(brain.save_candidate(pool, cid, {"title": title, "body": "Подтверждённое изменение",
                  "origin": "public_feed", "section_key": "new", "sources": sources, "contributors": []}))
    assert result["id"] == old["id"]
    assert result["source"] == "public_feed" and result["section_key"] == "new"
    assert result["body"] == "Подтверждённое изменение"
    actual = _run(pool.fetchrow("SELECT source, section_key, sources, contributors FROM cb_kb_articles WHERE id=$1", old["id"]))
    assert actual["source"] == "public_feed" and actual["section_key"] == "new"
    assert json.loads(actual["sources"]) == sources and actual["contributors"] == []
    assert result["sources"] == soc._row(actual)["sources"]


def test_direct_candidate_pool_call_rolls_back_provenance_failure(pool, community, monkeypatch):
    from services import community_brain as brain, community_society as soc
    cid = community["id"]
    old = _run(soc.kb_save(pool, cid, {"title": "Правило", "body": "Старая версия"}))
    save = soc.kb_save
    async def fail(*args):
        await save(*args)
        raise RuntimeError("synthetic write fault")
    monkeypatch.setattr(soc, "kb_save", fail)
    with pytest.raises(RuntimeError, match="synthetic write fault"):
        _run(brain.save_candidate(pool, cid, {"title": "Правило", "body": "Недописанное изменение",
            "origin": "public_feed", "sources": [], "contributors": []}))
    assert _run(pool.fetchval("SELECT body FROM cb_kb_articles WHERE id=$1", old["id"])) == "Старая версия"
