# Copyright 2025 BitterSecurity
# Copyright 2026 Infragram
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Reachability + model probe for a self-hosted / Ollama LLM endpoint.

Adapted from Decepticon (BitterSecurity), ``config/ollama_probe.py`` at commit
39dea04949ec9016cb6cc844dfae36e1689861f2 (v2.2.2), Apache-2.0. See
``third_party/decepticon-NOTICE.md`` for what was taken and changed.

What this does, and why Infragram wanted it. Infragram can route AI to a
self-hosted model (the ``ollama`` provider, configured from ``OLLAMA_BASE_URL``
/ ``OLLAMA_MODELS``, or a llama.cpp server with ``OLLAMA_API_KEY``). That
endpoint was wired in blind: when it was down, mis-bound or the model was not
pulled, the gateway just failed over silently and the owner's "Own LLM" looked
dead with no reason. This probe gives a concrete verdict:

  * ``GET /api/tags`` — reachability, with the classic traps named: a loopback
    base from inside a container, connection refused (Ollama bound to
    127.0.0.1 only), DNS and timeout.
  * ``POST /api/show`` — the model is actually pulled on the host, plus whether
    it advertises the ``tools`` capability.

Each step returns a :class:`ProbeResult` with a machine-readable ``code`` so the
caller can render its own message (Infragram shows the owner Russian text and
never leaks these English strings). Changes from upstream: the WSL2-specific
diagnostics and Decepticon-agent wording were dropped (this runs on a Linux
container, and Infragram's self-hosted model is used for plain chat, so the
``tools`` capability is reported, not required); a ``code`` field was added to
every result; the module is stdlib-only and has no import-time side effects.

Best-effort: never raises out of the probe helpers; transport and HTTP errors
come back as an unsuccessful :class:`ProbeResult`.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

# Ollama reports a model's capabilities under ``capabilities`` in /api/show
# responses on Ollama 0.3+ (released 2024-08). Models like qwen3-coder,
# llama3.3, mistral-small3 advertise ``tools``; smaller or legacy models often
# don't. Infragram uses the self-hosted model for plain chat, so a missing
# ``tools`` capability is reported, not treated as a failure.
_TOOLS_CAPABILITY = "tools"

# Local Ollama / llama.cpp vs Ollama Cloud (https://ollama.com): they probe
# different endpoints with different auth, so callers separate requested models
# by provider prefix before probing.
LOCAL_OLLAMA_PREFIXES = ("ollama_chat", "ollama")
CLOUD_OLLAMA_PREFIXES = ("ollama_cloud",)
_OLLAMA_PROVIDER_PREFIXES = LOCAL_OLLAMA_PREFIXES + CLOUD_OLLAMA_PREFIXES

# Ollama Cloud's default base is the OpenAI-compatible ``/v1`` path, but the
# native ``/api/tags`` and ``/api/show`` endpoints live at the root.
# ``_native_api_base`` strips a trailing ``/v1`` so the probe targets them.
_CLOUD_DEFAULT_BASE = "https://ollama.com"

_HttpOpener = Callable[[Any, float], Any]


@dataclass(frozen=True)
class ProbeResult:
    """Outcome of one probe step.

    ``ok`` — did the step pass. ``code`` — a short machine-readable tag so the
    caller can render its own (localized) message; ``""`` means a clean pass.
    ``message`` — an English operator hint for logs; ``None`` means silent pass.
    """

    ok: bool
    code: str = ""
    message: str | None = None


def has_ollama_route(
    model_ids: Iterable[str],
    prefixes: Iterable[str] = _OLLAMA_PROVIDER_PREFIXES,
) -> bool:
    """True when at least one requested model uses an Ollama provider prefix."""
    wanted = {p.lower() for p in prefixes}
    for model_id in model_ids:
        prefix = model_id.split("/", 1)[0].lower()
        if prefix in wanted:
            return True
    return False


def extract_ollama_models(
    model_ids: Iterable[str],
    prefixes: Iterable[str] = _OLLAMA_PROVIDER_PREFIXES,
) -> list[str]:
    """Strip the Ollama provider prefix; skip non-Ollama and bare-prefix entries."""
    wanted = {p.lower() for p in prefixes}
    out: list[str] = []
    for model_id in model_ids:
        prefix, _, tag = model_id.partition("/")
        if prefix.lower() in wanted and tag:
            out.append(tag)
    return out


