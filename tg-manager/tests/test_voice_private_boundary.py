"""Private speech never reaches unverified provider discovery, body or transport."""
import asyncio
import subprocess
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import mimvox, mini_app_mimvox


class OpaqueText:
    def get(self, *args):
        raise AssertionError('private text read before privacy policy')


def test_mimvox_before_configuration_and_body(monkeypatch):
    from services import mini_app_api as api
    import aiohttp

    def forbidden(*args, **kwargs):
        raise AssertionError('private config, body or network reached')

    monkeypatch.setattr(api, '_bot_token', lambda: '123456:synthetic-voice-test')
    monkeypatch.setattr(mimvox, 'settings', forbidden)
    monkeypatch.setattr(aiohttp, 'ClientSession', forbidden)
    monkeypatch.setattr(web.Request, 'json', forbidden)
    async def direct():
        service = mimvox.Client()
        result = await service.overview(701)
        assert result['privacy_blocked'] is True and result['ready'] is False and result['voices'] == []
        with pytest.raises(mimvox.MimvoxError, match='Внешняя передача запрещена') as e:
            await service.speech(701, OpaqueText())
        assert e.value.status == 503
    asyncio.run(direct())


def test_mimvox_legacy_http_before_body(monkeypatch):
    from services import mini_app_api as api
    from services.mini_app_auth import make_token
    def forbidden(*args, **kwargs):
        raise AssertionError('private config or body read')
    monkeypatch.setattr(api, '_bot_token', lambda: '123456:synthetic-voice-test')
    monkeypatch.setattr(mimvox, 'settings', forbidden)
    monkeypatch.setattr(web.Request, 'json', forbidden)
    async def run():
        app = web.Application()
        mini_app_mimvox.setup_routes(app, None)
        async with TestClient(TestServer(app)) as client:
            path = '/api/miniapp/mimvox'
            assert (await client.get(path)).status == 401
            assert (await client.post(path + '/speech', data='opaque')).status == 401
            for owner in (701, 702):
                auth = {'Authorization': 'Bearer ' + make_token(owner, api._bot_token())}
                result = await (await client.get(path, headers=auth)).json()
                assert result['privacy_blocked'] is True and not result['ready'] and result['voices'] == []
                r = await client.post(path + '/speech', data='opaque', headers=auth)
                assert r.status == 503, await r.text()
                assert 'Внешняя передача запрещена' in (await r.json())['error']
    asyncio.run(run())


def test_unsupported_recognition_cannot_open_microphone():
    source = Path(__file__).resolve().parents[1] / 'mini_app/screens/live_dictation.js'
    harness = r'''
const assert=require('assert');
let starts=0;
const setTimeout=()=>1,clearTimeout=()=>{};
const editor={value:'private draft',isConnected:true,disabled:false,readOnly:false,getClientRects:()=>[{}],addEventListener(){}};
const host={querySelector(){return {textContent:'',disabled:false}},querySelectorAll(){return []}};
const document={body:{},getElementById:id=>id==='vchatInput'?editor:host,addEventListener(){}};
const VAULT_CHAT=7,VAULT_READ_ONLY=false,VAULT_CAN_REPLY=true;
const navigator={onLine:true};
class MutationObserver{observe(){}}
class Legacy{start(){starts++}}
const window={isSecureContext:true,SpeechRecognition:Legacy,addEventListener(){}};
___SOURCE___
(async()=>{await liveDictationStart('vault');assert.equal(starts,0,'legacy recognizer must not start');assert.equal(editor.value,'private draft')})().catch(e=>{console.error(e);process.exitCode=1});
'''
    r = subprocess.run(['node', '-e', harness.replace('___SOURCE___', source.read_text())], capture_output=True, text=True, timeout=10)
    assert r.returncode == 0, r.stderr
