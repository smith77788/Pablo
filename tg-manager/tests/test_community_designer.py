"""Проектирование сообщества по описанию: ответ модели → проверенная конфигурация.

Модель здесь подменена — проверяется не она, а то, что система делает с её
ответом: чинит ключи, оставляет ровно один общий чат, берёт права и
модерацию из базового шаблона (их модель не задаёт), отвергает пустоту и
ответ не по форме с русской причиной."""
from __future__ import annotations

import asyncio
import json

import pytest

from services import community_designer as cdz
from services import community_templates as ct

_RAW = {
    "title": "Клуб арбитража",
    "group": {"title": "Арбитраж-клуб", "description": "Связки, кейсы, вакансии"},
    "rules": "1. Без спама\n2. Уважение",
    "welcome": "Привет, {name}!",
    "sections": [
        {"key": "Общий чат", "emoji": "💬", "title": "Общий чат", "general": True},
        {"key": "news", "emoji": "📢", "title": "Объявления", "closed": True,
         "posts": [{"key": "hello", "title": "Добро пожаловать", "body": "Здесь — новости клуба."}]},
        {"key": "news", "title": "Связки", "general": True, "rules": "- раз\n- два",
         "listing_kind": "offer", "posts": [{"key": "hello", "body": "Шаблон заявки"}]},
        {"title": ""},
    ],
}


def test_assemble_repairs_keys_and_keeps_one_general_chat():
    cfg = cdz.assemble(_RAW)
    keys = [s["key"] for s in cfg["sections"]]
    assert len(keys) == len(set(keys)) == 3
    assert all(ct._KEY_RE.match(k) for k in keys)
    assert sum(1 for s in cfg["sections"] if s["general"]) == 1
    posts = [p["key"] for s in cfg["sections"] for p in s["posts"]]
    assert len(posts) == len(set(posts)) == 2
    assert cfg["sections"][1]["closed"] is True
    assert cfg["sections"][2]["listing_kind"] == "offer"
    assert cfg["sections"][2]["rules"] == ["раз", "два"]


def test_security_settings_come_from_the_base_template():
    raw = dict(_RAW, permissions={"can_send_messages": False}, moderation={"captcha": False})
    cfg = cdz.assemble(raw)
    base = ct.validate_config(ct.builtin("infragram_society"))
    assert cfg["permissions"] == base["permissions"]
    assert cfg["moderation"] == base["moderation"]


def test_empty_answer_is_refused_in_russian():
    with pytest.raises(ct.ConfigError, match="раздел"):
        cdz.assemble({"sections": []})
    with pytest.raises(ct.ConfigError):
        cdz.assemble("не словарь")


def test_json_is_found_in_a_fenced_block():
    assert cdz._extract_json('Вот:\n```json\n{"a": 1}\n```') == {"a": 1}
    assert cdz._extract_json('текст {"a": 2} хвост') == {"a": 2}
    assert cdz._extract_json("без json") is None


def test_design_uses_gateway_answer_and_fences_owner_text(monkeypatch):
    from services import ai_gateway
    seen = {}

    async def fake_complete(prompt, **kw):
        seen["prompt"] = prompt
        return "```json\n" + json.dumps(_RAW, ensure_ascii=False) + "\n```"

    monkeypatch.setattr(ai_gateway, "complete", fake_complete)
    cfg = asyncio.run(cdz.design(1, "Клуб арбитражников: связки, кейсы, вакансии, без флуда"))
    assert len(cfg["sections"]) == 3
    assert "<<<\nКлуб арбитражников" in seen["prompt"]


def test_design_refuses_short_text_and_silent_model(monkeypatch):
    from services import ai_gateway

    async def silent(prompt, **kw):
        return None

    monkeypatch.setattr(ai_gateway, "complete", silent)
    with pytest.raises(ct.ConfigError, match="подробнее"):
        asyncio.run(cdz.design(1, "клуб"))
    with pytest.raises(ct.ConfigError, match="ИИ не ответил"):
        asyncio.run(cdz.design(1, "Клуб арбитражников: связки, кейсы, вакансии"))
