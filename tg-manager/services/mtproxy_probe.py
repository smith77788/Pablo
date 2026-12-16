"""Проверка MTProto-прокси (MTProxy) настоящим обменом MTProto.

MTProxy не туннель: HTTP-запрос через него не пройдёт, а открытый TCP-порт
ничего не говорит о том, пускает ли он к Telegram. Все прежние проверки
(``probe_proxy``, сторож, гео, бот) ходили через aiohttp_socks и для такого
прокси дали бы «мёртв» всегда. Поэтому здесь — то же подключение, что у
аккаунта: Telethon с классом соединения под секрет, пустая сессия,
``connect()``. Он выполняет создание ключа (req_pq → DH) через прокси до DC,
то есть доказывает ровно то, что нужно аккаунту. Ключ одноразовый, ни к какому
аккаунту не привязан и после проверки выбрасывается.
"""
from __future__ import annotations

import asyncio
import logging
import time

log = logging.getLogger(__name__)


def is_mtproto(plain_url: str | None) -> bool:
    from services.proxy_format import try_parse_proxy

    p = try_parse_proxy(plain_url or "")
    return bool(p and p.is_mtproto)


async def probe_mtproxy(plain_url: str, timeout: float = 10.0) -> dict:
    """{ok, latency_ms?, error?} — как у ``proxy_selector.probe_proxy``."""
    from services.proxy_format import (
        ProxyFormatError,
        mtproxy_connection_class,
        parse_proxy,
    )

    try:
        p = parse_proxy(plain_url)
    except ProxyFormatError as exc:
        return {"ok": False, "error": str(exc)}
    if not p.is_mtproto:
        return {"ok": False, "error": "Это не MTProto-прокси"}
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession

        from config import TG_API_HASH, TG_API_ID
    except Exception:
        return {"ok": False, "error": "Клиент Telegram недоступен на сервере"}
    client = TelegramClient(
        StringSession(), int(TG_API_ID), TG_API_HASH,
        connection=mtproxy_connection_class(p.secret),
        proxy=(p.host, p.port, p.secret),
        connection_retries=0, request_retries=0, timeout=timeout,
        receive_updates=False)
    t0 = time.monotonic()
    try:
        await asyncio.wait_for(client.connect(), timeout + 2.0)
        ok = bool(client.is_connected())
        ms = int((time.monotonic() - t0) * 1000)
        return {"ok": ok, "latency_ms": ms} if ok else {
            "ok": False, "error": "MTProto-прокси не пропустил соединение с Telegram"}
    except asyncio.TimeoutError:
        return {"ok": False, "error": "MTProto-прокси не ответил за отведённое время"}
    except Exception as exc:
        log.debug("probe_mtproxy: %s", type(exc).__name__)
        return {"ok": False, "error": "MTProto-прокси не пропустил соединение с Telegram"}
    finally:
        try:
            await asyncio.wait_for(client.disconnect(), 5.0)
        except Exception:
            pass


async def alive_if_mtproto(plain: str) -> dict | None:
    """Для MTProto-прокси — {alive, latency_ms} настоящим обменом; иначе None.

    MTProxy не туннель: проверка «HTTP через прокси» к нему неприменима.
    """
    if not is_mtproto(plain):
        return None
    res = await probe_mtproxy(plain)
    return {"alive": bool(res.get("ok")), "latency_ms": res.get("latency_ms")}
