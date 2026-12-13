"""Тело POST/PUT нельзя терять из-за `can_read_body`.

`request.can_read_body` в части клиентов/версий aiohttp — False при живом теле.
Ручка, которая читает JSON только при этом флаге, молча теряет параметры:

  * `global_presence_launch` не видел `confirmed_title_review` /
    `confirmed_destination` и отвечал 409 на честный запуск плана;
  * `accounts/check` терял `spambot:False` (уже вылечено);
  * `toggle_bot` терял `{"active": false}` — пауза превращалась во включение.

Контракт: `await request.json()` без предусловия, пустое/битое тело — `{}`.
Флаг `can_read_body` в разборе параметров не участвует.
"""
from __future__ import annotations

import re
from pathlib import Path

from tests.miniapp_source import api_function, api_source

ROOT = Path(__file__).resolve().parents[1]

# `request.json() if request.can_read_body` / `if getattr(request, "can_read_body", …)`
GATED_JSON = re.compile(
    r"request\.json\(\)\s+if\s+(?:getattr\(request,\s*[\"']can_read_body[\"']"
    r"|request\.can_read_body)"
)


def test_mutating_handlers_read_json_without_can_read_body_gate():
    offenders: list[str] = []
    for path in sorted((ROOT / "services").rglob("*.py")):
        src = path.read_text("utf-8")
        for match in GATED_JSON.finditer(src):
            line = src.count("\n", 0, match.start()) + 1
            offenders.append(f"{path.name}:{line}")
    assert not offenders, (
        "request.json() поставлен под can_read_body — при False живое тело "
        "молча теряется. Читайте JSON всегда:\n  " + "\n  ".join(offenders)
    )


def test_shape_middleware_is_not_gated_on_can_read_body():
    """Слой формы тела тоже не должен зависеть от лживого флага."""
    mw = api_function("json_object_body_middleware")
    assert not re.search(r"(and|if)\s+request\.can_read_body", mw), (
        "json_object_body_middleware снова режет проверку тела по can_read_body"
    )
    assert "await request.read()" in mw


def test_launch_reads_confirmation_from_body():
    """Запуск плана обязан видеть подтверждения из тела, а не только из query."""
    launch = api_function("global_presence_launch")
    assert "confirmed_title_review" in launch and "confirmed_destination" in launch
    assert not GATED_JSON.search(launch), (
        "global_presence_launch снова читает тело только при can_read_body"
    )
    assert "await request.json()" in launch, (
        "global_presence_launch перестал читать тело запроса"
    )


def test_api_layer_still_exposes_the_launch_contract():
    """Самоописка: api_function нашёл launch и middleware, иначе проверки слепы."""
    src = api_source()
    assert "global_presence_launch" in src and "json_object_body_middleware" in src
