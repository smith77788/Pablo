"""Разогрев чата флотом с осмысленным диалогом — ЧИСТОЕ ядро.

Проверяем логику «кто говорит и на что отвечает» (plan_turn), сборку промпта с
анти-бот правилами (build_dialogue_prompt) и очистку ответа LLM (sanitize_reply).
Сеть/LLM/БД здесь не участвуют.
"""
from __future__ import annotations

import os

from services import chat_warmup as cw
from tests.miniapp_source import api_function, api_source
from tests.miniapp_source import miniapp_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _msg(i, text, fleet=False, name="Гость"):
    return {"id": i, "sender_id": 100 + i, "sender_name": name,
            "text": text, "is_fleet": fleet}


def test_modes_and_intensity():
    assert cw.valid_mode("engage") == "engage"
    assert cw.valid_mode("bogus") == "mixed"
    assert cw.valid_mode(None) == "mixed"
    lo, hi = cw.intensity_delay("active")
    assert 0 < lo < hi
    assert cw.intensity_delay("xxx") == cw.INTENSITY["normal"]


def test_engage_needs_external_message():
    recent = [_msg(1, "привет всем", fleet=True)]   # только флот
    assert cw.plan_turn(recent, [1, 2], "engage") is None   # некому отвечать → пропуск


def test_engage_replies_to_newest_external():
    recent = [_msg(1, "флот", fleet=True), _msg(2, "а кто пойдёт в кино?", name="Аня")]
    p = cw.plan_turn(recent, [10, 11], "engage", last_speaker=None)
    assert p and p["kind"] == "reply"
    assert p["reply_to_id"] == 2 and "кино" in p["reply_to_text"]
    assert p["reply_to_sender"] == "Аня"
    assert p["speaker"] in (10, 11)


def test_seed_ignores_external_and_talks():
    recent = [_msg(2, "внешнее сообщение", name="Гость")]
    p = cw.plan_turn(recent, [10, 11], "seed")
    assert p and p["kind"] == "seed" and p["reply_to_id"] is None


def test_mixed_prefers_external_else_seed():
    with_ext = cw.plan_turn([_msg(3, "вопрос", name="Гость")], [10], "mixed")
    assert with_ext["kind"] == "reply"
    only_fleet = cw.plan_turn([_msg(3, "флот болтает", fleet=True)], [10], "mixed")
    assert only_fleet["kind"] == "seed"


def test_last_seen_filters_processed_external():
    recent = [_msg(5, "старое, уже ответили", name="Гость")]
    # last_seen_msg=5 → сообщение 5 уже обработано → в engage отвечать не на что
    assert cw.plan_turn(recent, [10], "engage", last_seen_msg=5) is None


def test_speaker_avoids_repeat_and_empty_fleet():
    p = cw.plan_turn([_msg(1, "x", fleet=True)], [10, 11], "seed", last_speaker=10)
    assert p["speaker"] == 11               # не повторяем последнего говорящего
    assert cw.plan_turn([], [], "seed") is None   # пустой флот → нет хода


def test_prompt_has_antibot_rules_and_context():
    recent = [_msg(1, "как дела", name="Макс")]
    system, user = cw.build_dialogue_prompt("Весёлый геймер", recent,
                                            {"text": "как дела", "sender_name": "Макс"},
                                            "игры, кино", "engage")
    assert "Весёлый геймер" in system
    assert "не раскрывай" in system.lower() and "русск" in system.lower()
    assert "Макс" in user and "как дела" in user      # контекст + цель ответа
    assert user.strip()


def test_prompt_seed_uses_topics():
    system, user = cw.build_dialogue_prompt("", [], None, "путешествия", "seed")
    assert "путешествия" in user
    assert system.strip()   # дефолтная персона подставлена


def test_sanitize_strips_wrappers_and_ai_disclosure():
    assert cw.sanitize_reply('"привет!"') == "привет!"
    assert cw.sanitize_reply("Макс: и правда круто") == "и правда круто"
    assert cw.sanitize_reply("строка1\nстрока2") == "строка1 строка2"
    assert cw.sanitize_reply("Как ИИ, я не могу иметь мнение") == ""   # само-раскрытие → пусто
    assert cw.sanitize_reply("") == ""


