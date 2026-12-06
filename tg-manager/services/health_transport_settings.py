"""Load a validated routing settings snapshot for an owned health check."""
from __future__ import annotations

import asyncio
import ipaddress
import json
from dataclasses import dataclass

from services.proxy_policy import DEFAULT_POLICY, VALID_POLICIES

_BOOTSTRAP_TIMEOUT_S = 3.0


@dataclass(frozen=True)
class HealthTransportSettings:
    proxy_policy: str
    ipv6_subnet: str


class InvalidHealthTransportSettings(ValueError):
    """A saved setting cannot safely be interpreted as a route."""


def _strict_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidHealthTransportSettings
        result[key] = value
    return result


def _reject_constant(_value: str) -> None:
    raise InvalidHealthTransportSettings


def _optional_text(value: object) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise InvalidHealthTransportSettings
    return value.strip()


def _parse(raw: object) -> HealthTransportSettings:
    if raw is None:
        raw = {}  # No user row or SQL NULL, not a malformed JSON document.
    if isinstance(raw, str):
        try:
            raw = json.loads(raw, object_pairs_hook=_strict_object, parse_constant=_reject_constant)
        except (ValueError, RecursionError):
            raise InvalidHealthTransportSettings from None
    if not isinstance(raw, dict):
        raise InvalidHealthTransportSettings
    policy = _optional_text(raw.get("proxy_policy")).lower() or DEFAULT_POLICY
    if policy not in VALID_POLICIES:
        raise InvalidHealthTransportSettings
    subnet = _optional_text(raw.get("ipv6_subnet"))
    if subnet:
        try:
            net = ipaddress.ip_network(subnet, strict=False)
        except ValueError:
            raise InvalidHealthTransportSettings from None
        if net.version != 6 or net.num_addresses <= 2:
            raise InvalidHealthTransportSettings
        subnet = str(net)
    return HealthTransportSettings(policy, subnet)


async def load(pool, owner_id: int) -> HealthTransportSettings:
    raw = await pool.fetchval("SELECT settings_json FROM platform_users WHERE user_id=$1", owner_id)
    return _parse(raw)

async def prime(pool, owner_id: int) -> None:
    """Publish the pair only after the existing owner relay/identity map was read."""
    from services import account_manager

    async with asyncio.timeout(_BOOTSTRAP_TIMEOUT_S):
        settings = await load(pool, owner_id)
        await account_manager.prime_account_transport(pool, owner_id)
    # No await between writing the two settings caches.
    account_manager.set_owner_proxy_policy(owner_id, settings.proxy_policy)
    account_manager.set_owner_ipv6_subnet(owner_id, settings.ipv6_subnet)
