"""MTProto-прокси (MTProxy): разбор ссылок, транспорт аккаунта, маскировка.

TeleRaptor поддерживает SOCKS, HTTP и MTProto; Infragram MTProxy не принимал
вовсе — ссылка ``tg://proxy`` отбраковывалась как «неверная схема».

Самая сильная проверка здесь — ``test_real_telethon_speaks_mtproxy_with_our_tuple``:
в ОТДЕЛЬНОМ процессе с настоящим telethon (в процессе pytest он заглушён)
аккаунт подключается через локальный «MTProxy», который расшифровывает
обфусцированный заголовок секретом и сверяет тег протокола и номер DC. Это
доказывает, что сохранённая запись, кортеж ``_parse_proxy`` и класс
соединения вместе дают то, что поймёт настоящий MTProxy-сервер.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import textwrap

import pytest

from services.proxy_format import (
    MTProxyTuple,
    ProxyFormatError,
    normalize_proxy,
    parse_proxy,
)

DD = "dd00112233445566778899aabbccddeeff"
PLAIN = "00112233445566778899aabbccddeeff"


@pytest.mark.parametrize("line,url", [
    (f"tg://proxy?server=1.2.3.4&port=443&secret={DD}", f"mtproto://{DD}@1.2.3.4:443"),
    (f"https://t.me/proxy?server=p.example.org&port=8443&secret={PLAIN}",
     f"mtproto://{PLAIN}@p.example.org:8443"),
    ("t.me/proxy?server=1.2.3.4&port=443&secret=ABEiM0RVZneImaq7zN3u_w",
     f"mtproto://{PLAIN}@1.2.3.4:443"),
    (f"mtproto://{DD}@1.2.3.4:443", f"mtproto://{DD}@1.2.3.4:443"),
])
def test_links_are_accepted(line, url):
    assert normalize_proxy(line) == url


@pytest.mark.parametrize("line,word", [
    ("tg://proxy?server=1.2.3.4&port=443&secret=ee" + PLAIN + "676f6f676c652e636f6d", "TLS"),
    ("tg://proxy?server=1.2.3.4&port=443&secret=abcd", "16 байт"),
    ("tg://proxy?server=1.2.3.4&port=443", "секрет"),
    (f"tg://proxy?server=1.2.3.4&port=99999&secret={DD}", "Порт"),
])
def test_bad_links_are_refused_in_russian(line, word):
    with pytest.raises(ProxyFormatError) as exc:
        parse_proxy(line)
    assert word in str(exc.value)


def test_account_transport_gets_an_mtproxy_tuple():
    from services.account_manager import _parse_proxy
    t = _parse_proxy(f"mtproto://{DD}@1.2.3.4:443")
    assert isinstance(t, MTProxyTuple) and tuple(t) == ("1.2.3.4", 443, DD)


def test_type_is_recorded_as_mtproto():
    from services.mini_app_api import normalize_proxy_input, parse_proxy_type
    url = normalize_proxy_input(f"tg://proxy?server=1.2.3.4&port=443&secret={DD}")
    assert parse_proxy_type(url) == "mtproto"


def test_secret_never_reaches_the_screen():
    from services.secret_masking import redact_secrets, scrub_payload
    assert DD not in repr(scrub_payload({"proxy_url": f"mtproto://{DD}@1.2.3.4:443"}))
    assert DD not in redact_secrets(f"tg://proxy?server=1.2.3.4&port=443&secret={DD}")
    from services.mini_app_api import _proxy_display_host
    assert _proxy_display_host(f"mtproto://{DD}@1.2.3.4:443") == "1.2.3.4"


def test_no_protocol_guessing_for_mtproxy():
    import asyncio
    from services.proxy_format import detect_proxy_scheme
    res = asyncio.run(detect_proxy_scheme(f"mtproto://{DD}@1.2.3.4:443", recheck_scheme=True))
    assert res["ok"] is False


_FAKE_MTPROXY_AND_CLIENT = textwrap.dedent(r'''
    import asyncio, hashlib, json, sys
    sys.path.insert(0, sys.argv[1])
    from Crypto.Cipher import AES
    from Crypto.Util import Counter

    SECRET = sys.argv[2]
    seen = {}

    async def handle(reader, writer):
        try:
            head = await asyncio.wait_for(reader.readexactly(64), 10)
            secret = bytes.fromhex(SECRET)
            if len(secret) == 17:
                secret = secret[1:]
            key = hashlib.sha256(head[8:40] + secret).digest()
            iv = int.from_bytes(head[40:56], "big")
            dec = AES.new(key, AES.MODE_CTR, counter=Counter.new(128, initial_value=iv))
            plain = dec.decrypt(head)
            seen["tag"] = plain[56:60].hex()
            seen["dc"] = int.from_bytes(plain[60:62], "little", signed=True)
        except Exception as exc:
            seen["error"] = repr(exc)
        finally:
            writer.close()

    async def main():
        srv = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        from telethon import TelegramClient
        from telethon.sessions import StringSession
        from services.proxy_format import mtproxy_connection_class, parse_proxy
        p = parse_proxy(f"tg://proxy?server=127.0.0.1&port={port}&secret={SECRET}")
        t = p.telethon_tuple()
        client = TelegramClient(StringSession(), 1, "0" * 32,
                                connection=mtproxy_connection_class(t.secret),
                                proxy=tuple(t), connection_retries=0, timeout=5)
        try:
            await asyncio.wait_for(client.connect(), 15)
        except Exception:
            pass
        finally:
            try:
                await client.disconnect()
            except Exception:
                pass
        for _ in range(50):
            if seen:
                break
            await asyncio.sleep(0.1)
        conn = client._connection  # Telethon keeps the connection class here
        name = conn.__name__ if isinstance(conn, type) else type(conn).__name__
        print(json.dumps({"cls": name, **seen}))

    asyncio.run(main())
''')


@pytest.mark.parametrize("secret,tag,cls", [
    (DD, "dddddddd", "ConnectionTcpMTProxyRandomizedIntermediate"),
    (PLAIN, "eeeeeeee", "ConnectionTcpMTProxyIntermediate"),
])
def test_real_telethon_speaks_mtproxy_with_our_tuple(tmp_path, secret, tag, cls):
    exe = shutil.which("python3.12") or sys.executable
    probe = subprocess.run([exe, "-I", "-c", "import telethon, Crypto"],
                           capture_output=True, timeout=60)
    if probe.returncode != 0:
        pytest.skip("настоящий telethon в окружении не установлен")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    script = tmp_path / "mtp.py"
    script.write_text(_FAKE_MTPROXY_AND_CLIENT, encoding="utf-8")
    res = subprocess.run([exe, "-I", str(script), root, secret], capture_output=True,
                         text=True, timeout=120, cwd=str(tmp_path),
                         env={"PATH": os.environ.get("PATH", "")})
    assert res.returncode == 0, res.stderr[-1500:]
    got = json.loads(res.stdout.strip().splitlines()[-1])
    assert "error" not in got, got
    assert got["tag"] == tag, "прокси не узнал протокол: секрет или класс соединения не те"
    assert got["dc"] in (2, -2, 1, -1, 3, -3, 4, -4, 5, -5)
    assert got["cls"] == cls
