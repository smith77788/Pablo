"""Owner's project data must not reach external models through Geo OS ask."""
import asyncio

from services import ai_gateway
from services.geo_os import copilot, model
from tests.geo_os_data import account, raw_design, facts


def test_question_journal_and_project_never_reach_external_model(monkeypatch):
    calls = []
    async def forbidden(messages, **kwargs):
        calls.append(messages)
        return ai_gateway.AiReply(text='synthetic external result')
    monkeypatch.setattr(ai_gateway, 'chat', forbidden)
    private = 'SYNTHETIC_OWNER_PRIVATE_GEO_1415'
    project = model.normalize(raw_design())
    journal = [{'at':'2026-12-24', 'stage':'review', 'address':'synthetic', 'text':private}]
    result = asyncio.run(copilot.ask(123, private, project, facts(), journal))
    assert not calls
    assert result['ok'] and private not in result['answer']


def test_questions_are_answered_from_project_facts():
    project = model.normalize(raw_design())
    def ask(q, **f):
        return asyncio.run(copilot.ask(1, q, project, facts(**f), []))
    ready = ask('Сколько уже готово?')
    assert 'Готовы к созданию: 3' in ready['answer'] and 'из 6' in ready['answer']
    named = ask('Что с Чат Берлин?')
    assert named['refs'] == ['res:de:berlin/chat']
    assert 'не нашла' in ask('Какие есть проблемы?')['answer']
    down = {'1': account('RU', usable=False), '2': account('RU'), '3': account('DE')}
    assert 'на карантине' in ask('Готовы ли аккаунты?', accounts=down)['answer']
    assert 'Спросите' in ask('абракадабра')['answer']
