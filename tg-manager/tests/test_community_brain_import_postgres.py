"""Импорт истории чужого чата в «Коллективный разум» — разбор и ЖИВАЯ база.

ИИ подменён (`ai_gateway.complete`): проверяется не модель, а то, что
система делает вокруг неё.

Доказываем:
  1. Экспорт Telegram Desktop разбирается: текст из сущностей склеивается,
     служебные сообщения и медиа без подписи отброшены, экспорт всего
     аккаунта отклоняется с понятной причиной.
  2. Нити: ответ на корень темы форума не склеивает всю тему в одну нить;
     цепочка ответов — одна нить; одиночки делятся по паузам.
  3. Повторный импорт того же чата ничего не дублирует.
  4. Имена авторов не хранятся и не уходят модели; знание без источника
     отбрасывается; нить помечается разобранной, только если модель ответила.
  5. Куратор знаний предлагает импортированное знание владельцу один раз,
     а применение кладёт его в базу знаний с пометкой «импорт».
"""
from __future__ import annotations

import json

from tests.test_community_builder_deploy_postgres import (  # noqa: F401 — фикстуры
    _run, community, pool,
)


def _export():
    return {
        "name": "Клуб арбитражников", "type": "private_supergroup", "id": 1777000123,
        "messages": [
            {"id": 1, "type": "service", "action": "topic_created", "title": "Прогрев",
             "date": "2024-03-01T10:00:00", "date_unixtime": "1709287200"},
            {"id": 2, "type": "message", "date_unixtime": "1709287300", "from": "Анна Секретная",
             "from_id": "user111", "reply_to_message_id": 1,
             "text": ["Как прогревать ", {"type": "bold", "text": "новый аккаунт"}, " перед рекламой?"]},
            {"id": 3, "type": "message", "date_unixtime": "1709287400", "from": "Борис Тайный",
             "from_id": "user222", "reply_to_message_id": 2,
             "text": "Три дня обычной активности, потом бюджет с минимальной ставки и рост на 20% в сутки."},
            {"id": 4, "type": "message", "date_unixtime": "1709287500", "from": "Анна Секретная",
             "from_id": "user111", "reply_to_message_id": 1, "text": "Ещё вопрос в теме: какие прокси берёте?"},
            {"id": 5, "type": "message", "date_unixtime": "1709287600", "from": "Борис Тайный",
             "from_id": "user222", "reply_to_message_id": 1, "text": "спасибо"},
            {"id": 6, "type": "message", "date_unixtime": "1709287700", "from": "Вера",
             "from_id": "user333", "photo": "(File not included)", "text": ""},
            {"id": 7, "type": "service", "action": "pin_message", "date_unixtime": "1709287800", "text": ""},
            {"id": 8, "type": "message", "date_unixtime": "1709300000", "from": "Вера",
             "from_id": "user333", "text": "Кто-нибудь пробовал запускать рекламу на новых каналах без истории?"},
            {"id": 9, "type": "message", "date_unixtime": "1709300100", "from": "Борис Тайный",
             "from_id": "user222", "text": "Пробовал, модерация режет первые два дня, потом нормально идёт."},
        ],
    }


# ── Разбор (без базы) ────────────────────────────────────────────────────────

def test_parse_export_flattens_and_skips_service_and_media():
    from services import community_brain_import as bi
    p = bi.parse_export(_export())
    ids = [m["id"] for m in p["messages"]]
    assert p["title"] == "Клуб арбитражников" and p["ext_chat_id"] == 1777000123
    assert 6 not in ids and 7 not in ids            # медиа без подписи и служебное
    assert 1 in ids and p["messages"][0]["topic_root"]
    m2 = next(m for m in p["messages"] if m["id"] == 2)
    assert m2["text"] == "Как прогревать новый аккаунт перед рекламой?"
    assert "Анна" not in json.dumps([m["author"] for m in p["messages"]], ensure_ascii=False)


def test_full_account_export_is_rejected():
    import pytest
    from services import community_brain_import as bi
    with pytest.raises(ValueError, match="всего аккаунта"):
        bi.parse_export({"chats": {"list": []}})


def test_threads_do_not_glue_whole_topic():
    from services import community_brain_import as bi
    kept = {m["id"]: m for m in bi.build_threads(bi.parse_export(_export())["messages"])}
    assert 5 in kept                                 # короткие ответы тоже часть истории
    assert kept[2]["thread_key"] == kept[3]["thread_key"]       # вопрос и ответ — одна нить
    assert kept[4]["thread_key"] != kept[2]["thread_key"]       # другое сообщение темы — не та нить
    assert kept[2]["topic"] == 1 and kept[3]["topic"] == 1 and kept[4]["topic"] == 1
    assert kept[8]["thread_key"] == kept[9]["thread_key"]       # 100 секунд — один разговор
    assert kept[8]["topic"] is None