def test_sanitize_truncates_long():
    long = "предложение. " * 60
    out = cw.sanitize_reply(long)
    assert 0 < len(out) <= cw.MAX_REPLY_LEN


def test_loop_and_executor_wired():
    src = open(os.path.join(ROOT, "services", "chat_warmup.py"), encoding="utf-8").read()
    # ход диалога безопасен для сессий и осмыслен
    assert "try_claim_account" in src and "release_accounts" in src
    assert "content_safety" in src
    # Приватная генерация закрыта до безопасного локального пути.
    assert "private_generation_block_reason()" in src and "внешняя передача запрещена" in src
    assert "async def run(" in src


def test_generate_reply_none_without_any_ai(monkeypatch):
    """Без Claude и без провайдеров — ход пропускается (None), мусор не шлём."""
    import asyncio
    from services import ai_claude, ai_providers, chat_warmup as cwm
    monkeypatch.setattr(ai_claude, "enabled", lambda: False)
    monkeypatch.setattr(ai_providers, "configured_providers", lambda: [])
    recent = [{"id": 1, "text": "привет", "is_fleet": False, "sender_name": "Аня"}]
    out = asyncio.run(cwm.generate_reply("персона", recent, None, "", "seed"))
    assert out is None


def test_generate_reply_never_uses_external_fallback(monkeypatch):
    """Configured external provider does not authorize processing a mixed prompt."""
    import asyncio
    from services import ai_claude, ai_providers, spintax_ai, chat_warmup as cwm
    monkeypatch.setattr(ai_claude, "enabled", lambda: False)
    monkeypatch.setattr(ai_providers, "configured_providers",
                        lambda: [object()])   # непустой, но не «groq» → идём в spintax
    calls = []
    async def _fake_complete(system, user):
        calls.append((system, user))
        return "  ага, звучит норм  "
    monkeypatch.setattr(spintax_ai, "complete", _fake_complete)
    out = asyncio.run(cwm.generate_reply("персона", [], None, "болтовня", "seed"))
    assert out is None and calls == []


def test_groq_model_uses_current_production_default():
    from services import chat_warmup as cwm
    assert cwm.GROQ_WARMUP_MODEL == "openai/gpt-oss-120b"
    src = open(os.path.join(ROOT, "services", "chat_warmup.py"), encoding="utf-8").read()
    # фиксированная модель передаётся в запрос Groq
    assert 'normalize_models("groq", [GROQ_WARMUP_MODEL]' in src and "async def _groq_complete" in src


def test_mixed_path_blocks_groq_and_spintax_but_direct_helper_contract_unchanged(monkeypatch):
    """No configured remote model is a verified local generator."""
    import asyncio
    from services import ai_claude, spintax_ai, chat_warmup as cwm
    monkeypatch.setattr(ai_claude, "enabled", lambda: True)   # Claude «включён»…
    calls = []
    async def _claude_fail(system, user, timeout=60.0):
        calls.append("claude")
        raise RuntimeError("claude down")
    monkeypatch.setattr(ai_claude, "complete", _claude_fail)  # …но падает
    async def _groq_ok(system, user, timeout=45.0):
        calls.append("groq")
        return "  норм тема, го  ", ""
    # Шов переехал на _groq_complete_detailed: каскаду теперь нужен не только
    # текст, но и ТЕКСТ ОШИБКИ провайдера — иначе «ключ неверный», «квота
    # кончилась» и «модель перегружена» выглядят для владельца одинаково
    # («реплики нет»), и разогрев молчит без объяснений. Поведение под
    # проверкой то же; ниже дополнительно закреплено, что старое имя осталось
    # рабочей обёрткой и с пути не исчезло.
    monkeypatch.setattr(cwm, "_groq_complete_detailed", _groq_ok)
    async def _spintax_boom(system, user):
        raise AssertionError("spintax не должен вызываться, когда ответил Groq")
    monkeypatch.setattr(spintax_ai, "complete", _spintax_boom)
    out = asyncio.run(cwm.generate_reply("персона", [], None, "темы", "seed"))
    assert out is None and calls == []
    # Старое имя — по-прежнему рабочая обёртка с прежним контрактом (str|None).
    assert asyncio.run(cwm._groq_complete("s", "u")).strip() == "норм тема, го"
    assert calls == ["groq"]  # isolated helper only; unreachable from generate_reply
    # И подробная версия отдаёт причину, когда текста нет.
    assert isinstance(
        asyncio.run(cwm.generate_reply_detailed("персона", [], None, "темы", "seed")),
        tuple)
    main = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
    assert "chat_warmup.run" in main   # цикл зарегистрирован


