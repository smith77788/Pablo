"""Самопиар в свои каналы: {{имя}} не уходит в публичный канал буквально.

Пост в канал (self_promo.channel_post_for → операция mass_publish) не имеет
конкретного получателя, а mass_publish плейсхолдеры получателя не подставляет.
Поэтому {{FIRST_NAME}} в тексте кампании ушёл бы в публичный канал как есть
(«Привет, {{FIRST_NAME}}!»). Текст канала теперь чистится от плейсхолдеров
получателя, не оставляя осиротевшей пунктуации.
"""
from pathlib import Path

from services import self_promo as sp

from tests.worker_source import worker_source

ROOT = Path(__file__).resolve().parents[1]


def _post(body: str) -> str:
    return sp.channel_post_for({"id": 7, "target_kind": "channel",
                                "target_url": "https://t.me/news",
                                "body": body, "button_text": ""})


def test_channel_post_never_carries_a_literal_recipient_token():
    for body in ("Привет, {{first_name}}! Всё свежее тут.",
                 "Смотрите {{FIRST_NAME}}, это важно",
                 "посмотрите {{ Username }} сейчас"):
        out = _post(body)
        assert "{{" not in out


def test_name_greeting_collapses_cleanly():
    # «Привет, {{FIRST_NAME}}!» без получателя → «Привет!», а не «Привет, !»
    out = _post("Привет, {{FIRST_NAME}}! Подписывайтесь.")
    assert out.startswith("Привет! Подписыв")
    assert ", !" not in out and " !" not in out


def test_plain_text_and_link_are_untouched():
    out = _post("Канал с новостями")
    assert out.startswith("Канал с новостями")
    assert "https://t.me/news" in out


def test_mass_publish_uses_the_text_as_is():
    # контракт: у публикации в каналы получателя нет, подстановки она не делает,
    # поэтому чистить плейсхолдеры обязан отправитель текста
    ow = worker_source()  # ядро и драйверы (R7)
    assert "async def _exec_mass_publish" in ow
    assert "broadcaster._render" not in ow.split("async def _exec_mass_publish", 1)[1][:4000]