def test_loose_messages_split_by_pause():
    from services import community_brain_import as bi
    msgs = [bi.norm_message(mid=i, date=1_700_000_000 + i * 600 + (7200 if i > 2 else 0),
                            author=f"u{i}", text="достаточно длинная реплика номер %d" % i) for i in range(1, 5)]
    kept = {m["id"]: m for m in bi.build_threads(msgs)}
    assert kept[1]["thread_key"] == kept[2]["thread_key"]
    assert kept[3]["thread_key"] != kept[2]["thread_key"]


def test_match_dialog_by_title():
    from types import SimpleNamespace as NS
    from services import community_brain_import as bi
    ds = [NS(name="Клуб арбитражников", entity=NS(id=1, username=None, title="Клуб арбитражников")),
          NS(name="Арбитраж новости", entity=NS(id=2, username="arbnews", title="Арбитраж новости"))]
    assert bi.match_dialog(ds, "клуб арбитражников").entity.id == 1
    assert bi.match_dialog(ds, "@arbnews").entity.id == 2
    assert bi.match_dialog(ds, "арбитраж") is None    # два кандидата — не угадываем
    assert bi.match_dialog(ds, "клуб").entity.id == 1


# ── Живая база ───────────────────────────────────────────────────────────────

def _fake_ai(monkeypatch, answer):
    from services import ai_gateway
    calls = []

    async def fake(prompt, **kw):
        calls.append(prompt)
        return answer(prompt) if callable(answer) else answer

    monkeypatch.setattr(ai_gateway, "complete", fake)
    return calls


def test_import_is_idempotent(pool, community):
    from services import community_brain_import as bi
    cid = community["id"]
    r1 = _run(bi.import_export(pool, cid, json.dumps(_export(), ensure_ascii=False)))
    assert r1["added"] == 6 and r1["messages_total"] == 6
    r2 = _run(bi.import_export(pool, cid, _export()))
    assert r2["added"] == 0 and r2["source_id"] == r1["source_id"]
    srcs = _run(bi.list_sources(pool, cid))
    assert len(srcs) == 1 and srcs[0]["threads_pending"] == srcs[0]["threads_total"] == 3
    names = _run(pool.fetchval("SELECT string_agg(author_key, ',') FROM cb_brain_imported i "
                               "JOIN cb_brain_sources s ON s.id=i.source_id WHERE s.community_id=$1", cid))
    assert "user111" not in names


def test_extraction_anonymous_sourced_and_retry_safe(pool, community, monkeypatch):
    from services import community_brain_import as bi
    cid = community["id"]
    _run(bi.import_export(pool, cid, _export()))

    _fake_ai(monkeypatch, None)                     # модель недоступна
    assert _run(bi.extract_imported(pool, community)) == []
    pending = _run(pool.fetchval(
        "SELECT COUNT(*) FROM cb_brain_imported i JOIN cb_brain_sources s ON s.id=i.source_id "
        "WHERE s.community_id=$1 AND processed_at IS NULL", cid))
    assert pending == 6                               # при сбое ни одна реплика не теряется

    answer = json.dumps([
        {"title": "Прогрев аккаунта перед рекламой", "body": "Три дня обычной активности, затем бюджет "
         "с минимальной ставки и рост примерно на 20% в сутки — так аккаунт реже ловит ограничения.",
         "tags": ["прогрев"], "kind": "howto", "sources": [1, 2]},
        {"title": "Выдумка без источника", "body": "x" * 120, "kind": "insight", "sources": []},
    ], ensure_ascii=False)
    calls = _fake_ai(monkeypatch, answer)
    cands = _run(bi.extract_imported(pool, community))
    assert len(calls) == 1
    assert "Анна" not in calls[0] and "Борис" not in calls[0] and "У1" in calls[0]
    assert [c["title"] for c in cands] == ["Прогрев аккаунта перед рекламой"]
    c = cands[0]
    assert c["origin"] == "import" and c["contributors"] == []
    assert all(s["link"] == "" and s["archive"] == "Клуб арбитражников" for s in c["sources"])
    assert _run(bi.extract_imported(pool, community)) == []   # всё разобрано


