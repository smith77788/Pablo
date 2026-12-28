"""Регресс-тесты Claude-пути (services/ai_claude) и предпочтения его в
общей точке генерации services/spintax_ai.complete.

SDK не вызывается по сети — anthropic.AsyncAnthropic подменяется фейком, который
фиксирует параметры запроса и возвращает готовое сообщение.
"""

import anthropic
import pytest

import services.ai_claude as ai_claude


# ── Фейковый anthropic-клиент ────────────────────────────────────────────────
class _Block:
    def __init__(self, type_, text=""):
        self.type = type_
        self.text = text


class _Msg:
    def __init__(self, content):
        self.content = content


class _Stream:
    def __init__(self, msg):
        self._msg = msg

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get_final_message(self):
        return self._msg


class _Messages:
    def __init__(self, sink):
        self._sink = sink

    def stream(self, **kwargs):
        self._sink["stream_kwargs"] = kwargs
        # thinking-блок (пустой текст) + два текстовых — проверяем склейку/фильтр
        msg = _Msg([_Block("thinking", ""), _Block("text", "Привет"), _Block("text", " мир")])
        return _Stream(msg)


def _fake_client_factory(sink):
    class _Client:
        def __init__(self, **kwargs):
            sink["init_kwargs"] = kwargs
            self.messages = _Messages(sink)

    return _Client


# ── enabled() ────────────────────────────────────────────────────────────────
def test_enabled_reflects_key(monkeypatch):
    monkeypatch.setattr(ai_claude, "_key", lambda name: "" )
    assert ai_claude.enabled() is False
    monkeypatch.setattr(ai_claude, "_key", lambda name: "sk-ant-xxx")
    assert ai_claude.enabled() is True


# ── _extract_text пропускает не-text блоки ───────────────────────────────────
def test_extract_text_skips_thinking():
    msg = _Msg([_Block("thinking", "секрет"), _Block("text", "A"), _Block("text", "B")])
    assert ai_claude._extract_text(msg) == "AB"
    assert ai_claude._extract_text(_Msg([])) == ""


# ── complete() шлёт ровно спецификацию и склеивает текст ─────────────────────
async def test_complete_sends_exact_spec(monkeypatch):
    sink = {}
    monkeypatch.setattr(ai_claude, "_key", lambda name: "sk-ant-test")
    monkeypatch.setattr(ai_claude, "MODEL", "claude-opus-4-8")
    monkeypatch.setattr(ai_claude, "EFFORT", "xhigh")
    monkeypatch.setattr(anthropic, "AsyncAnthropic", _fake_client_factory(sink))

    text = await ai_claude.complete("СИСТЕМА", "ЮЗЕР")

    assert text == "Привет мир"  # thinking-блок пропущен, текст склеен
    kw = sink["stream_kwargs"]
    assert kw["model"] == "claude-opus-4-8"
    assert kw["max_tokens"] == 8000
    assert kw["thinking"] == {"type": "adaptive"}
    assert kw["output_config"] == {"effort": "xhigh"}
    assert kw["system"] == "СИСТЕМА"
    assert kw["messages"] == [{"role": "user", "content": "ЮЗЕР"}]
    assert sink["init_kwargs"]["api_key"] == "sk-ant-test"


async def test_complete_raises_without_key(monkeypatch):
    monkeypatch.setattr(ai_claude, "_key", lambda name: "")
    with pytest.raises(RuntimeError):
        await ai_claude.complete("s", "u")


