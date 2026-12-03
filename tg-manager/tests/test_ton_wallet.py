"""TON: настоящий HTTP, настоящий токен владельца, подменяется только TONAPI."""
import asyncio
import base64
import binascii
import json
import subprocess
from pathlib import Path

import pytest
from services import mini_app_ton_wallet as W

ADDRESS = '0:' + 'ab' * 32


def friendly(tag=0x11, workchain=0):
    raw = bytes([tag, workchain]) + bytes.fromhex('ab' * 32)
    return base64.urlsafe_b64encode(raw + binascii.crc_hqx(raw, 0).to_bytes(2, 'big')).decode()


def test_address_formats_and_checksum():
    assert W.parse_ton_address(ADDRESS.upper().replace('0:', '0:')) == ADDRESS
    for tag in (0x11, 0x51):
        assert W.parse_ton_address(friendly(tag)) == ADDRESS
    assert W.parse_ton_address(friendly(0x91), 'testnet') == ADDRESS
    assert W.parse_ton_address(friendly(workchain=255)).startswith('-1:')
    for value, network in [(friendly()[:-1] + 'A', 'mainnet'),
                           (friendly(0x91), 'mainnet'), (friendly(0x12), 'mainnet'),
                           (friendly(workchain=1), 'mainnet'), ('https://127.0.0.1/', 'mainnet'),
                           (ADDRESS + '/../../', 'mainnet'), (ADDRESS, 'http://localhost'),
                           ('0:' + '0'*63, 'mainnet'), (None, 'mainnet')]:
        with pytest.raises(ValueError):
            W.parse_ton_address(value, network)


def test_portfolio_actual_http(monkeypatch):
    async def run():
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer
        from services import mini_app_api as M
        from services.mini_app_auth import make_token

        monkeypatch.setattr(M, '_bot_token', lambda: '123456:ton-wallet-test-secret')
        calls = []
        mode = {'value':'ok'}

        async def upstream(request):
            calls.append((request.path, dict(request.query)))
            if mode['value'] == 'redirect':
                return web.Response(status=302, headers={'Location':'http://127.0.0.1/private'})
            if mode['value'] == 'secret':
                return web.Response(status=401, text='SECRET_PROVIDER_KEY')
            if mode['value'] == 'oversize':
                return web.Response(body=b' ' * (W._MAX_RESPONSE + 1))
            if request.path.endswith('/nfts'):
                start = int(request.query['offset'])
                rows = [{'address':'0:' + f'{i:064x}',
                         'metadata':{'name':'<img src=x onerror=alert(1)>'},
                         'collection':{'name':'<script>x</script>'},
                         'previews':[{'url':'http://localhost/secret'}]}
                        for i in range(start, min(3, start + int(request.query['limit'])))]
                return web.json_response({'nft_items': rows})
            # Поток по частям: read(n) не должен разбирать неполный JSON.
            response = web.StreamResponse(headers={'Content-Type':'application/json'})
            await response.prepare(request)
            await response.write(b'{"balance":')
            await asyncio.sleep(0.01)
            await response.write(b'123456789012345678901}')
            await response.write_eof()
            return response

        external = web.Application()
        external.router.add_get('/{tail:.*}', upstream)
        async with TestServer(external) as upstream_server:
            app = web.Application()
            W.setup_routes(app, None)
            async with TestClient(TestServer(app)) as client:
                real_session = W.aiohttp.ClientSession
                outbound = []

                def session_factory(*args, **kwargs):
                    assert kwargs['timeout'].total == 15
                    assert kwargs['timeout'].connect == 5
                    session = real_session(*args, **kwargs)
                    get = session.get

                    def fixed_get(url, **options):
                        assert options['allow_redirects'] is False
                        host = next((host for host in W._TONAPI.values() if url.startswith(host + '/v2/accounts/')), None)
                        assert host, url
                        outbound.append(url)
                        return get(str(upstream_server.make_url(url[len(host):])), **options)

                    session.get = fixed_get
                    return session

                monkeypatch.setattr(W.aiohttp, 'ClientSession', session_factory)
                path = '/api/miniapp/ton-wallet/portfolio'
                token = make_token(701, M._bot_token())
                auth = {'Authorization':'Bearer ' + token}
                query = {'address':ADDRESS, 'limit':'2'}
                for headers in ({}, {'Authorization':'Bearer invalid'}):
                    response = await client.get(path, params=query, headers=headers)
                    assert response.status == 401
                assert not outbound
                for bad in ({'address':'http://127.0.0.1/'}, {'network':'https://attacker/'},
                            {'limit':'51'}, {'offset':'-1'}, {'limit':'1 OR 1=1'}):
                    response = await client.get(path, params={**query, **bad}, headers=auth)
                    assert response.status == 400
                assert not outbound
                response = await client.get(path, params={**query,'rpc_url':'http://127.0.0.1/secret'}, headers=auth)
                assert response.status == 200, await response.text()
                data = await response.json()
                assert data['balance_nano'] == '123456789012345678901'
                assert data['ownership_verified'] is False and data['has_more']
                assert response.headers['Cache-Control'] == 'no-store'
                assert len(data['items']) == 2 and '<img' in data['items'][0]['name']
                assert 'localhost' not in json.dumps(data)
                first = data['items'][0]['address']
                response = await client.get(path, params={**query,'offset':'2','network':'testnet'}, headers=auth)
                page = await response.json()
                assert len(page['items']) == 1 and not page['has_more']
                assert page['items'][0]['address'] != first
                assert outbound[-1].startswith('https://testnet.tonapi.io/')
                assert calls[-1][1]['indirect_ownership'] == 'false'
                # Наблюдение за тем же адресом другим владельцем не является входом/привязкой.
                response = await client.get(path, params=query,
                    headers={'Authorization':'Bearer ' + make_token(702, M._bot_token())})
                assert response.status == 200
                for error in ('redirect','secret','oversize'):
                    mode['value'] = error
                    response = await client.get(path, params=query, headers=auth)
                    assert response.status == 502
                    assert 'SECRET' not in await response.text()
                assert all('/v2/accounts/0:' in url for url in outbound)

    asyncio.run(run())


def test_wallet_browser_mock():
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(['node', 'tests/ton_wallet_browser.mjs'], check=False, cwd=root,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


def test_wallet_core_is_deferred_by_real_page_splitter():
    from services import miniapp_lazy

    root = Path(__file__).resolve().parents[1]
    source = (root / 'mini_app/screens/ton_wallet.js').read_text()
    html = '<html><body><button onclick="openTonWallet()">TON</button><script>' + source + '</script></body></html>'
    split = miniapp_lazy.split_page(html, lambda _: None, lambda text, _: text, min_inline=0)
    deferred = {name for chunk in split.chunks for name in chunk.names}
    assert 'createTonWalletCore' in deferred
    assert 'tonWalletStore' not in deferred
    assert 'Ключи и средства остаются' not in split.html


def test_real_sdk_with_application_csp():
    async def run():
        from unittest.mock import MagicMock

        from aiohttp.test_utils import TestServer
        from services.payment_webhook import make_app

        async with TestServer(make_app(MagicMock(), MagicMock())) as server:
            process = await asyncio.create_subprocess_exec(
                'node', 'tests/ton_wallet_csp_browser.mjs', str(server.make_url('')).rstrip('/'),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                cwd=Path(__file__).resolve().parents[1])
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=60)
            assert process.returncode == 0, stdout.decode() + stderr.decode()

    asyncio.run(run())
