"""Прокси подключается ТЕМ протоколом, который у него записан.

Дефект: экраны принимали ``http://`` и ``socks4://``, проверка живости ходила
нужным протоколом (aiohttp_socks) и рисовала прокси зелёным, а транспорт
аккаунта (``account_manager._parse_proxy``) всегда собирал кортеж SOCKS5 —
HTTP-прокси аккаунту не подключался ни разу. Плюс поставщики отдают списки
``host:port:login:password`` без схемы, и такие строки отбраковывались целиком
(TeleRaptor принимает оба формата и определяет протокол проверкой).

Здесь проверка не по тексту кода, а по поведению: поднимаются настоящие
локальные SOCKS5- и HTTP-CONNECT-прокси и «сервер Telegram» (эхо по TCP), и
через кортеж ``_parse_proxy`` идёт реальное соединение PySocks — тем же путём,
что ``account_manager.test_proxy``.
"""
from __future__ import annotations

import asyncio
import socket
import struct
import threading

import pytest

from services.proxy_format import (
    ProxyFormatError,
    detect_proxy_scheme,
    normalize_proxy,
    parse_proxy,
)


# ── Разбор форматов ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("line,url", [
    ("socks5://u:p@1.2.3.4:1080", "socks5://u:p@1.2.3.4:1080"),
    ("SOCKS5H://u:p@1.2.3.4:1080", "socks5://u:p@1.2.3.4:1080"),
    ("socks4a://1.2.3.4:1080", "socks4://1.2.3.4:1080"),
    ("http://1.2.3.4:8080", "http://1.2.3.4:8080"),
    ("1.2.3.4:1080:login:pa:ss", "socks5://login:pa:ss@1.2.3.4:1080"),
    ("login:pass@1.2.3.4:1080", "socks5://login:pass@1.2.3.4:1080"),
    ("1.2.3.4:1080@login:pass", "socks5://login:pass@1.2.3.4:1080"),
    ("user:1234@proxy.example.net:8080", "socks5://user:1234@proxy.example.net:8080"),
    ("1.2.3.4:1080", "socks5://1.2.3.4:1080"),
    ("[2001:db8::1]:1080", "socks5://[2001:db8::1]:1080"),
])
def test_provider_formats_are_accepted(line, url):
    assert normalize_proxy(line) == url


@pytest.mark.parametrize("line", [
    "", "ftp://1.2.3.4:21", "https://1.2.3.4:443", "1.2.3.4", "1.2.3.4:99999",
    "1.2.3.4:port", "bad host:1080", "socks5://1.2.3.4:1080/path",
])
def test_garbage_is_refused_in_russian(line):
    with pytest.raises(ProxyFormatError) as exc:
        parse_proxy(line)
    assert any("а" <= ch <= "я" for ch in str(exc.value).lower())


def test_scheme_explicitness_is_known():
    assert parse_proxy("http://1.2.3.4:80").scheme_explicit is True
    assert parse_proxy("1.2.3.4:80:a:b").scheme_explicit is False


# ── Регрессия: тип в кортеже Telethon берётся из схемы ──────────────────────

@pytest.mark.parametrize("url,ptype", [
    ("socks5://u:p@1.2.3.4:1080", 2),
    ("socks4://1.2.3.4:1080", 1),
    ("http://u:p@1.2.3.4:8080", 3),
])
def test_account_transport_uses_the_recorded_protocol(url, ptype):
    from services.account_manager import _parse_proxy
    parsed = _parse_proxy(url)
    assert parsed is not None
    assert parsed[0] == ptype, (
        "транспорт аккаунта подключает прокси не тем протоколом, что записан")
    assert parsed[1] == "1.2.3.4"


def test_account_transport_understands_provider_format():
    from services.account_manager import _parse_proxy
    assert _parse_proxy("1.2.3.4:1080:login:pass") == (
        2, "1.2.3.4", 1080, True, "login", "pass")


# ── Настоящие прокси на localhost ────────────────────────────────────────────

