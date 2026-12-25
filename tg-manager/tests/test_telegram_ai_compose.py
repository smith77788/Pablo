"""Private compose must be blocked before reading text, history or opening Telegram."""
import asyncio

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import telegram_ai_compose as ai


class NoPrivateRead:
    async def fetchval(self, *args):
        raise AssertionError('private vault read')

    async def fetchrow(self, *args):
        raise AssertionError('private row read')

    async def execute(self, *args):
        raise AssertionError('unexpected write')


class OpaqueDraft:
    def get(self, *args):
        raise AssertionError('private draft read before policy')


def deny_external(monkeypatch):
    from services import mini_app_api, owner_telegram_guard, unified_inbox

    def forbidden(*args, **kwargs):
        raise AssertionError('private body, SDK, session or Inbox access')

    monkeypatch.setattr(mini_app_api, '_get_uid', lambda r: 41 if r.headers.get('Authorization') == 'test' else None)
    monkeypatch.setattr(web.Request, 'json', forbidden)
    monkeypatch.setattr(owner_telegram_guard, '_verified_client', forbidden)
    monkeypatch.setattr(unified_inbox, 'get_thread', forbidden)
    monkeypatch.setattr(ai, '_sdk', forbidden, raising=False)


@pytest.mark.parametrize('vault', [True, False])
def test_legacy_http_refuses_before_body_and_history(monkeypatch, vault):
    from services import ai_inbox_assist, mini_app_vault
    deny_external(monkeypatch)

    async def run():
        app = web.Application()
        (mini_app_vault if vault else ai_inbox_assist).setup_routes(app, NoPrivateRead())
        path = '/api/miniapp/vault/chat/9/telegram-compose' if vault else '/api/miniapp/inbox/9/telegram-compose'
        async with TestClient(TestServer(app)) as client:
            auth = {'Authorization': 'test'}
            assert (await client.post(path, data='opaque')).status == 401
            assert (await client.post(path + '?owner_id=42', data='opaque', headers=auth)).status == 403
            for target in (path, path.replace('/9/', '/10/')):
                for action in ('proofread', 'emojify', 'translate', 'tone', 'tones'):
                    r = await client.post(target, json={'action': action, 'text': 'synthetic private draft'}, headers=auth)
                    assert r.status == 503, await r.text()
                    payload = await r.json()
                    assert 'Внешняя передача запрещена' in payload['error']
                    assert not any(k in payload for k in ('text', 'tones', 'provider'))
    asyncio.run(run())


def test_direct_preview_refuses_opaque_input_before_provider(monkeypatch):
    deny_external(monkeypatch)
    with pytest.raises(ai.ComposeError, match='Внешняя передача запрещена') as e:
        asyncio.run(ai.preview(NoPrivateRead(), 41, OpaqueDraft()))
    assert e.value.status == 503
