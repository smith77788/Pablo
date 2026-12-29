"""Очередь ждущих: деньги вперёд, но не поверх забытых.

Очередь была «кто ждёт дольше всех — сверху», и человек, написавший «беру,
давайте счёт» двадцать минут назад, стоял ниже вчерашнего «а подскажите, у
вас как вообще». Деньги ждали за шумом.
"""
from __future__ import annotations

from pathlib import Path

from services.ai_inbox_assist import (MONEY_INTENTS, label_threads, money_first,
                                      queue_rank)

ROOT = Path(__file__).resolve().parents[1]


def _t(pid, text, overday=False):
    return {"peer_user_id": pid, "waiting": True, "last_text": text,
            "overday": overday}


def _queue(threads):
    label_threads(threads)
    return [t["peer_user_id"] for t in money_first(threads)]


def test_деньги_поднимаются_над_вопросами():
    got = _queue([_t(1, "а подскажите, у вас как вообще"),
                  _t(2, "беру, давайте счёт"),
                  _t(3, "сколько стоит?")])
    assert got == [2, 3, 1], got


def test_забытый_дольше_суток_остаётся_первым():
    # Иначе «деньги вперёд» превращается в способ навсегда потерять того,
    # кто ждёт со вчера: именно их и теряют.
    got = _queue([_t(1, "вы вообще работаете?", overday=True),
                  _t(2, "беру, оформляйте")])
    assert got == [1, 2]


def test_порядок_внутри_групп_не_трогаем():
    # Список приходит уже отсортированным по длительности ожидания, и
    # сортировка в Python устойчива: внутри группы порядок прежний.
    rows = [_t(1, "цена?"), _t(2, "сколько стоит"), _t(3, "беру")]
    assert _queue(rows) == [1, 2, 3]


def test_жалоба_деньгами_не_считается():
    # «Верните деньги» — это не покупка, и поднимать её выше покупателя
    # значило бы путать выручку с возвратом. Жалоба идёт в общей группе.
    assert "complaint" not in MONEY_INTENTS
    got = _queue([_t(1, "верните деньги, обман"), _t(2, "хочу купить")])
    assert got == [2, 1]


def test_группа_считается_по_метке_а_не_по_тексту():
    # queue_rank работает после label_threads: без метки все равны, и
    # порядок остаётся тем, что дал сервер.
    assert queue_rank({"intent": "ready_to_buy"}) == 1
    assert queue_rank({"intent": "question"}) == 2
    assert queue_rank({}) == 2
    assert queue_rank({"overday": True, "intent": "question"}) == 0
    assert queue_rank(None) == 2


def test_отвеченный_разговор_метки_не_получает():
    rows = [{"peer_user_id": 9, "waiting": False, "last_text": "беру"}]
    label_threads(rows)
    assert "intent" not in rows[0], "человек уже не ждёт — очередь его не касается"


def test_порядок_ставит_ручка_ждущих_и_только_она():
    src = (ROOT / "services" / "mini_app_crm.py").read_text("utf-8")
    assert "money_first" in src
    i = src.index("money_first(out.get(\"threads\") or [])")
    assert "if waiting:" in src[i - 300:i], (
        "в общем списке порядок «самые свежие сверху» — это другой смысл")
    js = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text("utf-8")
    assert "дольше суток" in js and "в словах деньги" in js, (
        "правило порядка должно быть названо: иначе список выглядит случайным")
    assert "Сверху тот, кто ждёт дольше всех." not in js, (
        "старая подпись теперь неверна")
