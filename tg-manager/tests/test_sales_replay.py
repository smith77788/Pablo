"""Переигровка проигранной продажи (services/sales_replay)."""
import asyncio
import json

from services import sales_replay as sr

HIST = [
    {"role": "user", "content": "Здравствуйте, есть капучино?"},
    {"role": "assistant", "content": "Да, 250 ₽."},
    {"role": "user", "content": "А доставка в Бровары есть?"},
    {"role": "assistant", "content": "Не знаю."},
    {"role": "user", "content": "Ладно, понятно"},
]


def test_место_поломки_по_вопросу_правки():
    assert sr.break_index(HIST, "Доставляете ли в Бровары?") == 2
    assert sr.break_index([], "что угодно") is None


def test_ответ_клиента_разбирается_и_мусор_отбрасывается():
    assert sr.parse_customer('{"say": "Беру", "outcome": "buy"}') == {"say": "Беру",
                                                                       "outcome": "buy"}
    assert sr.parse_customer("не json") is None
    assert sr.parse_customer('{"say": "x", "outcome": "maybe"}') is None


def test_клиент_играет_своими_словами():
    p = sr.customer_prompt(HIST)
    assert "Бровары" in p and "250" not in p


def _run(customer_answers):
    seen = {}

    async def manager(text, hist):
        seen.setdefault("first", (text, list(hist)))
        return "Да, в Бровары возим за 100 ₽, привезём за час."

    answers = iter(customer_answers)

    async def customer(msgs):
        seen["calls"] = seen.get("calls", 0) + 1
        seen["roles"] = [m["role"] for m in msgs]
        return next(answers)

    return asyncio.run(sr.replay(HIST, "доставка в Бровары", manager=manager,
                                 customer=customer)), seen


def test_клиент_купил_с_правкой():
    res, seen = _run([json.dumps({"say": "Отлично, оформляйте", "outcome": "buy"})])
    assert res["verdict"] == "win"
    assert res["before"] == "Не знаю."
    assert "Бровары" in res["after"]
    text, hist = seen["first"]
    assert text == "А доставка в Бровары есть?" and len(hist) == 2
    # для модели-клиента продавец — user, покупатель — assistant
    assert seen["roles"][0] == "system" and seen["roles"][-1] == "user"


def test_клиент_ушёл_и_с_правкой():
    res, _ = _run([json.dumps({"say": "Подумаю", "outcome": "continue"}),
                   json.dumps({"say": "Дорого", "outcome": "leave"})])
    assert res["verdict"] == "fail"


def test_ии_молчит_переигровки_нет():
    res, _ = _run(["ошибка"])
    assert res is None


def test_ходов_не_больше_лимита_неозначает_отказ():
    res, seen = _run([json.dumps({"say": "А ещё?", "outcome": "continue"})] * sr.ROUNDS)
    assert res is None and seen["calls"] == sr.ROUNDS


def test_продолжение_без_реплики_неозначает_отказ():
    res, seen = _run([json.dumps({"say": "", "outcome": "continue"})])
    assert res is None and seen["calls"] == 1


def test_явный_исход_без_реплики_остаётся_исходом():
    for outcome, verdict in (("buy", "win"), ("leave", "fail")):
        res, seen = _run([json.dumps({"say": "", "outcome": outcome})])
        assert res["verdict"] == verdict and seen["calls"] == 1


def test_правка_становится_вопросом_ответом_с_приоритетом():
    f = sr.extra_faq("Доставка в Бровары?", "Да, 100 ₽")
    from services import bot_sales_persona as bsp
    assert bsp.match_faq("а в Бровары доставляете?", [f]) is f


def test_сводка_говорит_об_итогах_переигровки():
    from services import sales_qc as qc
    f = [{"kind": "lost", "reason": "не знал про доставку", "client": "Аня",
          "replay": "win"},
         {"kind": "lost", "reason": "дорого", "client": "Олег", "replay": "fail"}]
    s = qc.summary_text(f, 2, 2)
    assert "клиент купил в 1, ушёл в 1" in s and "не помогли, я снял" in s
    assert "ушло исправлений: 1" in s
