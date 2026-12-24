"""Owner's project data must not reach external models through Geo OS ask."""
import asyncio

from services import ai_gateway
from services.geo_os import copilot, model
from tests.geo_os_data import raw_design, facts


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
    assert result == {'ok':False, 'privacy_blocked':True, 'answer':'', 'refs':[], 'dropped_refs':0}
