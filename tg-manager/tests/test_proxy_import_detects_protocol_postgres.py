"""Сквозной путь: вставка списка поставщика → протокол → база → транспорт.

Настоящие: Postgres (``INFRAGRAM_TEST_DSN``), маршруты мини-аппа
(``mini_app_proxies``) на aiohttp, шифрование ``token_vault``, локальные
SOCKS5- и HTTP-CONNECT-прокси и эхо-«DC» из соседнего теста.

Заменено честно и только то, что в песочнице невозможно:
* защита от внутренних адресов — прокси здесь живут на 127.0.0.1, а её
  смысл как раз в том, чтобы такие адреса не пускать (сама защита покрыта
  ``test_proxy_internal_hosts_rejected.py``);
* адрес «DC Telegram» для рукопожатия → локальный эхо-сервер;
* ``probe_proxy`` (HTTP-запрос к api.telegram.org через прокси) → быстрый
  отказ: внешней сети у песочницы нет, а быстрый отказ — ровно то, что
  видит проверка у прокси, записанного не тем протоколом;
* определение страны по exit-IP (внешний сервис).
"""
from __future__ import annotations

import os
from urllib.parse import urlsplit

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, mini_app_proxies
from services.mini_app_auth import make_token
from tests.test_proxy_scheme_reaches_the_account import _Servers, _through

OWNER = 9718801
KEY = "synthetic-proxy-import-signing-key"


@pytest.fixture(scope="module")
def servers():
    with _Servers() as s:
        yield s


def _app(monkeypatch, pool, servers):
    import services.proxy_format as pf
    import services.proxy_geo as pg
    import services.proxy_selector as ps
    import services.security as sec

    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: KEY)
    monkeypatch.setattr(sec, "proxy_host_problem", lambda _u: None)

    async def _public(_u):
        return True

    async def _public_many(urls, concurrency=20):
        return [True] * len(urls)

    monkeypatch.setattr(sec, "proxy_url_is_public", _public)
    monkeypatch.setattr(sec, "public_proxy_flags", _public_many)
    monkeypatch.setattr(pf, "TELEGRAM_PROBE_TARGET", ("127.0.0.1", servers.ports["echo"]))

    async def _fast_refusal(_url, timeout=10.0):
        return {"ok": False, "error": "Прокси отказал в подключении"}

    monkeypatch.setattr(ps, "probe_proxy", _fast_refusal)

    async def _no_geo(_url, timeout=8.0):
        return {}

    monkeypatch.setattr(pg, "detect_proxy_geo", _no_geo)
    app = web.Application()
    mini_app_proxies.setup_routes(app, pool)
    return app


def _h():
    return {"Authorization": f"Bearer {make_token(OWNER, KEY)}"}


@pytest.mark.asyncio
async def test_provider_list_lands_with_real_protocols_and_heals(monkeypatch, servers):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("requires disposable PostgreSQL")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    from services.account_manager import _parse_proxy
    from services.token_vault import decrypt_token

    hp, sp, echo = servers.ports["http"], servers.ports["socks5"], servers.ports["echo"]
    async with asyncpg.create_pool(dsn, min_size=1, max_size=3) as pool:
        await pool.execute("DELETE FROM user_proxies WHERE owner_id=$1", OWNER)
        try:
            async with TestClient(TestServer(_app(monkeypatch, pool, servers))) as c:
                raw = (f"127.0.0.1:{hp}:u1:p1\n"            # HTTP без схемы
                       f"u1:p1@127.0.0.1:{sp}\n"            # SOCKS5 без схемы
                       f"socks5://u1:p1@localhost:{hp}\n"   # тип указан НЕВЕРНО
                       "мусор\n")
                async with c.post("/api/miniapp/proxies/import", json={"proxies": raw},
                                  headers=_h()) as r:
                    assert r.status == 200
                    rep = await r.json()
                assert rep["added"] == 3 and rep["skipped"] == 1
                assert rep["detected"] == 2 and rep["unanswered"] == 0

                rows = await pool.fetch(
                    "SELECT id, proxy_url, proxy_type, is_alive FROM user_proxies "
                    "WHERE owner_id=$1 ORDER BY id", OWNER)
                assert [r["proxy_type"] for r in rows] == ["http", "socks5", "socks5"]
                assert [r["is_alive"] for r in rows] == [True, True, None]
                assert all(r["proxy_url"].startswith("ENC:") for r in rows), \
                    "креды прокси легли в базу открытым текстом"
                assert decrypt_token(rows[0]["proxy_url"]) == f"http://u1:p1@127.0.0.1:{hp}"

                # Транспорт аккаунта по сохранённой записи реально проходит.
                assert _through(_parse_proxy(rows[0]["proxy_url"]), echo) == b"ping"
                assert _through(_parse_proxy(rows[1]["proxy_url"]), echo) == b"ping"

                wrong = rows[2]["id"]
                async with c.post(f"/api/miniapp/proxy/{wrong}/check", headers=_h()) as r:
                    rep = await r.json()
                assert rep["alive"] is True
                assert rep["healed"]["from"] == "socks5" and rep["healed"]["to"] == "http"
                fixed = await pool.fetchrow(
                    "SELECT proxy_url, proxy_type, is_alive FROM user_proxies WHERE id=$1", wrong)
                assert fixed["proxy_type"] == "http" and fixed["is_alive"] is True
                assert decrypt_token(fixed["proxy_url"]) == f"http://u1:p1@localhost:{hp}"
                assert _through(_parse_proxy(fixed["proxy_url"]), echo) == b"ping"

                # Исправленная запись совпала бы с уже существующей — это дубль,
                # и решать, какой оставить, должен владелец: запись не трогаем.
                async with c.post("/api/miniapp/proxy", headers=_h(),
                                  json={"proxy_url": f"socks5://u1:p1@127.0.0.1:{hp}"}) as r:
                    dup = (await r.json())["id"]
                async with c.post(f"/api/miniapp/proxy/{dup}/check", headers=_h()) as r:
                    rep = await r.json()
                assert rep["alive"] is False and rep["healed"] is None
                assert (await pool.fetchval(
                    "SELECT proxy_type FROM user_proxies WHERE id=$1", dup)) == "socks5"
                await pool.execute("DELETE FROM user_proxies WHERE id=$1", dup)

                # «Проверить все» тем же путём: здоровое больше не трогается.
                async with c.post("/api/miniapp/proxies/check_all", headers=_h()) as r:
                    rep = await r.json()
                assert rep["checked"] == 3 and rep["healed"] == []

                # Одиночное добавление в формате поставщика.
                await pool.execute("DELETE FROM user_proxies WHERE owner_id=$1", OWNER)
                async with c.post("/api/miniapp/proxy", headers=_h(),
                                  json={"proxy_url": f"127.0.0.1:{hp}:u1:p1"}) as r:
                    rep = await r.json()
                assert rep["ok"] and rep["proxy_type"] == "http"
                assert rep["detected"]["scheme"] == "http"
                async with c.post("/api/miniapp/proxy", headers=_h(),
                                  json={"proxy_url": "1.2.3.4:port"}) as r:
                    assert r.status == 400
                    assert "Порт" in (await r.json())["error"]
        finally:
            await pool.execute("DELETE FROM user_proxies WHERE owner_id=$1", OWNER)