def test_schema_defines_table():
    sql = open(os.path.join(ROOT, "schema_v179.sql"), encoding="utf-8").read()
    assert "CREATE TABLE IF NOT EXISTS chat_warmup_sessions" in sql
    assert "mode" in sql and "last_seen_msg" in sql


def test_api_endpoints_and_routes():
    api = api_source()
    for fn in ("chatwarmup_sessions", "chatwarmup_create", "chatwarmup_status"):
        assert f"async def {fn}" in api
    for r in ('"/api/miniapp/chatwarmup/sessions"', '"/api/miniapp/chatwarmup/session"',
              '"/api/miniapp/chatwarmup/session/{sid}/status"'):
        assert r in api


def test_frontend_screen_and_functions():
    html = miniapp_source()
    assert 'id="s-chatwarmup"' in html
    assert "function openChatWarmup" in html and "async function cwStart" in html
    assert 'onclick="openChatWarmup()"' in html
    # выбор режима работы модуля присутствует в UI
    for m in ("mixed", "engage", "seed"):
        assert f"cwPickMode('{m}')" in html


# ── Улучшения: реакции, выбор аккаунтов, подсказка Пульса, путь ключа ─────────

def test_reactions_pure_logic():
    assert cw.pick_reaction() in cw.REACTIONS
    # реакция только когда отвечаем реальному участнику
    assert cw.should_react("seed", True, roll=0.0) is False
    assert cw.should_react("reply", False, roll=0.0) is False
    assert cw.should_react("reply", True, roll=0.0) is True                 # низкий roll → реагируем
    assert cw.should_react("reply", True, roll=0.99) is False               # высокий roll → пишем текст


def test_executor_has_reaction_branch():
    src = open(os.path.join(ROOT, "services", "chat_warmup.py"), encoding="utf-8").read()
    assert "SendReactionRequest" in src and "should_react" in src


def test_account_selection_endpoint_and_ui():
    api = api_source()
    assert "async def chatwarmup_accounts" in api
    assert '"/api/miniapp/chatwarmup/accounts"' in api
    html = miniapp_source()
    assert "cwLoadAccounts" in html and "cwToggleAcc" in html
    assert "account_ids:[...CW_ACCS]" in html   # выбранные аккаунты уходят на бэкенд


def test_pulse_suggestion_when_chats_quiet():
    from services.organism import brain
    # есть группы, разогрев не запущен → подсказка оживить чаты
    snap = {"fleet": {"accounts": 5}, "chat_warmup": {"active": 0, "stalled": 0, "chats": 4}}
    sugs = brain.build_suggestions(snap)
    assert any(s["action"].get("kind") == "chatwarmup" for s in sugs)
    # активные простаивают → предупреждение
    snap2 = {"fleet": {"accounts": 5}, "chat_warmup": {"active": 2, "stalled": 2, "chats": 4}}
    assert any(s["id"] == "cw_stalled" for s in brain.build_suggestions(snap2))
    # world отдаёт блок chat_warmup
    world = open(os.path.join(ROOT, "services", "organism", "world.py"), encoding="utf-8").read()
    # Секции снимка собираются параллельно таблицей (name, fn), а не построчным
    # await — проводку проверяем по этой таблице (cf554b2b).
    assert "async def _chat_warmup" in world and '("chat_warmup", _chat_warmup)' in world
    html = miniapp_source()
    assert "if (k==='chatwarmup') return openChatWarmup();" in html


