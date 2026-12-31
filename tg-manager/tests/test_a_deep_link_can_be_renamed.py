"""Ссылку бота можно переименовать, не теряя её и её клики.

Имя — то, чем владелец отличает ссылки друг от друга, и единственное, что
можно поправить безопасно: start_param уже роздан людям, а клики и уникальные
посетители накоплены на этой строке. Раньше опечатка в названии означала
«удалить и создать заново»: ссылка у людей переставала работать, счётчики
обнулялись. Замыслы 2, 8 и 10 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_api.py").read_text(encoding="utf-8")
JS = (ROOT / "mini_app" / "screens" / "app_bot_tools.js").read_text(encoding="utf-8")


def _body() -> str:
    return API[API.index("async def rename_deeplink"):API.index("async def delete_deeplink")]


def test_the_route_exists_before_the_delete() -> None:
    assert 'app.router.add_post("/api/miniapp/deeplink/{link_id}", rename_deeplink)' in API


def test_the_start_param_is_never_touched() -> None:
    body = _body()
    update = body[body.index("UPDATE bot_deep_links"):body.index("RETURNING")]
    assert "start_param" not in update, update
    assert "SET name=$3" in update


def test_the_owner_scope_is_in_the_statement() -> None:
    body = _body()
    assert "SELECT bot_id FROM managed_bots WHERE added_by=$2" in body
    assert "deleted_at IS NULL" in body
    assert '_err("Ссылка не найдена — возможно, она удалена", 404)' in body


def test_an_empty_name_is_refused() -> None:
    body = _body()
    assert '_err("Назовите ссылку", 400)' in body
    assert "validate_string(body.get(\"name\"), max_len=200)" in body


def test_the_row_offers_the_rename() -> None:
    assert "renameDl" in JS
    assert 'aria-label="Переименовать ссылку"' in JS
    i = JS.index("async function renameDl")
    body = JS[i:JS.index("async function deleteDl")]
    assert "'/api/miniapp/deeplink/' + Number(linkId)" in body
    assert "Назовите ссылку" in body
    # Неизменённое имя запроса не посылает.
    assert "name === String(current || '').trim()) return;" in body
