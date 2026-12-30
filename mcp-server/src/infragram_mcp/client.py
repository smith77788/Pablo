"""Fixed-origin, minimized client for source-verified Infragram endpoints."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict

PRODUCTION_API_URL = "https://infragram.up.railway.app"
MAX_RESPONSE_BYTES = 8192
# Newly issued personal API keys use bm_ and 32 random URL-safe bytes.
_KEY_FORMAT = re.compile(r"bm_[A-Za-z0-9_-]{43}\Z")
# Do not permit client HTTP diagnostics to log request or response details.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


class AdapterError(RuntimeError):
    """An intentionally non-sensitive error safe to return to the user."""


class ApiStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: str
    service: str


class Readiness(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ready: bool


class ResourceCounts(BaseModel):
    model_config = ConfigDict(extra="forbid")
    accounts: int
    operations: int


def _positive_int(value: Any) -> bool:
    return type(value) is int and 0 < value <= 2**63 - 1


def _count(value: Any) -> bool:
    return type(value) is int and 0 <= value <= 2**63 - 1


class InfragramClient:
    """Fixed-origin client. A key is never sent to public health endpoints."""

    def __init__(
        self,
        api_url: str = PRODUCTION_API_URL,
        api_key: str | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if api_url.rstrip("/") != PRODUCTION_API_URL:
            raise AdapterError("INFRAGRAM_API_URL must be the verified Infragram HTTPS origin.")
        self._base_url = PRODUCTION_API_URL
        self._api_key = api_key
        self._transport = transport

    def __repr__(self) -> str:
        return "InfragramClient(verified_origin=True)"

    async def _request(
        self,
        method: str,
        path: str,
        *,
        authorized: bool = False,
        body: dict[str, Any] | None = None,
        statuses: tuple[int, ...] = (200,),
    ) -> tuple[int, Any]:
        # The paths and method names below are module-controlled constants.
        headers = {"Accept": "application/json"}
        if authorized:
            if not self._api_key or not _KEY_FORMAT.fullmatch(self._api_key):
                raise AdapterError("Configure a newly issued personal read-only API key.")
            headers["Authorization"] = "Bearer " + self._api_key
        if path == "/mcp":
            headers["Accept"] = "application/json, text/event-stream"
            headers["MCP-Protocol-Version"] = "2025-06-18"
        try:
            async with asyncio.timeout(15), httpx.AsyncClient(
                base_url=self._base_url,
                transport=self._transport,
                timeout=httpx.Timeout(12.0, connect=5.0),
                follow_redirects=False,
                trust_env=False,
            ) as client:
                async with client.stream(
                    method, path, headers=headers, json=body
                ) as response:
                    if response.status_code in (401, 403):
                        raise AdapterError("Read access denied. Check the personal API key and scope.")
                    if response.status_code == 429:
                        raise AdapterError("Infragram rate limit reached. Try again later.")
                    if response.status_code not in statuses:
                        raise AdapterError("Infragram endpoint unavailable.")
                    if response.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
                        raise AdapterError("Invalid upstream response format.")
                    data = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=1024):
                        if len(data) + len(chunk) > MAX_RESPONSE_BYTES:
                            raise AdapterError("Upstream response exceeded the size limit.")
                        data.extend(chunk)
                    try:
                        payload = json.loads(data, parse_constant=_reject_constant, object_pairs_hook=_unique_object)
                    except (ValueError, UnicodeError, RecursionError):
                        raise AdapterError("Invalid upstream JSON.") from None
                    return response.status_code, payload
        except AdapterError:
            raise
        except Exception:
            # Never relay exception bodies, URL text, headers, credentials, or upstream content.
            raise AdapterError("Infragram request failed.") from None

    async def api_status(self) -> ApiStatus:
        _, payload = await self._request("GET", "/api/v1/health")
        if (
            not isinstance(payload, dict)
            or payload.get("status") != "ok"
            or payload.get("service") != "Infragram REST API v1"
        ):
            raise AdapterError("Unexpected liveness response.")
        return ApiStatus(status="ok", service="Infragram REST API v1")

    async def service_readiness(self) -> Readiness:
        code, payload = await self._request("GET", "/health/ready", statuses=(200, 503))
        if not isinstance(payload, dict) or type(payload.get("ok")) is not bool:
            raise AdapterError("Unexpected readiness response.")
        if payload["ok"] != (code == 200):
            raise AdapterError("Inconsistent readiness response.")
        # Do not expose database, latency, worker, poller or other diagnostics.
        return Readiness(ready=payload["ok"])

    async def _require_read_only_key(self) -> None:
        # REST /me is used only locally to reject admin and write-scoped keys.
        # Never send its identity fields to the MCP client.
        _, data = await self._request("GET", "/api/v1/me", authorized=True)
        if (
            not isinstance(data, dict)
            or data.get("admin") is not False
            or data.get("scopes") != ["read"]
            or not _positive_int(data.get("owner_id"))
            or not _positive_int(data.get("key_id"))
        ):
            raise AdapterError("Use a personal key whose only scope is read.")

    async def owned_resource_counts(self) -> ResourceCounts:
        await self._require_read_only_key()
        # The existing native /mcp route supports stateless 2025-06-18 calls.
        # Fixed tool, fixed arguments, no generic proxy, no owner override.
        _, data = await self._request(
            "POST",
            "/mcp",
            authorized=True,
            body={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "infragram_overview", "arguments": {}},
            },
        )
        if (
            not isinstance(data, dict)
            or data.get("jsonrpc") != "2.0"
            or type(data.get("id")) is not int
            or data["id"] != 1
            or "error" in data
            or not isinstance(data.get("result"), dict)
        ):
            raise AdapterError("Infragram overview unavailable.")
        result = data["result"]
        if result.get("isError") is not False:
            raise AdapterError("Infragram overview unavailable.")
        counts = result.get("structuredContent")
        if (
            not isinstance(counts, dict)
            or not _count(counts.get("accounts"))
            or not _count(counts.get("operations"))
        ):
            raise AdapterError("Invalid owner resource summary.")
        # Do not relay upstream content/text, row IDs, CRM counts or unexpected fields.
        return ResourceCounts(accounts=counts["accounts"], operations=counts["operations"])


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(_: str) -> None:
    raise ValueError("Invalid JSON constant")


