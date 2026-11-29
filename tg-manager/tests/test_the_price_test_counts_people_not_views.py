"""Победителя в тесте цены объявляют ЛЮДИ, а не повторные показы.

A/B-тест цены в звёздах решал, какая цена станет основной, по счётчикам
`stars_experiments.impressions_*`/`conversions_*` — то есть по числу ПОКАЗОВ.
Человек, зашедший за покупкой пять раз, давал ветке пять «испытаний», а
хи-квадрат, которым считается достоверность, требует испытаний независимых.
Повторные заходы у вариантов распределены неравномерно по определению: тому,
кто уже решился, цена показывается снова. Значит порог «100 показов на
вариант» брался быстрее правды, а по этому выводу владелец МЕНЯЕТ цену.

Данные для честного ответа собирались и выбрасывались: `stars_events`
(schema_v118) пишет строку на каждое событие вместе с `user_id`, и не читал её
НИ ОДИН путь продукта.

Здесь проверяется то, что владелец получает:

  * вывод стоит на уникальных людях, когда журнал событий есть, и повторные
    показы порога больше не берут;
  * при пустом журнале (тест старше таблицы) вывод откатывается на счётчики и
    ПРЯМО называет основание — `basis`, чтобы экран не выдавал одно за другое;
  * чтение вывода ничего не пишет: открыть карточку — не значит закрыть тест.
"""
from __future__ import annotations

import asyncio
import os

import pytest

from services import stars_optimizer as SO

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
live = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")


class _Pool:
    """Пул-заглушка: отдаёт заготовленные строки и ЗАПОМИНАЕТ записи."""

    def __init__(self, events=None, fail=False):
        self.events = events or []
        self.fail = fail
        self.writes = []

    async def fetch(self, q, *a):
        if self.fail:
            raise RuntimeError("журнал событий недоступен")
        return list(self.events)

    async def fetchrow(self, q, *a):
        return None

    async def execute(self, q, *a):
        self.writes.append((q, a))
        return "UPDATE 1"


def _ev(variant, people, buyers, stars=0):
    return {"variant": variant, "people": people, "buyers": buyers, "stars": stars}


# Счётчики показов СИЛЬНО выше порога и с разницей, которую хи-квадрат признал
# бы достоверной. Людей при этом по двадцать на ветку — порога не хватает.
_ROW = {"id": 7, "impressions_a": 400, "impressions_b": 400,
        "conversions_a": 80, "conversions_b": 20}


def test_repeat_views_no_longer_declare_a_winner():
    pool = _Pool([_ev("a", 20, 4), _ev("b", 20, 1)])
    v = asyncio.run(SO.experiment_verdict(pool, _ROW))
    assert v["basis"] == "people", "вывод снова стоит на показах"
    assert (v["base_a"], v["base_b"]) == (20, 20), (
        f"испытаний взято {v['base_a']}/{v['base_b']} вместо числа людей")
    assert v["enough_data"] is False, (
        "двадцать человек на ветку объявлены достаточными — порог берут "
        "повторные показы")
    assert v["winner"] is None and v["completed"] is False, (
        "победитель объявлен на недостаточных данных — владелец сменит цену")
    assert v["need_a"] == 80 and v["need_b"] == 80, (
        "не сказано, сколько ЛЮДЕЙ не хватает")


def test_people_are_counted_per_person_not_per_purchase():
    """Проценты считаются от людей: 5 покупателей из 200 — это 2.5%."""
    pool = _Pool([_ev("a", 200, 5, 250), _ev("b", 200, 20, 1500)])
    v = asyncio.run(SO.experiment_verdict(pool, _ROW))
    assert v["basis"] == "people"
    assert abs(v["cr_a"] - 0.025) < 1e-9, f"cr_a={v['cr_a']}"
    assert abs(v["cr_b"] - 0.1) < 1e-9, f"cr_b={v['cr_b']}"
    assert v["enough_data"] is True, "двести человек на ветку — порог взят"
    assert v["winner"] == "b", "победила цена с меньшим процентом покупок"
    assert (v["people_a"], v["buyers_b"], v["stars_b"]) == (200, 20, 1500), (
        "числа по людям не доходят до экрана")


def test_an_experiment_older_than_the_journal_falls_back_and_says_so():
    pool = _Pool([])
    v = asyncio.run(SO.experiment_verdict(pool, _ROW))
    assert v["basis"] == "views", (
        "пустой журнал выдан за людей — экран скажет неправду об основании")
    assert (v["base_a"], v["hit_a"]) == (400, 80), "счётчики не подхвачены"
    assert v["people_a"] == 0 and v["people_b"] == 0


