"""Unclassified private owner material must not cross the gateway default."""
from __future__ import annotations

import pytest

from services import ai_gateway, persona_voice as pv, sales_setup as ss

PRIVATE = 'SYNTHETIC_PRIVATE_UNCLASSIFIED_DESCRIPTION_0600 ' * 3


@pytest.mark.parametrize('external', [True, False])
@pytest.mark.parametrize('ready', [False, 'truthy', 'exception'])
async def test_unavailable_local_before_reads_and_provider(monkeypatch, caplog, external, ready):
    calls = []

    def local():
        if ready == 'exception':
            raise RuntimeError(PRIVATE)
        return ready

    class Pool:
        async def fetchrow(self, *args):
            calls.append('private read')
            return None

    async def gateway(*args, **kwargs):
        calls.append('gateway')
        return ai_gateway.AiReply(text='{"company_name":"synthetic"}')

    monkeypatch.setattr(ai_gateway, 'DIALOG_AI_EXTERNAL', external)
    monkeypatch.setattr(ai_gateway, 'local_model_available', local)
    monkeypatch.setattr(ai_gateway, 'chat', gateway)
    assert (await pv.consolidate_detailed(Pool(), 7, owner_id=1)).state == 'unavailable'
    assert await pv.consolidate_peer(Pool(), 7, 9, owner_id=1) == ''
    with pytest.raises(ss.AutofillError) as exc:
        await ss.autofill(1, PRIVATE)
    assert exc.value.kind == 'privacy'
    assert ss.keep_own_words(PRIVATE, exc.value)['fields'] == {'company_about': PRIVATE.strip()}
    assert calls == [] and PRIVATE.strip() not in caplog.text


@pytest.mark.parametrize('external', [True, False])
async def test_blocked_local_reply_cannot_be_accepted_as_autofill(monkeypatch, external, caplog):
    calls = []

    async def gateway(*args, **kwargs):
        calls.append(kwargs['local_only'])
        return ai_gateway.AiReply(text='{"company_name":"unexpected"}', privacy_blocked=True,
                                  errors=[PRIVATE])

    monkeypatch.setattr(ai_gateway, 'DIALOG_AI_EXTERNAL', external)
    monkeypatch.setattr(ai_gateway, 'local_model_available', lambda: True)
    monkeypatch.setattr(ai_gateway, 'chat', gateway)
    with pytest.raises(ss.AutofillError) as exc:
        await ss.autofill(1, PRIVATE)
    assert exc.value.kind == 'privacy' and calls == [True]
    assert PRIVATE.strip() not in caplog.text


@pytest.mark.parametrize('external', [True, False])
async def test_mock_local_model_failure_is_not_logged(monkeypatch, caplog, external):
    calls = []

    async def gateway(*args, **kwargs):
        calls.append(kwargs['local_only'])
        return ai_gateway.AiReply(errors=[PRIVATE], provider=PRIVATE, model=PRIVATE)

    monkeypatch.setattr(ai_gateway, 'DIALOG_AI_EXTERNAL', external)
    monkeypatch.setattr(ai_gateway, 'local_model_available', lambda: True)
    monkeypatch.setattr(ai_gateway, 'chat', gateway)
    with caplog.at_level('INFO'):
        with pytest.raises(ss.AutofillError) as exc:
            await ss.autofill(1, PRIVATE)
    assert exc.value.kind == 'unavailable' and calls == [True]
    assert PRIVATE.strip() not in caplog.text
