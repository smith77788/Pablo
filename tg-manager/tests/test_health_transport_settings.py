"""A routing error is never interpreted as permission to use a direct session."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from services.health_transport_settings import InvalidHealthTransportSettings, load, prime


@pytest.mark.asyncio
@pytest.mark.parametrize(("raw", "expected"), [
    (None, ("allow_direct", "")),
    ("{}", ("allow_direct", "")),
    ('{"proxy_policy":null,"ipv6_subnet":""}', ("allow_direct", "")),
    ('{"proxy_policy":" STRICT ","ipv6_subnet":"2001:db8::1234/64"}', ("strict", "2001:db8::/64")),
    ({"proxy_policy": "strict"}, ("strict", "")),
])
async def test_settings_return_one_owner_snapshot(raw, expected):
    pool = AsyncMock()
    pool.fetchval.return_value = raw
    result = await load(pool, 456)
    assert (result.proxy_policy, result.ipv6_subnet) == expected
    pool.fetchval.assert_awaited_once_with("SELECT settings_json FROM platform_users WHERE user_id=$1", 456)


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", [
    "", "{bad", "null", "[]", "true", '{"proxy_policy":"missing"}',
    '{"proxy_policy":true}', '{"proxy_policy":"strict","proxy_policy":"allow_direct"}',
    '{"ipv6_subnet":1}', '{"ipv6_subnet":"bad"}', '{"ipv6_subnet":"192.0.2.0/24"}',
    '{"ipv6_subnet":"2001:db8::/127"}', '{"ipv6_subnet":"2001:db8::1/128"}',
    '{"proxy_policy":NaN}',
])
async def test_bad_settings_cannot_weaken_route(raw):
    pool = AsyncMock()
    pool.fetchval.return_value = raw
    with pytest.raises(InvalidHealthTransportSettings):
        await load(pool, 456)


@pytest.mark.asyncio
async def test_budget_does_not_publish_either_value_if_map_never_returns(monkeypatch):
    from services import account_manager, health_transport_settings

    pool = AsyncMock()
    pool.fetchval.return_value = '{"proxy_policy":"allow_direct","ipv6_subnet":""}'
    monkeypatch.setattr(health_transport_settings, "_BOOTSTRAP_TIMEOUT_S", 0.04)
    monkeypatch.setattr(account_manager, "_OWNER_PROXY_POLICY", {456: "strict"})
    monkeypatch.setattr(account_manager, "_OWNER_IPV6_SUBNET", {456: "2001:db8::/64"})

    async def blocked(_pool, _owner):
        await asyncio.Event().wait()

    monkeypatch.setattr(account_manager, "prime_account_transport", blocked)
    with pytest.raises(TimeoutError):
        await prime(pool, 456)
    assert account_manager._OWNER_PROXY_POLICY == {456: "strict"}
    assert account_manager._OWNER_IPV6_SUBNET == {456: "2001:db8::/64"}
