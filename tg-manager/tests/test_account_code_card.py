"""Sensitive login-code action is visible, scoped and not copied implicitly."""
import asyncio
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as N
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import web
from services import mini_app_api as api
from services import owner_guard
from services import profile_setter_engine as engine
from tests.miniapp_source import app_html


def _handler(pool, monkeypatch):
    monkeypatch.setattr(api, '_get_uid', lambda request: 42)
    app = web.Application()
    api.setup_routes(app, pool)
    return next(route.handler for route in app.router.routes() if route.method == 'POST'
        and route.resource.get_info().get('formatter') == '/api/miniapp/account/{acc_id}/login_code')


@pytest.mark.parametrize('owned,pin,confirmed,status', [(False, True, True, 400),
    (True, False, True, 403), (True, True, False, 403), (True, True, True, 200)])
def test_code_requires_owned_account_and_confirmed_pin(monkeypatch, owned, pin, confirmed, status):
    from services import account_alarm
    pool = N(fetchrow=AsyncMock(name='fixture-12345',
        return_value={'id':7,'session_str':'private'} if owned else None))
    monkeypatch.setattr(owner_guard, 'has_pin', AsyncMock(return_value=pin))
    monkeypatch.setattr(api, 'require_owner_pin', AsyncMock(return_value=None if confirmed else web.Response(status=403)))
    note = AsyncMock()
    monkeypatch.setattr(account_alarm, 'note_code_read', note)
    alert = Mock()
    monkeypatch.setattr(api, 'alert_owner_drain', alert)
    read = AsyncMock(return_value={'ok': True, 'code':'12345'})
    monkeypatch.setattr(engine, 'get_login_code', read)
    response = asyncio.run(_handler(pool, monkeypatch)(N(match_info={'acc_id':'7'})))
    assert response.status == status
    assert pool.fetchrow.await_args.args[1:] == (7, 42)
    if status != 200:
        read.assert_not_awaited()
        note.assert_not_awaited()
        alert.assert_not_called()
    else:
        assert api.require_owner_pin.await_args.kwargs == {'mandatory': True}
        assert response.headers['Cache-Control'] == 'no-store, private'
        # Assert the outgoing payload, not the database mock's representation.
        alert.assert_called_once_with(pool, 42, 'login_code', 'Аккаунт #7')
        note.assert_awaited_once_with(pool, 42, 7)


@pytest.mark.parametrize('sender,out,age,ok', [(777000,False,0,True),
    (777000,False,600,False),(777000,True,0,False),(42,False,0,False)])
def test_only_recent_incoming_official_messages_are_codes(monkeypatch, sender, out, age, ok):
    message = N(message='Код входа: 12345', sender_id=sender, out=out,
                date=datetime.now(UTC)-timedelta(seconds=age))
    client = N(get_messages=AsyncMock(return_value=[message]))
    monkeypatch.setattr(engine, '_connect', AsyncMock(return_value=client))
    monkeypatch.setattr(engine, '_safe_disconnect', AsyncMock())
    result = asyncio.run(engine.get_login_code('private', {}))
    assert result['ok'] is ok
    client.get_messages.assert_awaited_once_with(777000, limit=5)


