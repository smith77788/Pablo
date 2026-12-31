"""Статус «своего ИИ» (Ollama/llama.cpp) честно называет причину.

Провайдер ``ollama`` подключался наугад: упавший самохостинг давал владельцу
только «нет связи». Теперь ``ping_providers`` проверяет такой эндпоинт через
``services/ollama_probe`` (обёртка над проверкой из Decepticon, Apache-2.0) и
называет причину по-русски: сервер слушает только 127.0.0.1, модель не
загружена и т.п. Английские подсказки проверки владельцу не показываются.
"""
from __future__ import annotations

import io
import json
import urllib.error

from services import ai_providers, ollama_probe
from third_party.decepticon import ollama_probe as probe


class _Resp:
    def __init__(self, *, status=200, body=b""):
        self.status = status
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _opener_ok(body=b"{}", status=200):
    def _open(request, timeout):
        return _Resp(status=status, body=body)
    return _open


def _opener_raises(exc):
    def _open(request, timeout):
        raise exc
    return _open


# ── проверка доступности (GET /api/tags) ────────────────────────────────────

def test_reachability_empty_base():
    r = probe.reachability("")
    assert not r.ok and r.code == "empty_base"


def test_reachability_rejects_loopback_without_a_call():
    called = []

    def _open(request, timeout):
        called.append(request)
        return _Resp()

    for host in ("http://localhost:11434", "http://127.0.0.1:11434"):
        r = probe.reachability(host, opener=_open)
        assert not r.ok and r.code == "loopback"
    assert called == [], "петлю отсекаем до сетевого вызова"


def test_reachability_connection_refused():
    err = urllib.error.URLError(OSError("Connection refused"))
    r = probe.reachability("http://host.internal:11434", opener=_opener_raises(err))
    assert not r.ok and r.code == "refused"


def test_reachability_ok():
    r = probe.reachability("http://host.internal:11434", opener=_opener_ok())
    assert r.ok and r.code == ""


def test_reachability_auth_rejected():
    err = urllib.error.HTTPError("u", 401, "Unauthorized", {}, io.BytesIO(b""))
    r = probe.reachability("http://host.internal:11434", opener=_opener_raises(err))
    assert not r.ok and r.code == "auth"


# ── проверка модели (POST /api/show) ────────────────────────────────────────

def test_model_not_pulled():
    err = urllib.error.HTTPError("u", 404, "Not Found", {}, io.BytesIO(b""))
    r = probe.tool_capability("http://h:11434", "qwen3", opener=_opener_raises(err))
    assert not r.ok and r.code == "not_pulled"


def test_model_with_tools():
    body = json.dumps({"capabilities": ["completion", "tools"]}).encode()
    r = probe.tool_capability("http://h:11434", "qwen3", opener=_opener_ok(body))
    assert r.ok and r.code == ""


def test_model_without_tools_is_still_ok_for_chat():
    body = json.dumps({"capabilities": ["completion"]}).encode()
    r = probe.tool_capability("http://h:11434", "qwen3", opener=_opener_ok(body))
    assert r.ok and r.code == "no_tools"


def test_model_legacy_no_capabilities_field():
    r = probe.tool_capability("http://h:11434", "qwen3", opener=_opener_ok(b"{}"))
    assert r.ok and r.code == "no_capabilities"


def test_native_base_strips_openai_v1_suffix():
    assert probe._native_api_base("http://h:11434/v1") == "http://h:11434"
    assert probe._native_api_base("http://h:11434/") == "http://h:11434"


# ── русские причины, без утечки английского ─────────────────────────────────

def test_reasons_are_russian_and_present():
    assert ollama_probe.reason_ru("") == ""
    assert ollama_probe.reason_ru("no_tools") == ""  # успех: для чата годится
    for code in ("refused", "loopback", "dns", "timeout", "not_pulled", "auth"):
        ru = ollama_probe.reason_ru(code)
        assert ru, code
        assert "Cannot reach" not in ru and "connection refused" not in ru


def test_unknown_code_is_not_lost():
    assert "странное" in ollama_probe.reason_ru("странное")


# ── обёртка check_self_hosted ───────────────────────────────────────────────

async def test_check_maps_unreachable_to_russian(monkeypatch):
    monkeypatch.setattr(probe, "reachability",
                        lambda *a, **k: probe.ProbeResult(False, "refused", "english hint"))
    ok, reason = await ollama_probe.check_self_hosted("http://h:11434/v1", "qwen3")
    assert ok is False
    assert "127.0.0.1" in reason and "Cannot" not in reason


async def test_check_ok_when_reachable_and_model_present(monkeypatch):
    monkeypatch.setattr(probe, "reachability", lambda *a, **k: probe.ProbeResult(True))
    monkeypatch.setattr(probe, "tool_capability",
                        lambda *a, **k: probe.ProbeResult(True, "no_tools", "no tools"))
    ok, reason = await ollama_probe.check_self_hosted("http://h:11434/v1", "qwen3")
    assert ok is True and reason == ""


async def test_check_model_not_pulled(monkeypatch):
    monkeypatch.setattr(probe, "reachability", lambda *a, **k: probe.ProbeResult(True))
    monkeypatch.setattr(probe, "tool_capability",
                        lambda *a, **k: probe.ProbeResult(False, "not_pulled", "pull it"))
    ok, reason = await ollama_probe.check_self_hosted("http://h:11434/v1", "qwen3")
    assert ok is False and "загруж" in reason


async def test_real_key_is_sent_but_placeholder_is_not(monkeypatch):
    seen = {}

    def _reach(base, *, timeout=2.0, opener=None, auth_token=None):
        seen["auth"] = auth_token
        return probe.ProbeResult(True)

    monkeypatch.setattr(probe, "reachability", _reach)
    await ollama_probe.check_self_hosted("http://h:11434/v1", "", api_key="ollama")
    assert seen["auth"] is None, "плейсхолдер 'ollama' как Bearer не шлём"
    await ollama_probe.check_self_hosted("http://h:11434/v1", "", api_key="sk-real")
    assert seen["auth"] == "sk-real"


# ── подключение к ping_providers ────────────────────────────────────────────

async def test_ping_providers_uses_the_probe_for_ollama(monkeypatch):
    prov = ai_providers.AiProvider("ollama", "ollama", "http://h:11434/v1", ["qwen3"])
    monkeypatch.setattr(ai_providers, "configured_providers", lambda: [prov])

    async def _no_refresh(*a, **k):
        return []
    monkeypatch.setattr(ai_providers, "refresh_openrouter_models", _no_refresh)
    from services import ai_claude
    monkeypatch.setattr(ai_claude, "enabled", lambda: False)

    async def _fake_check(base_url, model="", **k):
        assert model == "qwen3"
        return False, "сервер модели не принимает соединение"
    monkeypatch.setattr(ollama_probe, "check_self_hosted", _fake_check)

    results = await ai_providers.ping_providers()
    assert [r["name"] for r in results] == ["ollama"]
    assert results[0]["ok"] is False
    assert results[0]["reason"] == "сервер модели не принимает соединение"
