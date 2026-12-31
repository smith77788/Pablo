"""Слова перехвата можно поправить, не теряя пойманное.

Слова были единственной настройкой перехвата, которую нельзя было изменить:
опечатка или новое слово означали «удалить и завести заново», а вместе с
перехватом владелец терял связанные с ним упоминания. Чат и аккаунт здесь
намеренно не меняются — это другой перехват, и заводится он отдельно, иначе
пойманное раньше относилось бы к другому чату. Замыслы 2, 8 и 10.
"""
from __future__ import annotations

from pathlib import Path

from services import keyword_watcher as kw

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_keywords.py").read_text(encoding="utf-8")
SRV = (ROOT / "services" / "keyword_watcher.py").read_text(encoding="utf-8")
JS = (ROOT / "mini_app" / "screens" / "app_complaints_audience.js").read_text(encoding="utf-8")


def test_the_words_go_through_the_same_door() -> None:
    """Нормализация та же, что при создании: регистр, дубли, пустые."""
    body = SRV[SRV.index("async def update_keywords"):SRV.index("async def delete_watcher")]
    assert "normalize_keywords(keywords)" in body
    assert kw.normalize_keywords("Ищу Подрядчика, ищу подрядчика, , НУЖЕН бот") == [
        "ищу подрядчика", "нужен бот"]


def test_an_empty_list_is_refused() -> None:
    body = SRV[SRV.index("async def update_keywords"):SRV.index("async def delete_watcher")]
    assert 'raise ValueError("не указано ни одного ключевого слова")' in body
    # Пустой список молча стёр бы перехват: он перестал бы ловить что угодно.
    assert "if not kws:" in body


def test_the_owner_scope_is_in_the_statement() -> None:
    body = SRV[SRV.index("async def update_keywords"):SRV.index("async def delete_watcher")]
    assert "WHERE id=$1 AND owner_id=$2" in body
    # Чат и аккаунт не трогаем.
    assert "chat_ref" not in body.split('"UPDATE')[1].split('"')[0]
    assert "account_id" not in body.split('"UPDATE')[1].split('"')[0]


def test_the_route_exists_and_answers_honestly() -> None:
    assert '"/api/miniapp/keyword_watcher/{watcher_id}/keywords"' in API
    body = API[API.index("async def watcher_keywords"):API.index("async def watcher_delete")]
    assert '_err("Перехват не найден — возможно, он удалён", 404)' in body
    assert "return _err(str(exc), 400)" in body


def test_the_row_offers_the_edit() -> None:
    assert "kwWords" in JS
    assert "/keywords`" in JS
    assert 'aria-label="Изменить слова перехвата"' in JS
    i = JS.index("async function kwWords")
    body = JS[i:JS.index("async function kwDelete")]
    # Пустое и неизменённое не отправляем, отказ не выдаём за сохранение.
    assert "Нужно хотя бы одно слово" in body
    assert "ничего не поменялось" in body
