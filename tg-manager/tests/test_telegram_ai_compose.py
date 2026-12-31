"""Private drafts refused before SDK; owner-scoped tone metadata only, no live Telegram."""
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
        assert 'SELECT EXISTS' in sql
        assert uid == 41
        assert any(value in sql for value in (
            'owner_id=$1 AND chat_id=$2', 'owner_id=$1 AND peer_user_id=$2',
            'd.owner_id=$1 AND d.customer_chat_id=$2', 'b.added_by=$1 AND s.user_id=$2',
        ))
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

    async def thread(*args, **kwargs):
        pytest.fail('Compose must not read or decrypt a private conversation body')

    monkeypatch.setattr(ai.owner_guard, '_verified_client', verified)
    monkeypatch.setattr(unified_inbox, 'get_thread', thread)
    return calls


async def http(body, *, vault=True, auth=True, peer=9, query='', pool=None):
    from services import ai_inbox_assist, mini_app_vault
    app = web.Application()
    (mini_app_vault if vault else ai_inbox_assist).setup_routes(app, pool if pool is not None else Pool())
    path = f'/api/miniapp/vault/chat/{peer}/telegram-compose' if vault else f'/api/miniapp/inbox/{peer}/telegram-compose'
    async with TestClient(TestServer(app)) as client:
        response = await client.post(path + query, json=body, headers={'Authorization': 'test'} if auth else {})
        return response.status, await response.json()


@pytest.mark.parametrize('vault', [True, False])
@pytest.mark.parametrize('action', [None, 'proofread', 'emojify', 'translate', 'tone'])
def test_private_text_actions_refused_before_sdk_or_personal_session(monkeypatch, vault, action):
    calls = install(monkeypatch)
    marker = 'SYNTHETIC private customer draft / test credential marker'

    def forbidden_sdk():
        pytest.fail('Private conversation text must not reach the Telegram AI SDK')

    def forbidden_session(*args, **kwargs):
        pytest.fail('Private conversation text must not acquire a Telegram session')

    monkeypatch.setattr(ai, '_sdk', forbidden_sdk)
    monkeypatch.setattr(ai.owner_guard, '_verified_client', forbidden_session)
    body = {'text': marker, 'language': 'ru', 'tone': 'default:actual-default'}
    if action is not None:
        body['action'] = action
    code, data = asyncio.run(http(body, vault=vault))
    assert code == 403 and 'внешнему ИИ запрещена' in data['error']
    assert marker not in str(data) and not calls


@pytest.mark.parametrize('vault', [True, False])
@pytest.mark.parametrize('kwargs,expected', [({'auth':False},401), ({'peer':10},404), ({'query':'?owner_id=42'},403)])
def test_no_rpc_outside_owner_chat(monkeypatch, vault, kwargs, expected):
    calls = install(monkeypatch)
    assert asyncio.run(http({'text':'текст'}, vault=vault, **kwargs))[0] == expected
    assert not calls


@pytest.mark.parametrize('body', [{'text':'😀'*2049}, {'text':''}, {'text':'a','action':'translate','language':'bad language'}, {'text':'a','action':'unknown'}])
def test_invalid_input_never_calls_telegram(monkeypatch, body):
    calls = install(monkeypatch)
    assert asyncio.run(http(body))[0] == 400
    assert not calls


@pytest.mark.parametrize('vault', [True, False])
def test_tones_are_live_metadata_only_even_if_request_includes_a_draft(monkeypatch, vault):
    calls = install(monkeypatch)
    marker = 'SYNTHETIC private draft: never send to Telegram AI'
    status, data = asyncio.run(http({'action':'tones', 'text':marker}, vault=vault))
    assert status == 200 and data['tones'] == [{'key':'default:actual-default','title':'Реальный тон'}]
    assert data['provider'] == 'telegram' and data['preview_only'] is True
    assert len(calls) == 1 and isinstance(calls[0], Tones)
    assert vars(calls[0]) == {'hash': 0}
    assert marker not in str(data)
    assert asyncio.run(http({'text':'a','action':'tone','tone':'invented'}, vault=vault))[0] == 403
    assert len(calls) == 1


@pytest.mark.parametrize('error,status,word', [(TimeoutError(),504,'30 секунд'), (type('FloodWaitError',(Exception,),{'seconds':18})(),429,'18 сек'), (type('RpcError',(Exception,),{'message':'AICOMPOSE_FLOOD_PREMIUM'})(),429,'Premium')])
def test_honest_telegram_errors(monkeypatch, error, status, word):
    install(monkeypatch,error=error)
    code, data = asyncio.run(http({'action':'tones'}))
    assert code == status and word in data['error']


def test_missing_personal_session_explains_connection(monkeypatch):
    calls = install(monkeypatch, connected=False)
    code, data = asyncio.run(http({'action':'tones'}))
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



@pytest.mark.parametrize('vault', [True, False])
def test_scope_read_failure_is_honest_without_raw_log_or_sdk(monkeypatch, caplog, vault):
    calls = install(monkeypatch)
    marker = 'SYNTHETIC_PRIVATE_SCOPE_FAILURE'

    class BadPool:
        async def fetchval(self, sql, uid, peer):
            raise RuntimeError(marker)

    def forbidden_sdk():
        pytest.fail('An inconclusive owner-bound scope must not reach the SDK')

    monkeypatch.setattr(ai, '_sdk', forbidden_sdk)
    code, data = asyncio.run(http({'text': 'synthetic draft'}, vault=vault, pool=BadPool()))
    assert code == 503 and 'проверить доступ' in data['error']
    assert marker not in str(data) and marker not in caplog.text and not calls


@pytest.mark.parametrize('known_index', [0, 1, 2, 3])
def test_inbox_one_positive_source_is_enough_without_reading_other_bodies(known_index):
    queries = []

    class ScopePool:
        async def fetchval(self, sql, uid, peer):
            assert (uid, peer) == (41, 9)
            assert 'SELECT EXISTS' in sql
            assert 'text_enc' not in sql and 'peer_name' not in sql
            queries.append(sql)
            if len(queries) - 1 == known_index:
                return True
            raise RuntimeError('synthetic unavailable source')

    assert asyncio.run(ai._known_peer(ScopePool(), 41, 9, vault=False)) is True
    assert len(queries) == known_index + 1


def test_inbox_absent_is_distinct_from_partial_unknown():
    class ScopePool:
        def __init__(self, failed):
            self.failed = failed
            self.count = 0

        async def fetchval(self, sql, uid, peer):
            self.count += 1
            if self.failed and self.count == 3:
                raise RuntimeError('synthetic unavailable bot source')
            return False

    absent = ScopePool(False)
    assert asyncio.run(ai._known_peer(absent, 41, 9, vault=False)) is False
    assert absent.count == 4
    uncertain = ScopePool(True)
    with pytest.raises(ai.ComposeError) as error:
        asyncio.run(ai._known_peer(uncertain, 41, 9, vault=False))
    assert error.value.status == 503 and uncertain.count == 4


@pytest.mark.parametrize('vault', [True, False])
def test_unexpected_database_receipt_fails_closed(vault):
    class InvalidPool:
        async def fetchval(self, sql, uid, peer):
            return 1  # SELECT EXISTS must return a real boolean, not a truthy value

    with pytest.raises(ai.ComposeError) as error:
        asyncio.run(ai._known_peer(InvalidPool(), 41, 9, vault=vault))
    assert error.value.status == 503
