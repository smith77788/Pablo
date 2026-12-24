"""A curator's schedule is not permission to send existing KB material to AI."""
from __future__ import annotations

import pytest

from tests.test_community_builder_deploy_postgres import _run, community, pool  # noqa: F401


@pytest.mark.parametrize('legacy_auto', [False, True])
def test_pending_knowledge_stays_owner_reviewed(pool, community, monkeypatch, legacy_auto):
    from services import ai_gateway, community_agents as agents
    from services import community_society as soc
    cid = community['id']
    if legacy_auto:
        _run(pool.execute("INSERT INTO cb_agents(community_id,agent_key,enabled,autonomy) VALUES($1,'knowledge_curator',TRUE,'auto') ON CONFLICT (community_id,agent_key) DO UPDATE SET autonomy='auto'", cid))
    article = _run(soc.kb_save(pool, cid, {'title': 'Старый материал', 'body': 'Только для внутренней базы'}))
    aid = _run(agents.propose(pool, cid, 'knowledge_curator', 'kb_candidate', 'Новый материал', payload={'title':'Новый материал','body':'Тестовая запись'}, dedup_key='privacy:candidate'))
    review = _run(agents.propose(pool, cid, 'knowledge_curator', 'kb_review', 'Пересмотр', payload={'kb_article_id':article['id']}, dedup_key='privacy:review'))
    calls = []
    async def no_extract(*_args):
        return 0
    async def model(*args, **kwargs):
        calls.append(args[0])
        return None
    monkeypatch.setitem(agents.RUNNERS, 'knowledge_curator', no_extract)
    monkeypatch.setattr(ai_gateway, 'complete', model)
    result = _run(agents.run_agent(pool, community, 'knowledge_curator'))
    assert result['auto_applied'] == 0 and not calls
    assert _run(pool.fetchval('SELECT status FROM cb_agent_actions WHERE id=$1', aid)) == 'proposed'
    assert _run(pool.fetchval('SELECT status FROM cb_agent_actions WHERE id=$1', review)) == 'proposed'
    assert _run(pool.fetchval('SELECT status FROM cb_kb_articles WHERE id=$1', article['id'])) == 'active'
    state = next(a for a in _run(agents.agents_state(pool, cid)) if a['key'] == 'knowledge_curator')
    assert state['autonomy'] == 'review'
    assert _run(agents.apply_action(pool, community, aid, knowledge_only=True))['status'] == 'applied'
    assert not calls


def test_background_conflict_candidates_are_local(pool, community, monkeypatch):
    from services import ai_gateway, community_agents as agents, community_brain as brain, community_brain_import as imports
    from services import community_ai as cai
    cid = community['id']
    calls = []
    async def none(*args, **kwargs):
        return []
    async def pairs(*args, **kwargs):
        return [{'a': {'id': 1, 'title': 'Материал А', 'body': 'Внутренний текст А'}, 'b': {'id': 2, 'title': 'Материал Б', 'body': 'Внутренний текст Б'}, 'overlap': 0.8}]
    async def model(*args, **kwargs):
        calls.append(args[0]); return '{"conflict":true,"note":"Возможное противоречие"}'
    monkeypatch.setattr(brain, 'extract', none)
    monkeypatch.setattr(imports, 'extract_imported', none)
    monkeypatch.setattr(cai, 'stale_kb', none)
    monkeypatch.setattr(brain, 'conflict_pairs', pairs)
    monkeypatch.setattr(ai_gateway, 'complete', model)
    assert _run(agents._knowledge_curator(pool, community)) == 1
    assert not calls
    proposals = _run(agents.list_actions(pool, cid))['items']
    assert len(proposals) == 1 and proposals[0]['status'] == 'proposed'
    assert proposals[0]['kind'] == 'kb_conflict' and 'провер' in proposals[0]['body'].lower()
    assert 'Внутренний текст' not in str(proposals[0])