def test_curator_proposes_once_and_apply_saves(pool, community, monkeypatch):
    from services import community_agents as ag, ai_gateway
    from services import community_brain_import as bi
    cid = community["id"]
    _run(bi.import_export(pool, cid, _export()))
    answer = json.dumps([{"title": "Прогрев аккаунта перед рекламой", "body": "Три дня обычной "
                          "активности, затем бюджет с минимальной ставки и рост примерно на 20% в сутки.",
                          "tags": ["прогрев"], "kind": "howto", "sources": [1, 2]}], ensure_ascii=False)
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: True)  # synthetic local model only
    _fake_ai(monkeypatch, answer)
    _run(ag._knowledge_curator(pool, community))
    rows = _run(pool.fetch("SELECT id FROM cb_agent_actions WHERE community_id=$1 AND kind='kb_candidate'", cid))
    assert len(rows) == 1
    _run(pool.execute("UPDATE cb_brain_imported SET processed_at=NULL"))
    _run(ag._knowledge_curator(pool, community))         # повтор того же знания — без копии
    assert _run(pool.fetchval("SELECT COUNT(*) FROM cb_agent_actions WHERE community_id=$1 "
                              "AND kind='kb_candidate'", cid)) == 1
    res = _run(ag.apply_action(pool, community, rows[0]["id"]))
    assert res is not None
    art = _run(pool.fetchrow("SELECT source, sources FROM cb_kb_articles WHERE community_id=$1", cid))
    assert art["source"] == "import"
    assert json.loads(art["sources"])[0]["archive"] == "Клуб арбитражников"


def test_export_validation_rejects_invalid_before_storage():
    import pytest
    from services import community_brain_import as bi
    for bad in ({}, {"messages": []}, dict(_export(), id=True),
                dict(_export(), messages=[_export()["messages"][1]] * 2),
                dict(_export(), messages=[dict(_export()["messages"][1], text="bad\u0000text")]),
                dict(_export(), messages=[dict(_export()["messages"][1], text="bad\ud800")])):
        with pytest.raises(ValueError):
            bi.prepare_export(bad)


def test_full_text_survives_storage_and_bounded_pages(pool, community, monkeypatch):
    from services import community_brain_import as bi
    text = "Начало " + "длинный текст " * 4000 + " КОНЕЦ_АРХИВА"
    export = dict(_export(), messages=[dict(_export()["messages"][1], reply_to_message_id=None, text=text)])
    result = _run(bi.import_export(pool, community["id"], export))
    saved = _run(pool.fetchval("SELECT text FROM cb_brain_imported WHERE source_id=$1", result["source_id"]))
    assert saved == text
    calls = _fake_ai(monkeypatch, "[]")
    _run(bi.extract_imported(pool, community))
    assert len(calls) > 1 and "КОНЕЦ_АРХИВА" in calls[-1]
    assert _run(pool.fetchval("SELECT count(*) FROM cb_brain_imported WHERE source_id=$1 AND processed_at IS NULL",
                              result["source_id"])) == 0
    # Every original character is covered by non-context chunks, with bounded pages.
    rows = [{"id": 1, "text": text, "ext_message_id": 2, "author_key": "u", "is_post": False}]
    batches = bi._pack([("thread", rows)])
    recovered = "".join(m["text"] for batch in batches for _, ms in batch for m in ms if not m.get("_context"))
    assert recovered == text
    assert all(sum(len(m["text"]) + 80 for _, ms in batch for m in ms) <= bi.BATCH_CHARS for batch in batches)


def test_model_failure_resumes_without_repeating_committed_batches(pool, community, monkeypatch):
    from services import community_brain_import as bi
    from services import ai_gateway
    export = dict(_export(), messages=[dict(_export()["messages"][1], text="".join(("SEGMENT_%03d " % i).ljust(3000, str(i % 10)) for i in range(10)))])
    result = _run(bi.import_export(pool, community["id"], export))
    calls = []
    async def fail_second(prompt, **kwargs):
        calls.append(prompt)
        return "[]" if len(calls) == 1 else None
    monkeypatch.setattr(ai_gateway, "complete", fail_second)
    _run(bi.extract_imported(pool, community))
    assert len(calls) == 2
    assert _run(pool.fetchval("SELECT count(*) FROM cb_brain_imported WHERE source_id=$1 AND processed_at IS NULL",
                              result["source_id"])) == 1
    retry = _fake_ai(monkeypatch, "[]")
    _run(bi.extract_imported(pool, community))
    assert calls[0] not in retry and calls[1] in retry
    assert _run(pool.fetchval("SELECT count(*) FROM cb_brain_imported WHERE source_id=$1 AND processed_at IS NULL",
                              result["source_id"])) == 0


