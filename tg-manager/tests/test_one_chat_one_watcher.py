"""Один чат — один перехват на аккаунт.

Повторное добавление того же чата заводило ВТОРОЙ перехват: те же сообщения
попадали во «Входящие» дважды, а аккаунт читал чат двойным темпом — лишний риск
на ровном месте. Записан чат мог быть по-разному (`@чат`, `t.me/чат`, `чат`), и
по сырой строке дубль не ловился. Замыслы 2, 8 и 10 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ENGINE = (ROOT / "services" / "keyword_watcher.py").read_text(encoding="utf-8")
API = (ROOT / "services" / "mini_app_keywords.py").read_text(encoding="utf-8")
JS = (ROOT / "mini_app" / "screens" / "app_complaints_audience.js").read_text(encoding="utf-8")
HTML = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")


@pytest.mark.parametrize("written", [
    "@Чат", "чат", "ЧАТ", "https://t.me/чат", "t.me/чат/", "telegram.me/Чат", " @чат ",
])
def test_the_same_chat_written_any_way_is_one_chat(written: str) -> None:
    from services.keyword_watcher import chat_key
    assert chat_key(written) == "чат"


def test_the_numeric_chat_survives_the_key() -> None:
    from services.keyword_watcher import chat_key
    assert chat_key("-1001234567890") == "-1001234567890"


def test_the_check_and_the_insert_are_one_transaction() -> None:
    body = ENGINE[ENGINE.index("async def create_watcher"):ENGINE.index("async def list_watchers")]
    assert "conn.transaction()" in body
    assert "pg_advisory_xact_lock" in body, (
        "без замка два быстрых нажатия разойдутся между проверкой и вставкой")
    assert "WatcherExists" in body


def test_the_refusal_carries_the_way_out() -> None:
    cls = ENGINE[ENGINE.index("class WatcherExists"):ENGINE.index("def chat_key")]
    assert "self.watcher_id" in cls and "self.keywords" in cls
    assert '"watcher_id": exc.watcher_id' in API and '"keywords": exc.keywords' in API
    assert "status=409" in API


def test_the_api_hands_the_refusal_body_to_the_screen() -> None:
    assert "error.body = (_j && typeof _j === 'object') ? _j : null;" in HTML


def test_the_screen_offers_to_add_the_words_instead() -> None:
    body = JS[JS.index("async function submitKwWatcher"):JS.index("async function kwToggle")]
    assert "e.status === 409" in body and "e.body.watcher_id" in body
    assert "/keywords'" in body, "экран не умеет дописать слова в существующий перехват"
    # Слова, которые уже ловятся, второй раз не предлагаем.
    assert "Этот чат уже ловится этим аккаунтом с теми же словами" in body
    assert "had.concat(fresh)" in body
