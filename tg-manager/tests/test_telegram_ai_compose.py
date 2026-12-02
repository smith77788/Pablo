"""HTTP → owner-scoped service → public Telegram RPC; never contacts Telegram."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import telegram_ai_compose as ai


class Request:
    CONSTRUCTOR_ID = 1

    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


class Compose(Request):
    pass


class Tones(Request):
    pass


class Pool:
    async def fetchval(self, sql, uid, peer):
        assert 'owner_id=$1 AND chat_id=$2' in sql
        assert uid == 41
        return peer == 9


def install(monkeypatch, *, error=None, connected=True):
    from services import mini_app_api as m
    from services import unified_inbox
    monkeypatch.setattr(m, '_get_uid', lambda r: 41 if r.headers.get('Authorization') == 'test' else None)
    monkeypatch.setattr(ai, '_sdk', lambda: (Compose, Tones, Request, Request, Request))
    calls = []

    async def rpc(request):
        calls.append(request)
        if error:
            raise error
        if isinstance(request, Tones):
            return SimpleNamespace(tones=[SimpleNamespace(tone='actual-default', title='Реальный тон')])
        return SimpleNamespace(result_text=SimpleNamespace(text='</textarea><script>текст</script>'))

    @asynccontextmanager
    async def verified(pool, uid):
        assert uid == 41
        yield (rpc if connected else None), {}, None

    async def thread(pool, uid, peer, limit):
        assert uid == 41
        return {'messages': [{'text': 'hi'}] if peer == 9 else []}

    monkeypatch.setattr(ai.owner_guard, '_verified_client', verified)
    monkeypatch.setattr(unified_inbox, 'get_thread', thread)
    return calls


async def http(body, *, vault=True, auth=True, peer=9, query=''):
    from services import ai_inbox_assist, mini_app_vault
    app = web.Application()
    (mini_app_vault if vault else ai_inbox_assist).setup_routes(app, Pool())
    path = f'/api/miniapp/vault/chat/{peer}/telegram-compose' if vault else f'/api/miniapp/inbox/{peer}/telegram-compose'
    async with TestClient(TestServer(app)) as client:
        response = await client.post(path + query, json=body, headers={'Authorization': 'test'} if auth else {})
        return response.status, await response.json()


@pytest.mark.parametrize('vault', [True, False])
@pytest.mark.parametrize('action', ['proofread', 'emojify', 'translate', 'tone'])
def test_http_to_real_service_rpc(monkeypatch, vault, action):
    calls = install(monkeypatch)
    status, data = asyncio.run(http({'action': action, 'text': 'Черновик', 'language': 'ru', 'tone': 'default:actual-default'}, vault=vault))
    assert status == 200, data
    assert data['preview_only'] is True and data['provider'] == 'telegram'
    assert data['text'] == '</textarea><script>текст</script>'
    request = calls[-1]
    assert isinstance(request, Compose) and request.text.text == 'Черновик' and request.text.entities == []
    assert request.proofread == (True if action == 'proofread' else None)
    assert request.emojify == (True if action == 'emojify' else None)
    assert request.translate_to_lang == ('ru' if action == 'translate' else None)
    if action == 'tone':
        assert request.tone.tone == 'actual-default'


@pytest.mark.parametrize('kwargs,expected', [({'auth':False},401), ({'peer':10},404), ({'query':'?owner_id=42'},403)])
def test_no_rpc_outside_owner_chat(monkeypatch, kwargs, expected):
    calls = install(monkeypatch)
    assert asyncio.run(http({'text':'текст'}, **kwargs))[0] == expected
    assert not calls


@pytest.mark.parametrize('body', [{'text':'😀'*2049}, {'text':''}, {'text':'a','action':'translate','language':'bad language'}, {'text':'a','action':'unknown'}])
def test_invalid_input_never_calls_telegram(monkeypatch, body):
    calls = install(monkeypatch)
    assert asyncio.run(http(body))[0] == 400
    assert not calls


def test_tones_are_live_and_unknown_tone_is_rejected(monkeypatch):
    calls = install(monkeypatch)
    status, data = asyncio.run(http({'action':'tones'}))
    assert status == 200 and data['tones'] == [{'key':'default:actual-default','title':'Реальный тон'}]
    assert asyncio.run(http({'text':'a','action':'tone','tone':'invented'}))[0] == 400
    assert all(isinstance(c, Tones) for c in calls)


@pytest.mark.parametrize('error,status,word', [(TimeoutError(),504,'30 секунд'), (type('FloodWaitError',(Exception,),{'seconds':18})(),429,'18 сек'), (type('RpcError',(Exception,),{'message':'AICOMPOSE_FLOOD_PREMIUM'})(),429,'Premium')])
def test_honest_telegram_errors(monkeypatch, error, status, word):
    install(monkeypatch,error=error)
    code, data = asyncio.run(http({'text':'a'}))
    assert code == status and word in data['error']


def test_missing_personal_session_explains_connection(monkeypatch):
    calls = install(monkeypatch, connected=False)
    code, data = asyncio.run(http({'text':'a'}))
    assert code == 409 and 'личный Telegram' in data['error'] and not calls


def test_missing_sdk_is_unavailable(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules,'telethon.tl.functions.aicompose', None)
    with pytest.raises(ai.ComposeError, match='версии библиотеки'):
        ai._sdk()


def test_lone_surrogate_returns_400_before_sdk_or_rpc(monkeypatch):
    calls = install(monkeypatch)

    def forbidden_sdk():
        pytest.fail('Некорректный Unicode не должен доходить до SDK')

    monkeypatch.setattr(ai, '_sdk', forbidden_sdk)
    code, data = asyncio.run(http({'text': chr(0xD800)}))
    assert code == 400 and 'недопустимые символы Unicode' in data['error']
    assert not calls
