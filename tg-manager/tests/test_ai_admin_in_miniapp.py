"""ИИ платформы управляется из мини-аппа, а паузы шлюза снимаются вручную.

Жалоба владельца 21.12.2026: «ИИ в Infragram не работает», «всё должно быть
доступно в первую очередь из мини апп». Ключи провайдеров меняли только в
боте, а пауза по лимиту («на счёте нет средств» — шесть часов) не снималась
никак: пополнил счёт или сменил ключ — ИИ всё равно молчит. Здесь проверено:

  • паузы снимаются все или одного провайдера, отметки о снятых моделях целы;
  • снятую в БД паузу процесс не держит у себя из старого кэша;
  • новый ключ шифруется, сразу подхватывается и снимает паузы провайдера;
  • мусор вместо ключа не записывается, значение ключа наружу не уходит;
  • ручки только для администратора, экран живёт в «Настройках».

Все ключи — синтетические.
"""
from __future__ import annotations

import asyncio
import os
import re
from datetime import datetime, timedelta, timezone

import pytest

from services import ai_keys, ai_providers, llm_gate

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAKE_KEY = "gsk_synthetic_test_key_0123456789"


class FakePool:
    def __init__(self):
        self.settings: dict[str, str] = {}
        self.cool: dict[str, tuple[datetime, str]] = {}
        self.sql: list[tuple] = []

    async def fetchrow(self, sql, *args):
        if "platform_settings" in sql:
            v = self.settings.get(args[0])
            return {"value": v} if v is not None else None
        return None

    async def fetch(self, sql, *args):
        if "llm_cooldowns" in sql:
            now = datetime.now(timezone.utc)
            return [{"key": k, "until": u, "reason": r}
                    for k, (u, r) in self.cool.items() if u > now]
        return []

    async def execute(self, sql, *args):
        self.sql.append((sql, args))
        if "platform_settings" in sql:
            self.settings[args[0]] = args[1]
            return "INSERT 0 1"
        if sql.startswith("DELETE FROM llm_cooldowns"):
            gone = [k for k in self.cool if not k.startswith("retired:") and (
                not args or k == args[0] or k.startswith(args[0] + "/")
                or k.startswith(args[0] + ":"))]
            for k in gone:
                self.cool.pop(k)
            return f"DELETE {len(gone)}"
        return "OK"


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


@pytest.fixture()
def pool(monkeypatch):
    p = FakePool()
    later = datetime.now(timezone.utc) + timedelta(hours=5)
    for key, reason in (("anthropic", "на счёте нет средств"),
                        ("groq", "исчерпан суточный лимит"),
                        ("groq/openai/gpt-oss-20b", "лимит в минуту #2"),
                        ("openrouter:free", "исчерпан суточный лимит"),
                        ("retired:abc:gemini/gemini-x", "модель недоступна у провайдера")):
        p.cool[key] = (later, reason)
    monkeypatch.setitem(llm_gate._STATE, "pool", p)
    monkeypatch.setitem(llm_gate._STATE, "cool", dict(p.cool))
    monkeypatch.setitem(llm_gate._STATE, "set_at", {})
    monkeypatch.setitem(llm_gate._STATE, "loaded_at", 0.0)
    monkeypatch.setattr(ai_providers, "_KEY_OVERRIDES", {})
    return p


def test_pause_provider_reads_every_key_shape():
    assert llm_gate.pause_provider("groq") == "groq"
    assert llm_gate.pause_provider("groq/openai/gpt-oss-20b") == "groq"
    assert llm_gate.pause_provider("openrouter:free") == "openrouter"


def test_clearing_one_provider_leaves_the_others(pool):
    n = _run(llm_gate.clear_pauses("groq", pool=pool))
    assert n == 2
    assert set(pool.cool) == {"anthropic", "openrouter:free", "retired:abc:gemini/gemini-x"}
    assert "groq" not in llm_gate._cool() and "anthropic" in llm_gate._cool()


def test_clearing_all_keeps_retired_models(pool):
    _run(llm_gate.clear_pauses(pool=pool))
    assert set(pool.cool) == {"retired:abc:gemini/gemini-x"}
    pauses = _run(llm_gate.active_pauses())
    assert pauses == []


def test_a_pause_deleted_in_the_db_is_not_kept_from_a_stale_cache(pool):
    # Пауза пришла в кэш из БД (не своя свежая) и потом снята в БД другим путём.
    pool.cool.pop("anthropic")
    _run(llm_gate._refresh(force=True))
    assert "anthropic" not in llm_gate._cool()


