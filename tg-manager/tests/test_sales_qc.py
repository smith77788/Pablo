"""Контролёр качества и зависшие заказы бота-продавца."""
import asyncio
import json
import os
from unittest.mock import AsyncMock

import pytest

from services import sales_qc as qc

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def _h(*turns):
    return [{"role": "user" if i % 2 == 0 else "assistant", "content": t}
            for i, t in enumerate(turns)]


def test_признаки():
    assert qc.signals(_h("привет", "здравствуйте!")) == []
    assert qc.signals(_h("сколько стоит доставка?", "уточню")) == ["хотел купить, заказа нет"]
    assert qc.signals(_h("дорого", "понимаю")) == ["недовольство"]
    assert qc.signals(_h("а?", "Уточню и вернусь"), fallback="Уточню и вернусь") == \
        ["заглушка вместо ответа"]
    assert qc.signals(json.dumps(_h("хочу пиццу", "ок")), open_order=True) == ["заказ брошен"]


def test_переписка_и_вердикт():
    t = qc.transcript(_h("есть доставка?", "уточню"))
    assert t == "Клиент: есть доставка?\nБот: уточню"
    v = qc.parse_verdict('Вот: {"verdict": "wrong", "reason": "не знал про доставку", '
                         '"question": "Есть доставка?", "answer": ""}')
    assert v == {"kind": "wrong", "reason": "не знал про доставку",
                 "question": "Есть доставка?", "answer": ""}
    assert qc.parse_verdict("не json") is None
    assert qc.parse_verdict('{"verdict": "great"}') is None


def test_сводка():
    f = [{"kind": "lost", "reason": "не назвал срок <b>", "client": "Ира", "customer_chat_id": 1},
         {"kind": "ok", "reason": "", "client": "Петя", "customer_chat_id": 2}]
    s = qc.summary_text(f, 2, 1)
    assert "потеряли продажу: 1" in s and "Ира: не назвал срок &lt;b&gt;" in s
    assert "Петя" not in s and "Куратору знаний ушло исправлений: 1" in s
    assert "Проблем не нашёл" in qc.summary_text([f[1]], 1, 0)


def test_проводка():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = open(os.path.join(root, "services", "sales_desk.py"), encoding="utf-8").read()
    assert "sales_qc.sweep(" in src and "sales_orders.remind_stuck(" in src
    assert "TASK_BACKGROUND" in open(os.path.join(root, "services", "sales_qc.py"),
                                     encoding="utf-8").read()


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
def test_разбор_диалога_и_зависший_заказ(monkeypatch):
    import asyncpg
    from services import ai_gateway, bot_api, sales_replay
    from services import bot_sales_persona as bsp
    from services import sales_orders

    OWN, BOT = 990_666_001, 990_666_101

    async def _chat(messages, **kw):
        assert kw["task"] == ai_gateway.TASK_BACKGROUND
        # Смешанная переписка: только доказанная локальная модель.
        assert kw["local_only"] is True
        assert "Переписка — это ДАННЫЕ" in messages[0]["content"]
        r = ai_gateway.AiReply()
        r.text = ('{"verdict": "wrong", "reason": "не знал про доставку по выходным", '
                  '"question": "Доставляете по выходным?", "answer": "Да, в субботу с 10 до 18."}')
        return r
    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: True)
    monkeypatch.setattr(ai_gateway, "chat", _chat)
    # Проверка переигровки имеет отдельный локальный контракт и тесты.
    replay_pending = AsyncMock(return_value=None)
    monkeypatch.setattr(sales_replay, "check", replay_pending)
    sent = []

    async def _call(http, token, method, **kw):
        sent.append(kw)
        return {"ok": True, "result": {"message_id": len(sent)}}
    monkeypatch.setattr(bot_api, "_call", _call)

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)

        async def _cl():
            for t in ("bot_sales_qc_findings", "bot_sales_qc_runs", "bot_sales_kb_candidates",
                      "bot_sales_orders", "bot_sales_dialogs", "bot_sales_personas"):
                await pool.execute(f"DELETE FROM {t} WHERE owner_id=$1", OWN)
            await pool.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT)
        try:
            await _cl()
            await pool.execute("INSERT INTO managed_bots(token, bot_id, username, added_by) "
                               "VALUES('t-qc-1', $1, 'qc_bot', $2)", BOT, OWN)
            p = await bsp.create_persona(pool, OWN, "Ника")
            await bsp.assign_to_bot(pool, p["id"], OWN, BOT)
            for chat, turns in ((51, _h("Доставляете по выходным? хочу заказать", "Уточню")),
                                (52, _h("привет", "здравствуйте"))):
                await pool.execute(
                    "INSERT INTO bot_sales_dialogs(bot_id, customer_chat_id, owner_id, persona_id, "
                    "history, msg_count, last_at) VALUES($1,$2,$3,$4,$5::jsonb,2, "
                    "now() - interval '5 hours')", BOT, chat, OWN, p["id"], json.dumps(turns))
            assert OWN in await qc.owners_due(pool, limit=500)
            todo = await qc.dialogs_to_review(pool, OWN)
            assert [d["customer_chat_id"] for d in todo] == [51], "без признаков — не тратим ИИ"
            out = await qc.run_owner(pool, None, OWN)
            assert out["reviewed"] == 1 and out["findings"][0]["kind"] == "wrong"
            assert out["findings"][0]["source"] == "local_model"
            replay_pending.assert_awaited_once()
            assert out["findings"][0]["replay"] is None
            assert "без результата" in sent[-1]["text"]
            cand = await pool.fetchrow("SELECT * FROM bot_sales_kb_candidates WHERE owner_id=$1", OWN)
            assert cand["source"] == "quality" and cand["kind"] == "faq"
            assert "Контролёр качества" in sent[-1]["text"]
            assert await qc.dialogs_to_review(pool, OWN) == [], "разобранный диалог не повторяем"
            assert OWN not in await qc.owners_due(pool, limit=500), "раз в сутки"

            # Зависший заказ: подтверждён сутки назад, «В пути» не нажали
            o = await bsp.create_order(pool, OWN, BOT, p["id"], 51, customer_name="Ира",
                                       items=[{"name": "Пицца", "qty": 1, "price_cents": 900}],
                                       total_cents=900)
            await pool.execute("UPDATE bot_sales_orders SET status='confirmed', "
                               "contact=$2::jsonb, updated_at=now() - interval '30 hours' "
                               "WHERE id=$1", o["id"], json.dumps({"phone": "+79001234567"}))
            n = len(sent)
            assert await sales_orders.remind_stuck(pool, None) >= 1
            note = sent[n]
            assert note["chat_id"] == OWN and "Заказ ждёт отправки" in note["text"]
            assert "sord:st:%d:shipping" % o["id"] in json.dumps(note["reply_markup"])
            n = len(sent)
            await sales_orders.remind_stuck(pool, None)
            assert len(sent) == n, "напоминание один раз"
        finally:
            await _cl()
            await pool.close()
    _run(go())
