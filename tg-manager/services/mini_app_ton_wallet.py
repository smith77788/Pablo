"""Публичный TON-портфель. Не авторизует владельца и ничего не подписывает."""
from __future__ import annotations

import base64
import binascii
import json
import re
from datetime import UTC, datetime

import aiohttp
from aiohttp import web

_TONAPI = {"mainnet": "https://tonapi.io", "testnet": "https://testnet.tonapi.io"}
_MAX_RESPONSE = 2 * 1024 * 1024


def parse_ton_address(value: str, network: str = "mainnet") -> str:
    """Проверить raw/friendly адрес, CRC16-XMODEM и флаг тестовой сети."""
    if network not in _TONAPI or not isinstance(value, str):
        raise ValueError("Неизвестная сеть TON")
    if re.fullmatch(r"(?:0|-1):[a-fA-F0-9]{64}", value):
        return value.lower()
    if not re.fullmatch(r"[A-Za-z0-9_+/\-]{48}", value):
        raise ValueError("Неверный адрес TON")
    try:
        raw = base64.b64decode(value.replace("-", "+").replace("_", "/"), validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("Неверный адрес TON") from exc
    if len(raw) != 36 or binascii.crc_hqx(raw[:34], 0).to_bytes(2, "big") != raw[34:]:
        raise ValueError("Неверная контрольная сумма адреса TON")
    if raw[0] & 0x7f not in (0x11, 0x51) or raw[1] not in (0, 255):
        raise ValueError("Неподдерживаемый формат адреса TON")
    if raw[0] & 0x80 and network != "testnet":
        raise ValueError("Тестовый адрес требует тестовую сеть")
    return f"{0 if raw[1] == 0 else -1}:" + raw[2:34].hex()


async def _tonapi_get(session, network: str, path: str, params=None) -> dict:
    # Ни домен, ни протокол, ни путь запроса клиент не выбирает. Редиректы запрещены.
    async with session.get(_TONAPI[network] + path, params=params, allow_redirects=False) as resp:
        if resp.status != 200:
            raise ValueError("TONAPI временно не отдаёт данные. Попробуйте позже")
        body = bytearray()
        async for chunk in resp.content.iter_chunked(65536):
            body.extend(chunk)
            if len(body) > _MAX_RESPONSE:
                raise ValueError("Ответ TONAPI слишком большой")
        data = json.loads(body)
        if not isinstance(data, dict):
            raise TypeError("Некорректный ответ TONAPI")
        return data


def _nft_item(item: dict) -> dict | None:
    """Метаданные — недоверенные данные; URL и изображения не транслируются."""
    if not isinstance(item, dict):
        return None
    try:
        address = parse_ton_address(item.get("address"), "testnet")
    except ValueError:
        return None
    metadata = item.get("metadata")
    name = metadata.get("name") if isinstance(metadata, dict) else None
    collection = item.get("collection")
    collection_name = collection.get("name") if isinstance(collection, dict) else None
    return {
        "address": address,
        "name": name[:200] if isinstance(name, str) else "Без названия",
        "collection": collection_name[:200] if isinstance(collection_name, str) else "",
        "verified": item.get("verified") is True,
    }


def setup_routes(app: web.Application, pool) -> None:
    """Маршрут доступен только авторизованному владельцу. В БД ничего не хранится."""
    from services.mini_app_api import _err, _get_uid, _json_resp, _list_limit, log
    from services.security import validate_integer

    async def tonconnect_manifest(request: web.Request) -> web.Response:
        from services.integration_origin import configured_origin

        base = configured_origin()
        if not base.startswith("https://"):
            return _err("Для подключения кошелька нужен публичный защищённый адрес приложения", 503)
        return web.json_response({
            "url": base + "/miniapp/",
            "name": "Infragram",
            "iconUrl": base + "/miniapp/tonconnect-icon.png",
        }, headers={"Cache-Control": "public, max-age=300", "Access-Control-Allow-Origin": "*"})

    async def ton_wallet_portfolio(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Требуется вход в Infragram", 401)
        try:
            network = request.query.get("network", "mainnet")
            address = parse_ton_address(request.query.get("address", ""), network)
            raw_limit = request.rel_url.query.get("limit")
            if raw_limit is not None and validate_integer(raw_limit, min_val=1, max_val=50) is None:
                raise ValueError("Неверная страница портфеля")
            limit = _list_limit(request, 20, 50)
            offset = int(request.query.get("offset", "0"))
            if not 0 <= offset <= 100000:
                raise ValueError("Неверная страница портфеля")
        except (ValueError, TypeError) as exc:
            return _err(str(exc) if isinstance(exc, ValueError) else "Неверный адрес TON", 400)
        try:
            timeout = aiohttp.ClientTimeout(total=15, connect=5)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                account = await _tonapi_get(session, network, "/v2/accounts/" + address)
                nfts = await _tonapi_get(session, network, "/v2/accounts/" + address + "/nfts",
                                         {"limit": limit + 1, "offset": offset,
                                          "indirect_ownership": "false"})
            balance = account.get("balance")
            items = nfts.get("nft_items")
            if not isinstance(balance, int) or isinstance(balance, bool) or balance < 0 or not isinstance(items, list):
                raise ValueError("Некорректный ответ TONAPI")
            result = {
                "address": address, "network": network, "balance_nano": str(balance),
                "ownership_verified": False, "source": "TONAPI",
                "updated_at": datetime.now(UTC).isoformat(),
                "items": [nft for item in items[:limit] if (nft := _nft_item(item))],
                "offset": offset, "limit": limit, "has_more": len(items) > limit,
            }
            response = _json_resp(result)
            response.headers["Cache-Control"] = "no-store"
            return response
        except (aiohttp.ClientError, TimeoutError, ValueError, TypeError, KeyError) as exc:
            log.warning('Портфель кошелька недоступен: uid=%d network=%s error_type=%s',
                        uid, network, type(exc).__name__)
            return _err("Не удалось получить портфель TONAPI. Попробуйте позже", 503)

    app.router.add_get("/api/miniapp/ton-wallet/portfolio", ton_wallet_portfolio)
    app.router.add_get("/tonconnect-manifest.json", tonconnect_manifest)