def test_candidate_and_progress_rollback_together(pool, community, monkeypatch):
    import pytest
    from services import community_brain_import as bi, community_agents as ag
    result = _run(bi.import_export(pool, community["id"], _export()))
    _fake_ai(monkeypatch, json.dumps([{"title": "Подтверждённый материал", "body": "проверенные знания " * 12,
                                     "kind": "howto", "sources": [1, 2]}]))
    original = ag.propose
    async def fail_marker(conn, cid, agent, *args, **kwargs):
        if agent == bi._PROGRESS_AGENT:
            raise RuntimeError("simulated transaction failure")
        return await original(conn, cid, agent, *args, **kwargs)
    monkeypatch.setattr(ag, "propose", fail_marker)
    with pytest.raises(RuntimeError, match="simulated"):
        _run(bi.extract_imported(pool, community))
    assert _run(pool.fetchval("SELECT count(*) FROM cb_agent_actions WHERE community_id=$1", community["id"])) == 0
    assert _run(pool.fetchval("SELECT count(*) FROM cb_brain_imported WHERE source_id=$1 AND processed_at IS NULL",
                              result["source_id"])) == 6


def test_held_archive_not_visible_to_old_or_new_worker(pool, community, monkeypatch):
    from services import community_brain_import as bi
    result = _run(bi.import_export(pool, community["id"], _export(), hold=True))
    assert _run(pool.fetchval("SELECT count(*) FROM cb_brain_imported WHERE source_id=$1 AND processed_at IS NULL",
                              result["source_id"])) == 0
    assert _run(bi.list_sources(pool, community["id"]))[0]["messages_pending"] == 6
    assert not _run(bi.list_sources(pool, community["id"]))[0]["ready"]
    calls = _fake_ai(monkeypatch, "[]")
    assert _run(bi.extract_imported(pool, community)) == [] and not calls


def test_approved_knowledge_drives_plan_and_draft(pool, community, monkeypatch):
    from services import community_society as soc, community_ai as cai
    article = _run(soc.kb_save(pool, community["id"], {
        "title": "Архив: настройка сообщества", "body": "Проверенный ответ из одобренного архива." * 10}))
    _fake_ai(monkeypatch, None)
    plan = _run(cai.content_plan(pool, community, {}, days=2))
    assert len(plan) == 2
    assert all(p["kb_article_id"] == article["id"] and p["topic"] == article["title"] for p in plan)
    calls = _fake_ai(monkeypatch, "Материал для сообщества\nТекст ответа по одобренной базе знаний.")
    draft = _run(cai.generate_draft(pool, community, "discussion",
                                  section_key=plan[0]["section_key"], topic=plan[0]["topic"],
                                  kb_article_id=plan[0]["kb_article_id"]))
    assert article["body"] in calls[0]
    assert draft["status"] == "draft"
    assert any(s["source"] == "База знаний" and s["title"] == article["title"] for s in draft["sources"])


def test_deletion_during_model_stops_remaining_batches(pool, community, monkeypatch):
    from services import community_brain_import as bi, ai_gateway
    source = _run(bi.import_export(pool, community["id"], dict(_export(), messages=[
        dict(_export()["messages"][1], text="a" * 30000)])))
    calls = []
    async def delete_during_first(prompt, **kw):
        calls.append(prompt)
        await pool.execute("DELETE FROM cb_brain_sources WHERE id=$1", source["source_id"])
        return "[]"
    monkeypatch.setattr(ai_gateway, "complete", delete_during_first)
    assert _run(bi.extract_imported(pool, community)) == []
    assert len(calls) == 1
    assert _run(pool.fetchval("SELECT count(*) FROM cb_agent_actions WHERE community_id=$1", community["id"])) == 0


def test_same_heading_in_long_post_keeps_distinct_knowledge(pool, community, monkeypatch):
    from services import community_brain_import as bi
    _run(bi.import_export(pool, community["id"], dict(_export(), messages=[
        dict(_export()["messages"][1], text="a" * 30000)])))
    counter = [0]
    def answer(prompt):
        counter[0] += 1
        return json.dumps([{"title": "Практические рекомендации",
                            "body": ("Разное знание из части %d. " % counter[0]) * 8,
                            "kind": "howto", "sources": [1]}])
    _fake_ai(monkeypatch, answer)
    candidates = _run(bi.extract_imported(pool, community))
    assert counter[0] > 1 and len(candidates) == counter[0]
    assert len({c["body"] for c in candidates}) == counter[0]
    assert _run(pool.fetchval("SELECT count(*) FROM cb_agent_actions WHERE community_id=$1 AND kind='kb_candidate'",
                              community["id"])) == counter[0]


