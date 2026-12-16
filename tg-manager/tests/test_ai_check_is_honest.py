"""Проверка ИИ говорит правду: ключ Claude проверяется живым запросом, а
отвергнутый ключ не выглядит как «работает».

Было:
- «Проверить» на экране «Статус ИИ» и «Статус AI» в админке пинговали только
  OpenAI-совместимых провайдеров. Claude — основной путь ai_gateway — не
  проверялся ВООБЩЕ: владелец с одним ключом Claude получал «ИИ не настроен».
- Годным считался любой ответ ниже 500, то есть 401 (ключ не принят) и 429
  (исчерпан баланс) показывались как «работает».
- Быстрый статус не показывал строку Claude: при одном ключе Claude блок был
  пустым.
- Длинные тексты по умолчанию шли через модель прошлого поколения, отдельную
  от модели разговора.
"""
from __future__ import annotations

import os
import re

import anthropic

import services.ai_claude as ai_claude
import services.ai_providers as ai_providers
from tests.miniapp_source import miniapp_source

_HTML = os.path.join(os.path.dirname(__file__), "..", "mini_app", "index.html")


class _HttpError(Exception):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.status_code = status


def _client_factory(sink, fail_status=None):
    class _Messages:
        async def create(self, **kw):
            sink.setdefault("models", []).append(kw["model"])
            sink["kw"] = kw
            if fail_status is not None:
                raise _HttpError(fail_status)
            return object()

    class _Client:
        def __init__(self, **kw):
            sink["init"] = kw
            self.messages = _Messages()

    return _Client


async def test_claude_ping_passes_with_a_working_key(monkeypatch):
    sink = {}
    monkeypatch.setattr(ai_claude, "_key", lambda name: "sk-ant-test")
    monkeypatch.setattr(anthropic, "AsyncAnthropic", _client_factory(sink))
    r = await ai_claude.ping()
    assert r["ok"] is True and r["reason"] == ""
    assert r["name"] == "Claude"
    # Проверяется каждая модель в работе, и без повторов SDK: проверка
    # должна отвечать за секунды, а не ждать три таймаута.
    assert set(sink["models"]) == set(r["models"])
    assert sink["init"]["max_retries"] == 0


async def test_rejected_key_is_named_in_russian(monkeypatch):
    sink = {}
    monkeypatch.setattr(ai_claude, "_key", lambda name: "sk-ant-wrong")
    monkeypatch.setattr(anthropic, "AsyncAnthropic", _client_factory(sink, 401))
    r = await ai_claude.ping()
    assert r["ok"] is False
    assert r["reason"] == "ключ не принят"


async def test_ping_without_a_key_does_not_call_the_service(monkeypatch):
    sink = {}
    monkeypatch.setattr(ai_claude, "_key", lambda name: "")
    monkeypatch.setattr(anthropic, "AsyncAnthropic", _client_factory(sink))
    r = await ai_claude.ping()
    assert r["ok"] is False and r["reason"] == "ключ не задан"
    assert "models" not in sink


def test_reasons_for_each_refusal():
    assert ai_claude.status_reason(401) == "ключ не принят"
    assert ai_claude.status_reason(404) == "модель не найдена"
    assert "баланс" in ai_claude.status_reason(429)
    assert ai_claude.status_reason(None) == "нет связи с сервисом"
    assert ai_claude.ping_reason(RuntimeError("сеть")) == "нет связи с сервисом"


async def test_claude_is_checked_even_when_it_is_the_only_provider(monkeypatch):
    monkeypatch.setattr(ai_providers, "configured_providers", lambda: [])
    monkeypatch.setattr(ai_claude, "enabled", lambda: True)

    async def _fake_ping(timeout=15.0):
        return {"name": "Claude", "ok": True, "ms": 5, "models": ["m"], "reason": ""}

    monkeypatch.setattr(ai_claude, "ping", _fake_ping)
    res = await ai_providers.ping_providers()
    assert [r["name"] for r in res] == ["Claude"]


def test_a_refused_answer_is_not_counted_as_working():
    import inspect
    src = inspect.getsource(ai_providers.ping_providers)
    assert "resp.status < 500" not in src, (
        "401/429 считались «работает»: годен только успешный ответ (2xx)")
    assert "200 <= resp.status < 300" in src


def test_admin_screen_uses_the_shared_check():
    src = open(os.path.join(os.path.dirname(__file__), "..", "bot", "handlers",
                            "admin.py"), encoding="utf-8").read()
    m = re.search(r"async def _adm_ai_status\(.*?\n(.*?)\nasync def ", src, re.DOTALL)
    assert m
    body = m.group(1)
    assert "ping_providers()" in body, "вторая копия пинга в админке"
    assert "resp.status" not in body


def test_status_box_shows_claude_row():
    html = miniapp_source()
    m = re.search(r"async function loadAiStatus\(\)\s*\{(.*?)\n\}", html, re.DOTALL)
    assert m and "d.claude" in m.group(1), (
        "при одном ключе Claude блок статуса пустой — нужна строка Claude")
    m = re.search(r"async function testAi\(btn\)\s*\{(.*?)\n\}", html, re.DOTALL)
    assert m and "p.reason" in m.group(1), "причина сбоя не показана владельцу"


def test_long_texts_use_the_same_default_model_as_chat():
    src = open(ai_claude.__file__, encoding="utf-8").read()
    defaults = re.findall(r'os\.getenv\("ANTHROPIC_(?:CHAT_)?MODEL",\s*([^)]+)\)', src)
    assert len(defaults) == 2
    assert defaults[0].strip() == defaults[1].strip(), (
        "модели по умолчанию для текстов и разговора разошлись")
