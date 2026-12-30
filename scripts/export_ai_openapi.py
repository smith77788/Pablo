#!/usr/bin/env python3
"""Export a curated public OpenAPI 3.1 liveness contract from aiohttp source.

Never import the application, route modules, workers, or database. Only the
two reviewed public GET routes can be exported. Schema drift fails closed;
it must be individually reviewed before the allowlist is changed.
"""

from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
from typing import Any

PRODUCTION_ORIGIN = "https://infragram.up.railway.app"


def _route_literal(source: str, parent_name: str, path: str, handler: str) -> ast.Call:
    tree = ast.parse(source)
    parents = [node for node in tree.body if isinstance(node, ast.FunctionDef)
               and node.name == parent_name]
    if len(parents) != 1:
        raise ValueError("Reviewed route registration function changed.")
    parent = parents[0]
    matches = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
               and isinstance(node.func, ast.Attribute)
               and node.func.attr == "add_get"
               and node.args and isinstance(node.args[0], ast.Constant)
               and node.args[0].value == path]
    if len(matches) != 1:
        raise ValueError("Reviewed GET route is missing or ambiguous: " + path)
    call = matches[0]
    if (not any(isinstance(statement, ast.Expr) and statement.value is call for statement in parent.body) or
            not isinstance(call.func.value, ast.Attribute) or call.func.value.attr != "router" or
            not isinstance(call.func.value.value, ast.Name) or call.func.value.value.id != "app" or
            len(call.args) != 2 or call.keywords or
            not isinstance(call.args[1], ast.Name) or call.args[1].id != handler):
        raise ValueError("Reviewed GET binding changed: " + path)
    handlers = [node for node in parent.body if isinstance(node, ast.AsyncFunctionDef)
                and node.name == handler]
    if len(handlers) != 1 or handlers[0].decorator_list:
        raise ValueError("Reviewed handler changed: " + path)
    body = handlers[0].body[:]
    if (body and isinstance(body[0], ast.Expr) and
            isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str)):
        body.pop(0)
    if not (len(body) == 1 and isinstance(body[0], ast.Return) and
            isinstance(body[0].value, ast.Call)):
        raise ValueError("Reviewed response is no longer a constant: " + path)
    return body[0].value


def _matches_response(call: ast.Call, function: str) -> bool:
    return (isinstance(call.func, ast.Attribute) and call.func.attr == function
            and isinstance(call.func.value, ast.Name) and call.func.value.id == "web")


def _literal_rest(source: str) -> dict[str, str]:
    call = _route_literal(source, "add_routes", "/api/v1/health", "api_health")
    if not _matches_response(call, "json_response") or len(call.args) != 1 or call.keywords:
        raise ValueError("REST liveness response shape changed.")
    data = ast.literal_eval(call.args[0])
    if data != {"status": "ok", "service": "Infragram REST API v1"}:
        raise ValueError("REST liveness values changed; review before export.")
    return data


def _literal_process(source: str) -> str:
    call = _route_literal(source, "make_app", "/health", "health")
    if not (_matches_response(call, "Response") and not call.args and
            len(call.keywords) == 1 and call.keywords[0].arg == "text"):
        raise ValueError("Process liveness response shape changed.")
    data = ast.literal_eval(call.keywords[0].value)
    if data != "OK":
        raise ValueError("Process liveness value changed; review before export.")
    return data


def build_spec(rest_source: str, webhook_source: str) -> dict[str, Any]:
    rest = _literal_rest(rest_source)
    process = _literal_process(webhook_source)
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "Infragram public liveness API",
            "version": "1.0.0",
            "description": (
                "Minimal public, unauthenticated health checks. This specification intentionally "
                "documents liveness only, not the authenticated management surface or any account, "
                "customer, operation or internal diagnostic data. A successful check does not "
                "demonstrate readiness or the outcome of user operations."
            ),
        },
        "servers": [{"url": PRODUCTION_ORIGIN, "description": "Verified Infragram production HTTPS origin"}],
        "security": [],
        "paths": {
            "/api/v1/health": {"get": {
                "operationId": "getInfrastructureStatus",
                "summary": "Check Infragram REST API liveness",
                "description": (
                    "Use to check whether the public REST API process responds. No credentials or "
                    "query arguments are required. The successful response is a fixed status and "
                    "service label. It does not verify database readiness, account health, project "
                    "availability, or operation completion. Do not use as a proxy for those conditions."
                ),
                "security": [],
                "x-openai-isConsequential": False,
                "responses": {
                    "200": {"description": "REST API is responding.", "content": {"application/json": {
                        "schema": {"type": "object", "required": list(rest),
                                   "additionalProperties": False,
                                   "properties": {key: {"type": "string", "const": value}
                                                  for key, value in rest.items()}},
                        "example": rest,
                    }}},
                    "default": {"description": (
                        "The request did not yield a verified liveness result; do not infer "
                        "readiness or operation status from the failure."
                    )},
                },
            }},
            "/health": {"get": {
                "operationId": "getProcessLiveness",
                "summary": "Check basic process liveness",
                "description": (
                    "Use as a minimal public process check. The successful response is the "
                    "plain-text value OK. No credentials or query arguments are required. "
                    "A responding process can still be unready; do not infer database availability "
                    "or successful operations."
                ),
                "security": [],
                "x-openai-isConsequential": False,
                "responses": {
                    "200": {"description": "Process is responding.", "content": {"text/plain": {
                        "schema": {"type": "string", "const": process}, "example": process,
                    }}},
                    "default": {"description": "No verified process-liveness response."},
                },
            }},
        },
    }


def render_spec(rest_source: str, webhook_source: str) -> str:
    return json.dumps(build_spec(rest_source, webhook_source), indent=2, ensure_ascii=False) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Verify the checked-in export without writing.")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    try:
        text = render_spec(
            (root / "tg-manager/services/rest_api.py").read_text(encoding="utf-8"),
            (root / "tg-manager/services/payment_webhook.py").read_text(encoding="utf-8"),
        )
    except (OSError, ValueError, SyntaxError):
        parser.exit(1, "Public API source contract changed or could not be read; review export.\n")
    path = root / "docs/openapi.json"
    if args.check:
        if not path.is_file() or path.read_bytes() != text.encode("utf-8"):
            parser.exit(1, "Public OpenAPI export is stale. Review and regenerate.\n")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
    print("Public liveness OpenAPI export verified." if args.check else "Public liveness OpenAPI export generated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