class _Servers:
    """Эхо-«DC», SOCKS5 (логин/пароль) и HTTP CONNECT (Basic) на asyncio в
    отдельном потоке — чтобы с ними работал и блокирующий PySocks."""

    USER, PASS = "u1", "p1"

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.ports: dict[str, int] = {}

    async def _pipe(self, r, w):
        try:
            while True:
                data = await r.read(65536)
                if not data:
                    break
                w.write(data)
                await w.drain()
        except Exception:
            pass
        finally:
            w.close()

    async def _echo(self, r, w):
        await self._pipe(r, w)

    async def _relay(self, r, w, host, port):
        ur, uw = await asyncio.open_connection(host, port)
        await asyncio.gather(self._pipe(r, uw), self._pipe(ur, w))

    async def _socks5(self, r, w):
        try:
            ver, n = await r.readexactly(2)
            methods = await r.readexactly(n)
            if ver != 5 or 2 not in methods:
                w.write(b"\x05\xff"); await w.drain(); w.close(); return
            w.write(b"\x05\x02"); await w.drain()
            _, ul = await r.readexactly(2)
            user = (await r.readexactly(ul)).decode()
            (pl,) = await r.readexactly(1)
            pw = (await r.readexactly(pl)).decode()
            if (user, pw) != (self.USER, self.PASS):
                w.write(b"\x01\x01"); await w.drain(); w.close(); return
            w.write(b"\x01\x00"); await w.drain()
            _, cmd, _, atyp = await r.readexactly(4)
            if atyp == 1:
                host = socket.inet_ntoa(await r.readexactly(4))
            elif atyp == 3:
                (ln,) = await r.readexactly(1)
                host = (await r.readexactly(ln)).decode()
            else:
                w.close(); return
            (port,) = struct.unpack("!H", await r.readexactly(2))
            w.write(b"\x05\x00\x00\x01" + socket.inet_aton("127.0.0.1") + b"\x00\x00")
            await w.drain()
            await self._relay(r, w, host, port)
        except Exception:
            w.close()

    async def _http(self, r, w):
        import base64
        try:
            head = await r.readuntil(b"\r\n\r\n")
            lines = head.decode().split("\r\n")
            method, target, _ = lines[0].split(" ", 2)
            auth = [x for x in lines if x.lower().startswith("proxy-authorization:")]
            want = "basic " + base64.b64encode(f"{self.USER}:{self.PASS}".encode()).decode()
            if method != "CONNECT":
                w.write(b"HTTP/1.1 405 Method Not Allowed\r\n\r\n"); await w.drain(); w.close(); return
            if not auth or auth[0].split(":", 1)[1].strip().lower() != want.lower():
                w.write(b"HTTP/1.1 407 Proxy Authentication Required\r\n\r\n"); await w.drain(); w.close(); return
            host, port = target.rsplit(":", 1)
            w.write(b"HTTP/1.1 200 Connection established\r\n\r\n"); await w.drain()
            await self._relay(r, w, host, int(port))
        except Exception:
            w.close()

    def _run(self):
        asyncio.set_event_loop(self.loop)

        async def boot():
            for name, handler in (("echo", self._echo), ("socks5", self._socks5),
                                  ("http", self._http)):
                srv = await asyncio.start_server(handler, "127.0.0.1", 0)
                self.ports[name] = srv.sockets[0].getsockname()[1]
            self.ready.set()

        self.loop.run_until_complete(boot())
        self.loop.run_forever()

    def __enter__(self):
        self.thread.start()
        assert self.ready.wait(5)
        return self

    def __exit__(self, *a):
        self.loop.call_soon_threadsafe(self.loop.stop)


@pytest.fixture(scope="module")
def servers():
    with _Servers() as s:
        yield s


def _through(parsed: tuple, target_port: int) -> bytes:
    import socks  # PySocks — тем же путём, что account_manager.test_proxy
    s = socks.socksocket()
    s.set_proxy(parsed[0], parsed[1], parsed[2], rdns=True,
                username=parsed[4], password=parsed[5])
    s.settimeout(5)
    try:
        s.connect(("127.0.0.1", target_port))
        s.sendall(b"ping")
        return s.recv(4)
    finally:
        s.close()


def test_http_proxy_really_carries_the_connection(servers):
    """Без исправления кортеж говорил SOCKS5, и к HTTP-прокси соединение не
    устанавливалось вовсе."""
    from services.account_manager import _parse_proxy
    url = f"http://u1:p1@127.0.0.1:{servers.ports['http']}"
    assert _through(_parse_proxy(url), servers.ports["echo"]) == b"ping"


def test_socks5_proxy_still_works(servers):
    from services.account_manager import _parse_proxy
    url = f"socks5://u1:p1@127.0.0.1:{servers.ports['socks5']}"
    assert _through(_parse_proxy(url), servers.ports["echo"]) == b"ping"


def test_provider_line_gets_its_real_protocol_detected(servers):
    target = ("127.0.0.1", servers.ports["echo"])

    async def go():
        h = await detect_proxy_scheme(
            f"127.0.0.1:{servers.ports['http']}:u1:p1", timeout=3, target=target)
        s5 = await detect_proxy_scheme(
            f"127.0.0.1:{servers.ports['socks5']}:u1:p1", timeout=3, target=target)
        return h, s5

    h, s5 = asyncio.run(go())
    assert h["ok"] and h["scheme"] == "http"
    assert h["url"] == f"http://u1:p1@127.0.0.1:{servers.ports['http']}"
    assert s5["ok"] and s5["scheme"] == "socks5"


def test_explicit_scheme_is_not_overridden(servers):
    """Схему, указанную владельцем, проверка не подменяет: HTTP-порт,
    записанный как socks5://, — это отказ, а не тихая перезапись."""
    target = ("127.0.0.1", servers.ports["echo"])
    res = asyncio.run(detect_proxy_scheme(
        f"socks5://u1:p1@127.0.0.1:{servers.ports['http']}", timeout=3, target=target))
    assert res["ok"] is False


def test_recheck_finds_the_right_protocol_for_a_saved_proxy(servers):
    target = ("127.0.0.1", servers.ports["echo"])
    res = asyncio.run(detect_proxy_scheme(
        f"socks5://u1:p1@127.0.0.1:{servers.ports['http']}", timeout=3,
        target=target, recheck_scheme=True))
    assert res["ok"] and res["scheme"] == "http"


def test_wrong_password_is_named(servers):
    target = ("127.0.0.1", servers.ports["echo"])
    res = asyncio.run(detect_proxy_scheme(
        f"socks5://u1:WRONG@127.0.0.1:{servers.ports['socks5']}", timeout=3,
        target=target))
    assert res["ok"] is False
    assert "парол" in res["error"] or "отказ" in res["error"].lower() or "соединение" in res["error"]
