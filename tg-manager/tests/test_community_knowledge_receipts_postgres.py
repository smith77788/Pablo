"""Synthetic content and isolated DB: a knowledge proposal and its receipt are atomic."""
import json

import pytest

from tests.test_community_builder_deploy_postgres import _run, community, pool  # noqa: F401


def add_message(pool, community, message_id=1):
    from services import community_brain as brain
    assert _run(brain.capture(pool, community["id"], thread_id=None, message_id=message_id,
                              author_tg=11, author_name="Synthetic",
                              text="Описание тестовой памятки по организации документации в сообществе."))


def pending(pool, community):
    return _run(pool.fetchval("SELECT count(*) FROM cb_brain_messages WHERE community_id=$1 AND processed_at IS NULL",
                              community["id"]))


def proposals(pool, community):
    return _run(pool.fetchval("SELECT count(*) FROM cb_agent_actions WHERE community_id=$1 AND kind='kb_candidate'",
                              community["id"]))


@pytest.mark.parametrize("reply", ["invalid response", '{"error":"unavailable"}', '[{"title":"Нет основания","body":"Текст","sources":[999]}]'])
def test_invalid_result_is_not_a_processing_receipt(pool, community, monkeypatch, reply):
    from services import community_brain as brain, community_builder as cb, ai_gateway
    add_message(pool, community)
    com = _run(cb.get_community(pool, community["owner_id"], community["id"]))
    async def fake(*a, **k):
        return reply
    monkeypatch.setattr(ai_gateway, "complete", fake)
    with pytest.raises(RuntimeError, match="формат|источник"):
        _run(brain.extract(pool, com))
    assert pending(pool, community) == 1
    assert proposals(pool, community) == 0


def test_proposal_write_failure_keeps_pending(pool, community, monkeypatch):
    from services import community_agents as agents, community_builder as cb, ai_gateway
    add_message(pool, community)
    com = _run(cb.get_community(pool, community["owner_id"], community["id"]))
    async def fake(*a, **k):
        return json.dumps([{"title":"Памятка редактора", "body":"Полезная памятка по обновлению документации. " * 4,
                            "sources":[1]}])
    monkeypatch.setattr(ai_gateway, "complete", fake)
    real_propose = agents.propose
    async def failed(conn, *args, **kwargs):
        await real_propose(conn, *args, **kwargs)
        raise RuntimeError("synthetic persistence failure")
    with monkeypatch.context() as m:
        m.setattr(agents, "propose", failed)
        with pytest.raises(RuntimeError, match="synthetic persistence"):
            _run(agents._knowledge_curator(pool, com))
    assert pending(pool, community) == 1
    assert proposals(pool, community) == 0
    _run(agents._knowledge_curator(pool, com))
    assert pending(pool, community) == 0
    assert proposals(pool, community) == 1
    _run(agents._knowledge_curator(pool, com))
    assert proposals(pool, community) == 1


def test_only_submitted_messages_get_receipts(pool, community, monkeypatch):
    from services import community_brain as brain, community_builder as cb, ai_gateway
    for i in range(30):
        assert _run(brain.capture(pool, community["id"], thread_id=None, message_id=100+i,
                                  author_tg=11, author_name="SyntheticPrivateName",
                                  text=("Синтетическая памятка для редактора. " * 30)))
    com = _run(cb.get_community(pool, community["owner_id"], community["id"]))
    calls = []
    async def fake(prompt, **kw):
        calls.append(prompt)
        return "[]"
    monkeypatch.setattr(ai_gateway, "complete", fake)
    assert _run(brain.extract(pool, com)) == []
    assert 0 < pending(pool, community) < 30
    assert proposals(pool, community) == 0
    assert "SyntheticPrivateName" not in calls[0]
    first_count = pending(pool, community)
    _run(brain.extract(pool, com))
    assert pending(pool, community) < first_count

def test_answer_does_not_expose_unapproved_discussion(pool, community, monkeypatch):
    from services import community_brain as brain, ai_gateway
    add_message(pool, community)
    async def unexpected(*a, **k):
        raise AssertionError("Unapproved discussion reached model")
    monkeypatch.setattr(ai_gateway, "complete", unexpected)
    assert not _run(brain.answer(pool, community, "памятки организации документации"))["found"]


def test_mixed_result_is_not_a_processing_receipt(pool, community, monkeypatch):
    from services import community_brain as brain, community_builder as cb, ai_gateway
    add_message(pool, community, 1)
    add_message(pool, community, 2)
    com = _run(cb.get_community(pool, community["owner_id"], community["id"]))
    async def fake(*a, **k):
        return json.dumps([
            {"title":"Валидная памятка","body":"Памятка по редактуре документов. "*5,"sources":[1]},
            {"title":"Необоснованный вывод","body":"Памятка по редактуре документов. "*5,"sources":[2,999]},
        ])
    monkeypatch.setattr(ai_gateway, "complete", fake)
    with pytest.raises(RuntimeError, match="источник|формат"):
        _run(brain.extract(pool,com))
    assert pending(pool,community)==2 and proposals(pool,community)==0
