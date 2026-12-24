"""Подсказка «ИИ не подключён» знает, кто её читает.

Ключи ИИ платформенные — их задаёт администратор платформы в боте (/admin →
«🤖 AI-ключи»). А три экрана мини-аппа (виртуальный администратор каналов,
разогрев чатов, статус ИИ автоответчика) говорили ЛЮБОМУ владельцу «задайте
ключ в админ-меню». У владельца такого меню нет: совет вёл в тупик, и человек
искал настройку, которой у него не может быть.

Теперь текст один (`ai_providers.ai_missing_hint`) и зависит от роли:
администратору — где настройка, владельцу — чья она.
"""
from __future__ import annotations

import pathlib
from unittest.mock import AsyncMock

import pytest

from services.ai_providers import ai_missing_hint
from tests.miniapp_source import api_function, miniapp_source

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_owner_is_not_sent_to_a_menu_they_do_not_have():
    note = ai_missing_hint("флот молчит", admin=False)
    assert "/admin" not in note and "админ-меню" not in note
    assert "администратор платформы" in note and "флот молчит" in note


def test_admin_is_told_where_the_setting_lives():
    note = ai_missing_hint("флот молчит", admin=True)
    assert "/admin" in note and "AI-ключи" in note


def test_every_screen_takes_the_hint_by_role():
    assert "PRIVACY_MESSAGE" in api_function("ai_status")
    assert "ai_missing_hint" not in api_function("ai_status")
    # Прогрев больше не зависит от наличия ключей у любой роли: отдельный
    # поведенческий тест ниже проверяет именно отказ по конфиденциальности.
    va = (ROOT / "services" / "mini_app_va.py").read_text(encoding="utf-8")
    assert "network_overview(pool, uid, admin=_is_admin(uid))" in va


def test_no_screen_hardcodes_the_admin_menu_advice():
    src = miniapp_source()
    for bad in ("админ-меню «Ключи ИИ»", "не заданы ключи провайдеров ИИ"):
        assert bad not in src, f"экран снова советует владельцу недоступное: {bad}"


@pytest.mark.asyncio
async def test_private_warmup_hint_does_not_recommend_provider_keys_for_any_role(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import ai_providers, chat_warmup, mini_app_api, mini_app_warmup
    from services.mini_app_auth import make_token

    token = "1:synthetic-hint-test"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: token)
    monkeypatch.setattr(mini_app_api, "_is_admin", lambda uid: uid == 124)
    # Account history can include previously successful outcomes; it must not
    # make the current model available or encourage external processing.
    async def session(pool, uid, sid):
        return {"id": sid, "account_ids": [], "messages_sent": 9} if uid in (123, 124) else None
    monkeypatch.setattr(chat_warmup, "get_session", session)
    monkeypatch.setattr(chat_warmup, "diagnose", AsyncMock(return_value={"ready": 0}))
    pool = AsyncMock()
    pool.fetch.return_value = []
    pool.fetchval.return_value = 0
    def no_provider_discovery():
        raise AssertionError("External provider discovery forbidden")
    monkeypatch.setattr(ai_providers, "configured_providers", no_provider_discovery)
    app = web.Application()
    mini_app_warmup.setup_routes(app, pool)
    path = "/api/miniapp/chatwarmup/session/9"
    async with TestClient(TestServer(app)) as client:
        assert (await client.get(path)).status == 401
        for uid in (123, 124):
            auth = {"Authorization": "Bearer " + make_token(uid, token)}
            r = await client.get(path, headers=auth)
            assert r.status == 200
            out = await r.json()
            hint = out["hint"]
            assert hint == chat_warmup.privacy_reason()
            assert "внешним моделям" in hint and "/admin" not in hint and "AI-ключи" not in hint
            assert out["diagnose"]["ready"] == 0
        auth = {"Authorization": "Bearer " + make_token(125, token)}
        assert (await client.get(path, headers=auth)).status == 404