def test_max_tokens_env_override(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_MAX_TOKENS", "32000")
    assert ai_claude._max_tokens() == 32000
    monkeypatch.setenv("ANTHROPIC_MAX_TOKENS", "не-число")
    assert ai_claude._max_tokens() == 8000  # битое значение → дефолт


def test_the_default_model_is_the_cheap_one(monkeypatch):
    """23.12.2026 счёт Anthropic опустел: всё шло через самую дорогую модель с
    рассуждениями effort=high и потолком 64000. Владелец 27.12: кредитов
    должно хватать на всё — по умолчанию дешёвая модель и умеренный effort."""
    import importlib
    for name in ("ANTHROPIC_MODEL", "ANTHROPIC_CHAT_MODEL", "ANTHROPIC_EFFORT",
                 "ANTHROPIC_MAX_TOKENS"):
        monkeypatch.delenv(name, raising=False)
    mod = importlib.reload(ai_claude)
    try:
        assert "haiku" in mod.MODEL and "haiku" in mod.CHAT_MODEL
        assert mod.EFFORT == "medium" and mod.CHAT_EFFORT == "low"
        assert mod._max_tokens() == 8000
    finally:
        importlib.reload(ai_claude)


# ── spintax_ai: сперва бесплатные модели, Claude — в запас ──────────────────
async def test_spintax_prefers_free_models(monkeypatch):
    """27.12.2026 владелец: «Я же говорил использовать бесплатные модели».
    Раньше Claude шёл первым и опустошил счёт."""
    import services.spintax_ai as spin

    async def fake_claude(system, user):
        raise AssertionError("бесплатная модель ответила — Claude не нужен")

    async def free(system, user, providers):
        return "БЕСПЛАТНО"

    monkeypatch.setattr(ai_claude, "enabled", lambda: True)
    monkeypatch.setattr(ai_claude, "complete", fake_claude)
    monkeypatch.setattr(spin, "configured_providers", lambda: ["groq"])
    monkeypatch.setattr(spin, "_free_complete", free)
    assert await spin.complete("s", "u") == "БЕСПЛАТНО"


async def test_spintax_falls_back_to_claude_only_when_allowed(monkeypatch):
    import services.spintax_ai as spin
    from services.spintax_service import SpintaxServiceError

    strict_attempts = []
    claude_calls = []

    async def fake_claude(system, user):
        claude_calls.append((system, user))
        return "ОТ CLAUDE"

    async def free_fails(system, user, providers, *, strict_free=False):
        strict_attempts.append(strict_free)
        raise SpintaxServiceError("бесплатные молчат")

    async def none(*a, **k):
        return None
    monkeypatch.setattr(spin.llm_gate, "blocked_until", none)
    monkeypatch.setattr(spin.llm_gate, "note_ok", none)
    monkeypatch.setattr(ai_claude, "enabled", lambda: True)
    monkeypatch.setattr(ai_claude, "complete", fake_claude)
    monkeypatch.setattr(spin, "configured_providers", lambda: ["groq"])
    monkeypatch.setattr(spin, "_free_complete", free_fails)
    assert await spin.complete("s", "u") == "ОТ CLAUDE"
    assert strict_attempts == [False]
    assert claude_calls == [("s", "u")]
    # Автоматика (посты вирт. администратора, комментарии) в Claude не ходит.
    with pytest.raises(SpintaxServiceError, match="бесплатные молчат"):
        await spin.complete("s", "u", paid_fallback=False)
    assert strict_attempts == [False, True]
    assert claude_calls == [("s", "u")]


async def test_spintax_failover_when_claude_empty(monkeypatch):
    import services.spintax_ai as spin
    from services.spintax_service import SpintaxServiceError

    async def empty_claude(system, user):
        return "   "  # пусто → failover

    async def none(*a, **k):
        return None
    monkeypatch.setattr(spin.llm_gate, "blocked_until", none)
    monkeypatch.setattr(spin.llm_gate, "note_call", none)
    monkeypatch.setattr(ai_claude, "enabled", lambda: True)
    monkeypatch.setattr(ai_claude, "complete", empty_claude)
    monkeypatch.setattr(spin, "configured_providers", lambda: [])  # нет openai-провайдеров

    with pytest.raises(SpintaxServiceError):
        await spin.complete("s", "u")


def test_automatic_writers_never_pay():
    import inspect

    from services import ai_comment_engine, channel_admin
    assert "paid_fallback=False" in inspect.getsource(channel_admin._default_complete)
    assert "paid_fallback=False" in inspect.getsource(ai_comment_engine.generate_comment)


async def test_spintax_no_ai_configured(monkeypatch):
    import services.spintax_ai as spin
    from services.spintax_service import SpintaxServiceError

    monkeypatch.setattr(ai_claude, "enabled", lambda: False)
    monkeypatch.setattr(spin, "configured_providers", lambda: [])

    with pytest.raises(SpintaxServiceError, match="ANTHROPIC_API_KEY"):
        await spin.complete("s", "u")


# ── Подключение без API-ключа: auth_token и ambient ──────────────────────────
def _key_map(mapping):
    """Фейк _key по словарю имя→значение (остальное — пусто)."""
    return lambda name: mapping.get(name, "")


async def test_client_uses_api_key(monkeypatch):
    sink = {}
    monkeypatch.setattr(ai_claude, "_key", _key_map({"ANTHROPIC_API_KEY": "sk-ant-K"}))
    monkeypatch.setattr(anthropic, "AsyncAnthropic", _fake_client_factory(sink))
    ai_claude._make_client(30.0)
    assert sink["init_kwargs"] == {"api_key": "sk-ant-K", "timeout": 30.0}


async def test_client_uses_auth_token_without_api_key(monkeypatch):
    sink = {}
    monkeypatch.setattr(ai_claude, "_key", _key_map({"ANTHROPIC_AUTH_TOKEN": "oat-TОКЕН"}))
    monkeypatch.setattr(anthropic, "AsyncAnthropic", _fake_client_factory(sink))
    ai_claude._make_client(30.0)
    assert sink["init_kwargs"] == {"auth_token": "oat-TОКЕН", "timeout": 30.0}
    assert "api_key" not in sink["init_kwargs"]


async def test_client_keyless_ambient(monkeypatch):
    sink = {}
    monkeypatch.setattr(ai_claude, "_key", _key_map({}))  # ни ключа, ни токена
    monkeypatch.setenv("ANTHROPIC_USE_AMBIENT", "1")
    monkeypatch.setattr(anthropic, "AsyncAnthropic", _fake_client_factory(sink))
    assert ai_claude.enabled() is True
    ai_claude._make_client(30.0)
    # keyless: SDK сам резолвит креды — ни api_key, ни auth_token не передаём
    assert sink["init_kwargs"] == {"timeout": 30.0}


def test_enabled_ambient_flag(monkeypatch):
    monkeypatch.setattr(ai_claude, "_key", _key_map({}))
    monkeypatch.delenv("ANTHROPIC_USE_AMBIENT", raising=False)
    assert ai_claude.enabled() is False       # ничего не настроено
    monkeypatch.setenv("ANTHROPIC_USE_AMBIENT", "yes")
    assert ai_claude.enabled() is True        # ambient-режим включён