def test_a_broken_journal_does_not_empty_the_card():
    """Сбой чтения журнала — это откат на счётчики, а не пустой экран."""
    pool = _Pool(fail=True)
    v = asyncio.run(SO.experiment_verdict(pool, _ROW))
    assert v["basis"] == "views"
    assert v["base_b"] == 400


def test_reading_the_verdict_writes_nothing():
    pool = _Pool([_ev("a", 200, 5), _ev("b", 200, 20)])
    v = asyncio.run(SO.experiment_verdict(pool, _ROW))
    assert v["completed"] is True, "контроль ослеп: вывод не дошёл до записи"
    assert pool.writes == [], (
        "просмотр вывода пишет в базу — открытие карточки закроет тест")


def test_the_writing_door_is_a_separate_one():
    """`evaluate_experiment` считает тем же выводом и ПИШЕТ его."""
    src = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "services", "stars_optimizer.py"),
        encoding="utf-8").read()
    i = src.index("async def evaluate_experiment(")
    body = src[i:i + 1600]
    assert "experiment_verdict(pool, row)" in body, (
        "запись считает вывод своим кодом — два счёта одного правила")
    assert "UPDATE stars_experiments" in body, "итог никуда не сохраняется"


@live
def test_postgres_counts_each_person_once():
    """Запрос по людям отдаётся живой базе: DISTINCT проверяется поведением."""
    import asyncpg

    async def run():
        conn = await asyncpg.connect(DSN)
        try:
            exp = await conn.fetchval(
                """INSERT INTO stars_experiments(owner_id, bot_id, name, content_type,
                       price_a, price_b, status)
                   VALUES(991777, 1, 'контроль по людям', 'message', 50, 100, 'running') RETURNING id""")
            # Один человек смотрит цену трижды и покупает один раз.
            for _ in range(3):
                await conn.execute(
                    """INSERT INTO stars_events(experiment_id, bot_id, user_id,
                           variant, event_type, stars_amount)
                       VALUES($1, 1, 555, 'a', 'impression', 0)""", exp)
            await conn.execute(
                """INSERT INTO stars_events(experiment_id, bot_id, user_id,
                       variant, event_type, stars_amount)
                   VALUES($1, 1, 555, 'a', 'conversion', 50)""", exp)
            await conn.execute(
                """INSERT INTO stars_events(experiment_id, bot_id, user_id,
                       variant, event_type, stars_amount)
                   VALUES($1, 1, 777, 'b', 'impression', 0)""", exp)
            st = await SO.people_stats(conn, exp)
            await conn.execute("DELETE FROM stars_events WHERE experiment_id=$1", exp)
            await conn.execute("DELETE FROM stars_experiments WHERE id=$1", exp)
            return st
        finally:
            await conn.close()

    st = asyncio.run(run())
    assert st["people_a"] == 1, f"три показа одному человеку сочтены как {st['people_a']}"
    assert st["buyers_a"] == 1 and st["stars_a"] == 50
    assert st["people_b"] == 1 and st["buyers_b"] == 0

def _bot_card() -> str:
    """Код карточки опыта в боте, без докстринга и комментариев."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = open(os.path.join(root, "bot", "handlers", "stars_hub.py"),
               encoding="utf-8").read()
    i = src.index("async def cb_detail(")
    j = src.index("\n@router.", i)
    return "\n".join(ln for ln in src[i:j].splitlines()
                     if not ln.lstrip().startswith("#"))


def test_the_bot_card_reads_the_same_door():
    """Бот считал процент своим кодом — два ответа на один вопрос.

    Карточка в боте делила покупки на ПОКАЗЫ, то есть по тем же данным
    показывала владельцу процент, отличный от мини-аппа. Третьего счёта быть
    не должно.
    """
    card = _bot_card()
    assert "stars_optimizer.experiment_verdict(pool, row)" in card, (
        "бот не берёт вывод общей дверью")
    assert 'row["conversions_a"] / row["impressions_a"]' not in card, (
        "бот снова считает процент своим кодом по показам")
    assert "evaluate_experiment" not in card, (
        "открытие карточки в боте пишет вывод — тест закроется сам")


def test_the_bot_card_speaks_russian():
    """«CR» и «p-value» владелец не понимает — требование CLAUDE.md."""
    card = _bot_card()
    for bad in ("CR:", "p-value"):
        assert bad not in card, f"в карточке бота осталось «{bad}»"
    assert "Покупают:" in card and "разница случайна" in card, (
        "проценты не названы по-русски")
    assert "по людям" in card, "основание вывода не названо"
