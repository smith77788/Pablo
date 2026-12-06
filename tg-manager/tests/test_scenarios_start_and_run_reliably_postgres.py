"""Сценарии запускаются и доходят до конца — на живой базе.

ЧТО БЫЛО (жалоба владельца: «сценарии падают / не запускаются»):

1. Одно сбойное событие шины останавливало запуск сценариев у ВСЕХ
   владельцев. Разбор события шёл одной транзакцией: ошибка в любом
   сценарии (или событие с данными не того вида) откатывала её, курсор не
   сдвигался, и следующий заход падал на том же событии — навсегда.
2. Шаги прогонов исполнялись строго по очереди: один медленный ответ ИИ
   или вебхук задерживал сообщения всех людей всех владельцев.
3. Шаг «Ответ ИИ» не имел общего потолка: таймаут шага до Claude не
   доходил (там всегда стояли 30 с плюс повторы SDK), а запасные
   провайдеры добавляли свои таймауты.
4. Сломанная разметка в тексте шага («<3», незакрытый тег) — Telegram
   отвечает 400, исполнитель повторял тот же запрос пять раз с паузами до
   четырёх минут и ронял прогон с причиной «bad_request» по-английски.
5. Тестовый запуск сценария без выбранного бота («все мои боты») падал на
   первом же сообщении: «Некому отправить».

Telegram подменён, база — настоящая (INFRAGRAM_TEST_DSN).
"""
from __future__ import annotations

import asyncio
import time

import pytest

from tests.test_workflow_runtime_postgres import (  # noqa: F401 - фикстуры
    BOT_ID, OWNER, USER, _emit_old, _run, _run_row, _texts, _tick, _workflow,
    pool, tg,
)

USER2 = 70772


async def _second_person(pool):
    await pool.execute(
        "INSERT INTO bot_users(bot_id, user_id, first_name, is_active) "
        "VALUES($1,$2,'Боря',TRUE) ON CONFLICT DO NOTHING", BOT_ID, USER2)


# ── 1. Сбойное событие не останавливает шину ────────────────────────────────

def test_a_broken_scenario_does_not_stop_the_others_and_leaves_a_trace(pool, tg, monkeypatch):
    """Сценарий, на котором запуск падает, не мешает соседнему: курсор
    идёт дальше, соседний прогон заведён, а у сломанного — упавший прогон с
    причиной в журнале (его видно владельцу и можно повторить)."""
    from services import workflow_runtime as rt

    real_start = rt.start_run

    async def go():
        bad = await _workflow(pool, [{"type": "message", "text": "Сломанный"}])
        good = await _workflow(pool, [{"type": "message", "text": "Рабочий"}])
        ev = await _emit_old(pool, "contact.started", {"param": ""})

        async def start(conn, wf, *a, **kw):
            if wf["id"] == bad:
                raise ValueError("ошибка в данных сценария")
            return await real_start(conn, wf, *a, **kw)

        monkeypatch.setattr(rt, "start_run", start)
        await rt.dispatch_events(pool)
        monkeypatch.setattr(rt, "start_run", real_start)

        assert await rt.bus.get_cursor(pool, rt.CONSUMER) >= ev, "шина встала на событии"
        assert (await _run_row(pool, good))["status"] == "running"
        failed = await _run_row(pool, bad)
        assert failed["status"] == "failed"
        assert failed["error_message"].startswith(rt.START_FAILED_PREFIX)
        assert await pool.fetchval(
            "SELECT outcome FROM workflow_step_log WHERE run_id=$1", failed["id"]) == "start_failed"
        assert await pool.fetchval(
            "SELECT count(*) FROM automation_events WHERE owner_id=$1 "
            "AND event_type='workflow.failed'", OWNER) == 1
        # Соседний сценарий доходит до человека.
        await _tick(pool)
        assert "Рабочий" in _texts(tg)

    _run(go())


def test_an_event_with_odd_data_does_not_stop_the_bus(pool, tg):
    """Событие, у которого вместо объекта — список (старые или чужие
    записи), раньше роняло разбор на `.get` и вставало в шине навсегда."""
    from services import workflow_runtime as rt

    async def go():
        wf_id = await _workflow(pool, [{"type": "message", "text": "Привет"}])
        odd = await pool.fetchval(
            "INSERT INTO automation_events (owner_id, event_type, bot_id, chat_id, data, "
            "created_at) VALUES ($1, 'contact.started', $2, $3, '[1, 2]'::jsonb, "
            "now() - interval '5 seconds') RETURNING id", OWNER, BOT_ID, USER)
        await rt.dispatch_events(pool)
        assert await rt.bus.get_cursor(pool, rt.CONSUMER) >= odd
        assert (await _run_row(pool, wf_id))["status"] == "running"

    _run(go())


