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
    assert 5 not in kept                             # «спасибо» без ответов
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
    assert r1["added"] == 5 and r1["messages_total"] == 5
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
    assert pending == 4                               # одиночный вопрос без ответа снят, остальное ждёт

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
    from services import community_agents as ag
    from services import community_brain_import as bi
    cid = community["id"]
    _run(bi.import_export(pool, cid, _export()))
    answer = json.dumps([{"title": "Прогрев аккаунта перед рекламой", "body": "Три дня обычной "
                          "активности, затем бюджет с минимальной ставки и рост примерно на 20% в сутки.",
                          "tags": ["прогрев"], "kind": "howto", "sources": [1, 2]}], ensure_ascii=False)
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