def test_anthropic_key_path_wired():
    # Таблица провайдеров одна на бота и мини-апп: services/ai_keys.py.
    admin = open(os.path.join(ROOT, "bot", "handlers", "admin.py"), encoding="utf-8").read()
    keys = open(os.path.join(ROOT, "services", "ai_keys.py"), encoding="utf-8").read()
    assert "from services.ai_keys import PROVIDERS as _AI_PROVIDERS" in admin
    assert '("anthropic", "Anthropic (Claude)", "ai_anthropic_key", "ANTHROPIC_API_KEY")' in keys
    main = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
    # main.py грузит ключи на старте по той же таблице ai_keys
    assert "for _pid, _label, _skey, _env_name in _AI_KEY_PROVIDERS:" in main


def test_ambient_keyless_flag(monkeypatch):
    """«Модели без ключа»: флаг ambient включается через override из БД/UI."""
    from services import ai_providers, ai_claude
    monkeypatch.delenv("ANTHROPIC_USE_AMBIENT", raising=False)
    ai_providers._KEY_OVERRIDES.pop("ANTHROPIC_USE_AMBIENT", None)
    assert ai_claude._ambient_allowed() is False
    ai_providers.set_ai_keys({"ANTHROPIC_USE_AMBIENT": "1"})   # тумблер ВКЛ
    try:
        assert ai_claude._ambient_allowed() is True
        assert ai_claude.enabled() is True                    # keyless → доступно
    finally:
        ai_providers.set_ai_keys({"ANTHROPIC_USE_AMBIENT": ""})  # снять override
    assert ai_claude._ambient_allowed() is False


def test_ai_status_reports_claude_and_warmup_model():
    body = api_function("ai_status")
    assert '"claude": claude_on' in body                # статус Claude
    assert "warmup_groq_model" in body                  # какая Groq-модель у разогрева
    html = miniapp_source()
    assert 'id="cwAiStatus"' in html
    assert "async function cwAiStatus" in html and "/api/miniapp/ai/status" in html


def test_ambient_toggle_wired():
    admin = open(os.path.join(ROOT, "bot", "handlers", "admin.py"), encoding="utf-8").read()
    assert "adm:ai_ambient" in admin and "ai_anthropic_ambient" in admin
    assert "ANTHROPIC_USE_AMBIENT" in admin
    main = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
    assert "ai_anthropic_ambient" in main and "ANTHROPIC_USE_AMBIENT" in main


# ── Разнообразие голоса флота (фикс: все говорили одинаково с 😂 в конце) ────────
def test_fallback_persona_varies_and_is_stable():
    # разные аккаунты → разные характеры (иначе весь флот одним голосом)
    personas = {cw._fallback_persona(i) for i in range(len(cw._DEFAULT_PERSONAS))}
    assert len(personas) == len(cw._DEFAULT_PERSONAS), "персоны не уникальны"
    # устойчивость: один и тот же id → тот же характер
    assert cw._fallback_persona(42) == cw._fallback_persona(42)
    # часть персон принципиально без эмодзи
    assert any("без эмодзи" in p or "без смайл" in p for p in cw._DEFAULT_PERSONAS)


def test_persona_desc_without_persona_returns_varied_not_empty(monkeypatch):
    import asyncio
    from services import persona_engine

    async def _none(pool, acc_id):
        return None
    monkeypatch.setattr(persona_engine, "get_persona", _none)

    async def _run():
        a = await cw._persona_desc(object(), 1)
        b = await cw._persona_desc(object(), 2)
        return a, b

    loop = asyncio.new_event_loop()
    try:
        a, b = loop.run_until_complete(_run())
    finally:
        loop.close()
    assert a and b, "дефолт-персона не должна быть пустой (иначе единый голос флота)"
    # разные аккаунты почти всегда получают разный характер
    assert a != b


def test_antibot_rules_discourage_emoji_spam():
    r = cw._ANTIBOT_RULES
    assert "без эмодзи" in r.lower() or "БЕЗ эмодзи" in r
    assert "не заканчивай каждую реплику смайликом" in r
    assert "один и тот же смайлик" in r


def test_build_prompt_uses_varied_persona_in_system():
    # дефолт-персона попадает в system-промпт → LLM получает разный голос
    sys1, _ = cw.build_dialogue_prompt(cw._fallback_persona(0), [], None, "", "mixed")
    sys2, _ = cw.build_dialogue_prompt(cw._fallback_persona(3), [], None, "", "mixed")
    assert sys1 != sys2
    assert "не заканчивай каждую реплику смайликом" in sys1  # правило дошло