def test_a_database_blip_still_replays_the_event(pool, tg, monkeypatch):
    """Обратная сторона: обрыв связи с базой — НЕ повод пропустить событие,
    его надо разобрать ещё раз."""
    import asyncpg

    from services import workflow_runtime as rt

    async def go():
        await _workflow(pool, [{"type": "message", "text": "Привет"}])
        ev = await _emit_old(pool, "contact.started", {"param": ""})

        async def blip(*a, **kw):
            raise asyncpg.exceptions.ConnectionDoesNotExistError("связь потеряна")

        monkeypatch.setattr(rt, "start_run", blip)
        with pytest.raises(asyncpg.exceptions.ConnectionDoesNotExistError):
            await rt.dispatch_events(pool)
        assert await rt.bus.get_cursor(pool, rt.CONSUMER) < ev

    _run(go())


def test_transient_failures_are_told_apart():
    import asyncpg

    from services import workflow_runtime as rt
    assert rt.is_transient(ConnectionResetError())
    assert rt.is_transient(asyncpg.exceptions.DeadlockDetectedError("x"))
    assert not rt.is_transient(ValueError("кривые данные"))
    assert not rt.is_transient(asyncpg.exceptions.UndefinedColumnError("x"))


# ── 2. Медленный шаг не держит остальных ─────────────────────────────────────

def test_a_slow_ai_step_does_not_hold_up_other_people(pool, tg, monkeypatch):
    """Прогон Ани стоит в очереди первым и ждёт ответа ИИ; сообщение Боре
    уходит, не дожидаясь его."""
    from services import ai_gateway

    async def slow_chat(messages, **kw):
        await asyncio.sleep(1.0)
        return ai_gateway.AiReply(text="Ответ ИИ")

    monkeypatch.setattr(ai_gateway, "chat", slow_chat)

    async def go():
        await _second_person(pool)
        ai_wf = await _workflow(pool, [{"type": "ai", "text": "Поздоровайся"}],
                                trigger="manual")
        msg_wf = await _workflow(pool, [{"type": "message", "text": "Привет, Боря"}],
                                 trigger="manual")
        from services import workflow_engine as wf
        a = await wf.execute_workflow(pool, OWNER, ai_wf, chat_id=USER)
        b = await wf.execute_workflow(pool, OWNER, msg_wf, chat_id=USER2)
        # Аня в очереди раньше Бори.
        await pool.execute("UPDATE workflow_runs SET next_run_at = now() - interval '1 minute' "
                           "WHERE id=$1", a["run_id"])
        await _tick(pool)
        order = [m["text"] for m in tg if m["method"] == "sendMessage"]
        assert order == ["Привет, Боря", "Ответ ИИ"], order
        assert (await pool.fetchval("SELECT status FROM workflow_runs WHERE id=$1",
                                    b["run_id"])) == "completed"

    _run(go())


def test_runs_of_one_person_stay_in_order():
    """Параллельно — разные люди; прогоны одного человека в одном боте идут
    друг за другом (порядок сообщений и предел за сутки — на него)."""
    from services import workflow_runtime as rt
    runs = [{"id": 1, "bot_id": 5, "chat_id": 10}, {"id": 2, "bot_id": 5, "chat_id": 11},
            {"id": 3, "bot_id": 5, "chat_id": 10}, {"id": 4, "bot_id": None, "chat_id": None},
            {"id": 5, "bot_id": None, "chat_id": None}]
    groups = sorted([[r["id"] for r in g] for g in rt.batch_groups(runs)])
    assert groups == [[1, 3], [2], [4], [5]]


# ── 3. Потолок шага «Ответ ИИ» ───────────────────────────────────────────────

def test_an_ai_step_that_takes_too_long_sends_the_fallback(pool, tg, monkeypatch):
    from services import ai_gateway
    from services import workflow_runtime as rt

    async def hang(messages, **kw):
        await asyncio.sleep(30)
        return ai_gateway.AiReply(text="поздно")

    monkeypatch.setattr(ai_gateway, "chat", hang)
    monkeypatch.setattr(rt, "_AI_STEP_DEADLINE", 0.3)

    async def go():
        wf_id = await _workflow(pool, [{"type": "ai", "text": "Ответь",
                                        "fallback": "Менеджер ответит позже"}])
        await _emit_old(pool, "contact.started", {"param": ""})
        started = time.monotonic()
        await _tick(pool)
        assert time.monotonic() - started < 10
        assert _texts(tg) == ["Менеджер ответит позже"]
        assert (await _run_row(pool, wf_id))["status"] == "completed"

    _run(go())