def test_card_code_is_explicit_temporary_and_race_safe(tmp_path):
    root = Path(__file__).resolve().parents[1]
    html = app_html()
    detail = html[html.index('function buildAccDetail('):]
    button = 'onclick="requestAccountLoginCode(${a.id})"'
    special = detail.index("UI.resourceFold('Особые действия'")
    assert button in detail[special:detail.index("UI.resourceFold(", special + 1)]
    assert button not in html[:html.index('function buildAccDetail(')]
    assert "if(id==='mo-account-code') clearAccountLoginCode();" in html
    script = r'''
const vm=require('vm'),fs=require('fs'),assert=require('assert');
const els={};for(const id of ['mo-account-code','accountCodeValue','accountCodeStatus'])els[id]={dataset:{},value:'',type:'password',textContent:''};
const requests=[],copies=[],timers=[];
const ctx={document:{getElementById:id=>els[id]},showModal:()=>{},clearTimeout:()=>{},setTimeout:fn=>{timers.push(fn);return 1},errRu:e=>e.message,copyToClipboard:(value,label)=>copies.push([value,label]),_apiRaw:(path)=>new Promise(resolve=>requests.push({path,resolve}))};
vm.createContext(ctx);
const html=fs.readFileSync(process.argv[2],'utf8');
ctx.esc=x=>String(x??'');ctx.accReasonHuman=()=>'';ctx.accClearanceHtml=()=>'';ctx.accountTrustPercent=()=>null;
vm.runInContext(fs.readFileSync(process.argv[3],'utf8'),ctx);
vm.runInContext(html.slice(html.indexOf('function buildAccDetail('),html.indexOf('// ── Channels',html.indexOf('function buildAccDetail('))),ctx);
const card=ctx.buildAccDetail({account:{id:7,is_active:true}});
assert(card.includes('onclick="requestAccountLoginCode(7)"'));
const codeButton=card.indexOf('requestAccountLoginCode(7)');
const foldStart=card.lastIndexOf('<details',codeButton);
const foldEnd=card.indexOf('</details>',codeButton);
const fold=card.slice(foldStart,foldEnd);
assert(foldStart>=0 && foldEnd>codeButton && fold.includes('Особые действия'));
assert(!fold.split('>')[0].includes(' open'));
vm.runInContext('const _API_INFLIGHT=new Map();'+html.slice(html.indexOf('async function api('),html.indexOf('async function _apiRaw(')),ctx);
{const s=fs.readFileSync(process.argv[1],'utf8'),at=s.indexOf('// ── Код входа для уже подключённого аккаунта');assert(at>0);vm.runInContext(s.slice(at),ctx);}
(async()=>{
let pending=ctx.requestAccountLoginCode(7);assert(requests[0].path.endsWith('/7/login_code'));
requests.shift().resolve({code:'12345'});await pending;
assert.equal(els.accountCodeValue.value,'12345');assert.equal(els.accountCodeValue.type,'password');assert.equal(copies.length,0);
ctx.copyAccountLoginCode();assert.equal(copies[0][0],'12345');assert(!copies[0][1].includes('12345'));
timers[0]();assert.equal(els.accountCodeValue.value,'');
pending=ctx.requestAccountLoginCode(7);ctx.clearAccountLoginCode();
const reopened=ctx.requestAccountLoginCode(7);assert.equal(requests.length,2);
requests.shift().resolve({code:'54321'});await pending;assert.equal(els.accountCodeValue.value,'');
requests.shift().resolve({code:'67890'});await reopened;assert.equal(els.accountCodeValue.value,'67890');
})().catch(e=>{console.error(e);process.exitCode=1});
'''
    # Страница в прежнем виде (index.html + модули главного скрипта): срез
    # «от функции до заголовка раздела» читает тот же текст, что до разбора.
    page = tmp_path / 'index.html'
    page.write_text(html, encoding='utf-8')
    result = subprocess.run(['node','-e',script,str(root/'mini_app/screens/account_login.js'),str(page),str(root/'mini_app/screens/ui_kit.js')], capture_output=True,text=True,check=False)
    assert result.returncode == 0, result.stderr


def test_sensitive_confirmation_excludes_revoked_session(monkeypatch):
    monkeypatch.setattr(owner_guard, 'get_state', AsyncMock(return_value={'has_pin':True}))
    pool = N(fetchval=AsyncMock(return_value=False))
    result = asyncio.run(owner_guard.guard_dangerous(pool, 42, 'session'))
    sql, uid, sid = pool.fetchval.await_args.args
    assert 'revoked_at IS NULL' in sql and (uid, sid) == (42, 'session')
    assert result['allowed'] is False


def test_mandatory_pin_fails_closed_when_state_read_fails():
    pool = N(fetchrow=AsyncMock(side_effect=RuntimeError('offline')), fetchval=AsyncMock(return_value=True))
    result = asyncio.run(owner_guard.guard_dangerous(pool, 42, 'session', mandatory=True))
    assert result == {'allowed': False, 'need_pin': True}
    pool.fetchval.assert_not_awaited()