def test_a_fresh_local_pause_survives_until_it_reaches_the_db(pool):
    until = datetime.now(timezone.utc) + timedelta(minutes=5)
    llm_gate._cool()["gemini/gemini-2.0-flash"] = (until, "лимит в минуту #1")
    llm_gate._STATE["set_at"]["gemini/gemini-2.0-flash"] = __import__("time").monotonic()
    _run(llm_gate._refresh(force=True))
    assert "gemini/gemini-2.0-flash" in llm_gate._cool()


def test_a_new_key_is_encrypted_applied_and_lifts_its_pauses(pool):
    cleared = _run(ai_keys.save_key(pool, "groq", "  " + FAKE_KEY + "\n"))
    stored = pool.settings["ai_groq_key"]
    assert stored and FAKE_KEY not in stored, "ключ записан открытым текстом"
    assert ai_providers._KEY_OVERRIDES["GROQ_API_KEY"] == FAKE_KEY
    assert cleared == 2 and "groq" not in pool.cool and "anthropic" in pool.cool


@pytest.mark.parametrize("bad", ["", "   ", "short", "две части ключа", "gsk_abc\ndef0123456"])
def test_rubbish_is_not_saved_as_a_key(pool, bad):
    with pytest.raises(ai_keys.AiKeyRefused):
        _run(ai_keys.save_key(pool, "groq", bad))
    assert "ai_groq_key" not in pool.settings


def test_an_unknown_provider_is_refused(pool):
    with pytest.raises(ai_keys.AiKeyRefused):
        _run(ai_keys.save_key(pool, "nope", FAKE_KEY))


def test_delete_drops_the_stored_key_and_the_override(pool):
    _run(ai_keys.save_key(pool, "groq", FAKE_KEY))
    _run(ai_keys.delete_key(pool, "groq"))
    assert pool.settings["ai_groq_key"] == ""
    assert "GROQ_API_KEY" not in ai_providers._KEY_OVERRIDES


def test_state_shows_pauses_and_never_the_key(pool, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    _run(ai_keys.save_key(pool, "openrouter", FAKE_KEY))
    st = _run(ai_keys.state(pool))
    assert FAKE_KEY not in repr(st)
    rows = {r["id"]: r for r in st["providers"]}
    assert set(rows) == {"openai", "anthropic", "openrouter", "groq", "gemini",
                         "sambanova", "cloudflare"}
    assert rows["openrouter"]["stored"] is True
    assert [p["key"] for p in rows["anthropic"]["paused"]] == ["anthropic"]
    assert {p["provider"] for p in st["pauses"]} == {"anthropic", "groq"}


def test_the_bot_and_the_miniapp_share_one_provider_table():
    src = open(os.path.join(ROOT, "bot", "handlers", "admin.py"), encoding="utf-8").read()
    assert "from services.ai_keys import PROVIDERS as _AI_PROVIDERS" in src
    assert "ai_keys.save_key(pool, pid, key)" in src


def test_routes_are_admin_only_and_registered():
    src = open(os.path.join(ROOT, "services", "mini_app_ai_admin.py"), encoding="utf-8").read()
    handlers = re.findall(r"async def (ai_admin_\w+)\(request\):\n(.*?)(?=\n    async def |\n    app\.router)",
                          src, re.S)
    assert len(handlers) == 5
    for name, body in handlers:
        assert "await _admin(request)" in body.split("\n")[0], name
    assert "deny_admin(pool, request, uid, \"ai_admin\")" in src
    for path in re.findall(r'add_(?:get|post)\("([^"]+)"', src):
        assert path.startswith("/api/miniapp/admin/"), "ручка вне журнала админ-действий"
    from tests.miniapp_source import api_source
    assert "mini_app_ai_admin.setup_routes(app, pool)" in api_source()


def test_the_settings_screen_calls_every_route_and_hides_the_key():
    js = open(os.path.join(ROOT, "mini_app", "screens", "app_settings.js"), encoding="utf-8").read()
    for path in ("/api/miniapp/admin/ai'", "/api/miniapp/admin/ai/key'",
                 "/api/miniapp/admin/ai/key/delete'", "/api/miniapp/admin/ai/pauses/clear'",
                 "/api/miniapp/admin/ai/ambient'", "/api/miniapp/ai/test'"):
        assert path in js, path
    assert "loadAiAdmin()" in js.split("async function openSettings")[1].split("\n}\n")[0]
    assert 'type="password"' in js and "window._AUTH_IS_ADMIN !== true" in js