# ── 4. Сломанная разметка ────────────────────────────────────────────────────

def _strict_telegram(monkeypatch, sent, *, always_refuse=False):
    """Telegram, который, как настоящий, отвергает сломанную разметку."""
    from services import bot_api
    from services.workflow_engine import markup_problem

    async def _send(http, token, chat_id, text, buttons=None, reply_markup=None,
                    disable_notification=False):
        if always_refuse or markup_problem(text):
            return False, None, "bad_request"
        sent.append({"method": "sendMessage", "chat_id": chat_id, "text": text})
        return True, None, ""

    monkeypatch.setattr(bot_api, "send_message_classified", _send)


def test_broken_markup_goes_out_as_plain_text_at_once(pool, tg, monkeypatch):
    from services import workflow_runtime as rt
    _strict_telegram(monkeypatch, tg)

    async def go():
        wf_id = await _workflow(pool, [{"type": "message", "text": "Скидка <3 дня на <b>всё"},
                                       {"type": "message", "text": "Второе"}])
        await _emit_old(pool, "contact.started", {"param": ""})
        await _tick(pool)
        assert _texts(tg) == ["Скидка &lt;3 дня на всё", "Второе"]
        run = await _run_row(pool, wf_id)
        assert run["status"] == "completed"
        detail = await pool.fetchval(
            "SELECT detail FROM workflow_step_log WHERE run_id=$1 AND step_idx=0 "
            "AND outcome='sent'", run["id"])
        assert detail == rt.SENT_AS_PLAIN_NOTE

    _run(go())


def test_a_refusal_that_a_retry_cannot_fix_fails_at_once_in_russian(pool, tg, monkeypatch):
    _strict_telegram(monkeypatch, tg, always_refuse=True)

    async def go():
        wf_id = await _workflow(pool, [{"type": "message", "text": "Привет"}])
        await _emit_old(pool, "contact.started", {"param": ""})
        await _tick(pool)
        run = await _run_row(pool, wf_id)
        assert run["status"] == "failed", "прогон ждёт бесполезных повторов"
        assert "bad_request" not in run["error_message"]
        assert "Telegram отклонил сообщение" in run["error_message"]
        details = [r["detail"] for r in await pool.fetch(
            "SELECT detail FROM workflow_step_log WHERE run_id=$1", run["id"])]
        assert not any("bad_request" in (d or "") for d in details), details

    _run(go())


def test_markup_problems_are_found_before_switching_on():
    from services import workflow_engine as wf
    assert wf.markup_problem("Привет, <b>{{name}}</b>! <a href=\"https://x.ru\">Сайт</a>") is None
    assert wf.markup_problem("Люблю <3")
    assert wf.markup_problem("<b>не закрыт")
    assert wf.markup_problem("<div>чужой тег</div>")
    probs = wf.check_steps([{"type": "message", "text": "Скидка <3 дня"}], "start")
    assert any("разметка" in p["text"] for p in probs), probs


# ── 5. Тест сценария без выбранного бота ─────────────────────────────────────

def test_a_test_run_of_a_scenario_on_all_bots_uses_the_bot_the_person_opened(pool, tg):
    from services import workflow_engine as wf

    async def go():
        res = await wf.create_workflow(pool, OWNER, "На всех ботах",
                                       steps=wf.validate_steps(
                                           [{"type": "message", "text": "Тест"}]),
                                       bot_id=None)
        out = await wf.execute_workflow(pool, OWNER, res["id"], chat_id=USER)
        assert out["ok"], out
        assert await pool.fetchval("SELECT bot_id FROM workflow_runs WHERE id=$1",
                                   out["run_id"]) == BOT_ID
        await _tick(pool)
        assert _texts(tg) == ["Тест"]
        assert (await _run_row(pool, res["id"]))["status"] == "completed"
        # Кто не открывал ни одного бота — понятный отказ, а не упавший прогон.
        out = await wf.execute_workflow(pool, OWNER, res["id"], chat_id=555000111)
        assert not out["ok"] and "не открывал" in out["error"]

    _run(go())