def _native_api_base(base_url: str) -> str:
    """Return the native Ollama API root for a (possibly ``/v1``) base.

    Infragram configures the ``ollama`` provider with the OpenAI-compatible base
    (``.../v1``); the native ``/api/tags`` and ``/api/show`` endpoints live at
    the root, so a trailing ``/v1`` is stripped. Empty base defaults to Ollama
    Cloud.
    """
    base = (base_url or "").strip().rstrip("/")
    if not base:
        return _CLOUD_DEFAULT_BASE
    if base.endswith("/v1"):
        base = base[: -len("/v1")]
    return base or _CLOUD_DEFAULT_BASE


def _build_request(
    url: str,
    *,
    data: bytes | None = None,
    method: str = "GET",
    auth_token: str | None = None,
) -> urllib.request.Request:
    """Build a urllib Request with optional JSON body and Bearer auth.

    Ollama Cloud and a key-protected llama.cpp server want
    ``Authorization: Bearer <key>``; plain local Ollama needs no auth, so
    ``auth_token`` is omitted there.
    """
    headers: dict[str, str] = {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if auth_token:
        headers["Authorization"] = f"Bearer {auth_token}"
    return urllib.request.Request(url, data=data, method=method, headers=headers)


def _default_opener(url_or_request: Any, timeout: float) -> Any:
    return urllib.request.urlopen(url_or_request, timeout=timeout)  # noqa: S310 - http(s) only, admin-triggered


def _classify_transport_error(base_url: str, err: BaseException) -> ProbeResult:
    """Translate a transport error into a coded, hinted result."""
    text = str(err).lower()
    reason = str(getattr(err, "reason", err)).lower()
    combined = f"{text} {reason}"

    if "refused" in combined:
        return ProbeResult(
            False,
            "refused",
            f"Cannot reach {base_url}: connection refused. The model server is "
            "most likely bound to 127.0.0.1 only - relaunch it so it listens on "
            "all interfaces (e.g. OLLAMA_HOST=0.0.0.0:11434 ollama serve).",
        )
    dns_signals = (
        "name or service not known",
        "name resolution",
        "nodename nor servname",
        "temporary failure in name resolution",
        "no address associated",
    )
    if any(signal in combined for signal in dns_signals):
        return ProbeResult(
            False,
            "dns",
            f"Cannot resolve host for {base_url}: check the host name is correct "
            "and reachable from this service.",
        )
    if "timed out" in combined or "timeout" in combined:
        return ProbeResult(
            False,
            "timeout",
            f"Cannot reach {base_url}: request timed out. The host is resolvable "
            "but not answering within the probe window.",
        )
    return ProbeResult(False, "unreachable", f"Cannot reach {base_url}: {err}")


def _auth_result(base_url: str, code: int) -> ProbeResult:
    """Coded result for a 401/403 - a missing or wrong API key."""
    return ProbeResult(
        False,
        "auth",
        f"The model endpoint at {base_url} rejected the request (HTTP {code}): "
        "the API key is missing or invalid.",
    )


def reachability(
    base_url: str,
    *,
    timeout: float = 2.0,
    opener: _HttpOpener | None = None,
    auth_token: str | None = None,
) -> ProbeResult:
    """Probe ``base_url/api/tags``.

    A loopback host is rejected up front: from inside a container it is the
    container itself, never the host running the model. ``auth_token`` attaches
    Bearer auth for a key-protected server; plain local Ollama omits it.
    """
    if not base_url.strip():
        return ProbeResult(False, "empty_base", "The model endpoint base URL is empty.")

    parts = urlsplit(base_url)
    host = (parts.hostname or "").lower()
    if host in {"localhost", "127.0.0.1", "::1"}:
        return ProbeResult(
            False,
            "loopback",
            f"Base URL {base_url} points at this service's own loopback. From "
            "inside a container localhost is the container, never the host - use "
            "the host's reachable address instead.",
        )

    open_url = opener or _default_opener
    request = _build_request(f"{base_url.rstrip('/')}/api/tags", auth_token=auth_token)
    try:
        with open_url(request, timeout) as resp:
            status = getattr(resp, "status", 200)
            if status >= 400:
                return ProbeResult(
                    False, "http_error",
                    f"The model endpoint responded with HTTP {status} at {base_url}.",
                )
            return ProbeResult(True)
    except urllib.error.HTTPError as err:
        if err.code in (401, 403):
            return _auth_result(base_url, err.code)
        return ProbeResult(
            False, "http_error",
            f"The model endpoint responded with HTTP {err.code} at {base_url}: {err.reason}",
        )
    except (urllib.error.URLError, OSError) as err:
        return _classify_transport_error(base_url, err)


def tool_capability(
    base_url: str,
    model: str,
    *,
    timeout: float = 5.0,
    opener: _HttpOpener | None = None,
    auth_token: str | None = None,
) -> ProbeResult:
    """Confirm ``model`` is pulled on the host (``/api/show``) and report whether
    it advertises the ``tools`` capability.

    Codes: ``""`` pulled and tool-capable; ``no_tools`` pulled but no tools;
    ``no_capabilities`` pulled, capabilities not reported (older Ollama);
    ``not_pulled`` the model is not on the host; ``auth``/``http_error``/
    ``bad_json``/transport codes otherwise.
    """
    if not base_url.strip() or not model.strip():
        return ProbeResult(False, "empty_base",
                           "Missing endpoint base URL or model name for the capability probe.")

    open_url = opener or _default_opener
    payload = json.dumps({"name": model}).encode("utf-8")
    request = _build_request(
        f"{base_url.rstrip('/')}/api/show",
        data=payload,
        method="POST",
        auth_token=auth_token,
    )

    try:
        with open_url(request, timeout) as resp:
            body = resp.read()
    except urllib.error.HTTPError as err:
        if err.code == 404:
            return ProbeResult(
                False, "not_pulled",
                f"Model {model!r} is not pulled on this host. Run: ollama pull {model}",
            )
        if err.code in (401, 403):
            return _auth_result(base_url, err.code)
        return ProbeResult(
            False, "http_error",
            f"/api/show returned HTTP {err.code} for {model!r}: {err.reason}",
        )
    except (urllib.error.URLError, OSError) as err:
        return _classify_transport_error(base_url, err)

    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return ProbeResult(False, "bad_json",
                           f"/api/show returned a non-JSON body for {model!r}.")

    capabilities = data.get("capabilities") if isinstance(data, dict) else None
    if not isinstance(capabilities, list):
        # Older Ollama (< 0.3) doesn't ship the capabilities field - can't tell,
        # treat as a soft pass.
        return ProbeResult(
            True, "no_capabilities",
            f"The endpoint did not report capabilities for {model!r} (Ollama < 0.3?).",
        )

    if _TOOLS_CAPABILITY in capabilities:
        return ProbeResult(True)

    return ProbeResult(
        True, "no_tools",
        f"Model {model!r} is pulled but does not advertise the 'tools' "
        f"capability (reported: {capabilities}).",
    )


def probe(
    base_url: str,
    models: Iterable[str],
    *,
    opener: _HttpOpener | None = None,
    auth_token: str | None = None,
) -> list[ProbeResult]:
    """Reachability, then per-model capability. Returns the results in order;
    an unreachable endpoint short-circuits after the reachability result."""
    results: list[ProbeResult] = []
    reach = reachability(base_url, opener=opener, auth_token=auth_token)
    results.append(reach)
    if not reach.ok:
        return results
    for model in models:
        results.append(tool_capability(base_url, model, opener=opener, auth_token=auth_token))
    return results


def probe_cloud(
    base_url: str,
    models: Iterable[str],
    *,
    api_key: str,
    opener: _HttpOpener | None = None,
) -> list[ProbeResult]:
    """Ollama Cloud reachability + per-model capability. Requires a Bearer API
    key, and targets the native API root (not the ``/v1`` path)."""
    if not api_key.strip():
        return [ProbeResult(False, "auth",
                            "Ollama Cloud is selected but no API key is set.")]
    native = _native_api_base(base_url)
    return probe(native, models, opener=opener, auth_token=api_key)


__all__ = [
    "CLOUD_OLLAMA_PREFIXES",
    "LOCAL_OLLAMA_PREFIXES",
    "ProbeResult",
    "extract_ollama_models",
    "has_ollama_route",
    "probe",
    "probe_cloud",
    "reachability",
    "tool_capability",
]