def test_concurrent_extractors_commit_once(pool, community, monkeypatch):
    import asyncio
    from services import community_brain_import as bi
    _run(bi.import_export(pool, community["id"], _export()))
    _fake_ai(monkeypatch, json.dumps([{"title": "Один кандидат",
        "body": "Содержательный ответ с проверенным источником. " * 8, "kind": "howto", "sources": [1, 2]}]))
    async def both():
        return await asyncio.gather(bi.extract_imported(pool, community), bi.extract_imported(pool, community))
    results = _run(both())
    assert sum(len(x) for x in results) == 1
    assert _run(pool.fetchval("SELECT count(*) FROM cb_agent_actions WHERE community_id=$1 AND kind='kb_candidate'",
                              community["id"])) == 1


def test_archive_pass_is_bounded_and_resumes_all_remaining_chunks(pool, community, monkeypatch):
    from services import community_brain_import as bi
    text = "".join(("PART_%03d " % i).ljust(3000, str(i % 10)) for i in range(30))
    source = _run(bi.import_export(pool, community["id"], dict(_export(), messages=[
        dict(_export()["messages"][1], text=text)])))
    calls = _fake_ai(monkeypatch, "[]")
    remaining = lambda: _run(pool.fetchval(
        "SELECT count(*) FROM cb_brain_imported WHERE source_id=$1 AND processed_at IS NULL", source["source_id"]))
    rounds = 0
    while remaining():
        before = len(calls)
        _run(bi.extract_imported(pool, community, max_batches=2))
        assert 0 < len(calls) - before <= 2
        rounds += 1
        assert rounds < 20
    assert rounds > 1 and len(calls) == len(set(calls))


def test_curator_self_starts_local_review_without_hot_retry(pool, community, monkeypatch):
    """Куратор готовит локальные предложения, сохраняя ожидающие тексты,
    и не запускает частые повторы при отсутствии локальной модели."""
    from services import community_agents as cag
    from services import community_brain_import as bi
    cid = community["id"]
    _run(pool.execute("UPDATE cb_communities SET status='deployed' WHERE id=$1", cid))

    # Архив на удержании (hold) НЕ запускает разбор: ждёт разрешения владельца.
    _run(bi.import_export(pool, cid, _export(), hold=True))
    calls = _fake_ai(monkeypatch, None)
    assert _run(cag.tick(pool))["ran"] == 0
    assert _run(pool.fetchrow("SELECT 1 FROM cb_agents WHERE community_id=$1 "
                              "AND agent_key='knowledge_curator'", cid)) is None

    # Разрешаем архив (как делает ручка resume) → куратор заводится сам и бежит.
    _run(pool.execute("UPDATE cb_brain_imported SET processed_at=NULL WHERE processed_at='infinity'"))
    assert _run(cag.tick(pool))["ran"] >= 1
    row = _run(pool.fetchrow("SELECT enabled, autonomy FROM cb_agents WHERE community_id=$1 "
                             "AND agent_key='knowledge_curator'", cid))
    assert row and row["enabled"] and row["autonomy"] == "review" and not calls

    # Модель была недоступна — нити остались неразобранными, разбор продолжается.
    pend = _run(pool.fetchval("SELECT COUNT(*) FROM cb_brain_imported i JOIN cb_brain_sources s "
                              "ON s.id=i.source_id WHERE s.community_id=$1 AND processed_at IS NULL", cid))
    assert pend >= 2
    assert _run(cag.tick(pool))["ran"] == 0        # в пределах окна вычёрпывания — не дёргаем

    # Через три минуты снова пора — срок минутами, а не 12 часов.
    _run(pool.execute("UPDATE cb_agents SET last_run_at = now() - interval '3 minutes' "
                      "WHERE community_id=$1 AND agent_key='knowledge_curator'", cid))
    assert _run(cag.tick(pool))["ran"] == 0 and not calls

    # Владелец перевёл «только по кнопке» — по расписанию не ходит даже при архиве.
    _run(cag.configure(pool, cid, "knowledge_curator", {"enabled": True, "autonomy": "manual", "every_hours": 12}))
    _run(pool.execute("UPDATE cb_agents SET last_run_at = now() - interval '1 day' "
                      "WHERE community_id=$1 AND agent_key='knowledge_curator'", cid))
    assert _run(cag.tick(pool))["ran"] == 0
