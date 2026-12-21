"""Возражение в оффер: темы сомнений клиентов бота-продавца, без ИИ."""
import asyncio
import json
from pathlib import Path

from services import crm_objections as O
from services import crm_weekly


def test_topic_price():
    assert O.topics("Ой, дорого") == {"price"}
    assert O.topics("А можно дешевле?") == {"price"}
    assert O.topics("Есть скидка для постоянных?") == {"price"}
    assert O.topics("Дороговато как-то") == {"price"}
    assert "price" not in O.topics("Подскажите дорогу к магазину")


def test_topic_delivery():
    assert O.topics("Сколько стоит доставка?") == {"delivery"}
    assert O.topics("А когда привезут?") == {"delivery"}
    assert O.topics("Долго идёт посылка?") == {"delivery"}
    assert O.topics("Я далеко живу") == {"delivery"}
    assert O.topics("Самовывоз есть?") == {"delivery"}


def test_topic_size():
    assert O.topics("Нет моего размера") == {"size"}
    assert O.topics("А есть другой цвет?") == {"size"}
    assert O.topics("Хочу другого размера") == {"size"}
    assert O.topics("Он маломерит?") == {"size"}


def test_topic_think():
    assert O.topics("Я подумаю") == {"think"}
    assert O.topics("Посоветуюсь с мужем") == {"think"}
    assert O.topics("Позже напишу") == {"think"}
    assert O.topics("напишу потом") == {"think"}


def test_topic_trust():
    assert O.topics("Где почитать отзывы?") == {"trust"}
    assert O.topics("Гарантия есть?") == {"trust"}
    assert O.topics("А точно придёт?") == {"trust"}
    assert O.topics("Это не развод?") == {"trust"}
    assert O.topics("Предоплату страшно") == {"trust"}


def test_topics_none_and_many():
    assert O.topics("Здравствуйте, беру!") == set()
    assert O.topics(None) == set() and O.topics("") == set()
    assert O.topics("Дорого, и доставка долгая, я подумаю") == {"price", "delivery", "think"}


def test_count_distinct_dialogs_and_only_user():
    d1 = [{"role": "user", "content": "дорого"}, {"role": "user", "content": "очень дорого"},
          {"role": "assistant", "content": "Доставка бесплатная, есть отзывы"}]
    d2 = json.dumps([{"role": "user", "content": "А скидка?"}], ensure_ascii=False)
    d3 = json.dumps(json.dumps([{"role": "user", "content": "подумаю"}], ensure_ascii=False))
    d4 = "не json"
    d5 = [{"role": "assistant", "content": "дорого"}, "мусор", None]
    assert O.count([d1, d2, d3, d4, d5, None, {}]) == {"price": 2, "think": 1}


def test_line_threshold_and_text():
    assert O.line({}) is None
    assert O.line({"delivery": 4, "price": 4}) is None
    t = O.line({"delivery": 12, "price": 7, "trust": 2})
    assert t == ("🧩 Чаще всего сомневаются: доставка — 12 диалогов, дорого — 7. "
                 "Идея для предложения: укажите срок и стоимость доставки сразу в ответе с ценой.")
    assert O.line({"think": 5}) == ("🧩 Чаще всего сомневаются: подумаю — 5 диалогов. "
                                    "Идея для предложения: предложите придержать товар до завтра.")
    assert "21 диалог," in O.line({"trust": 21, "size": 1})
    assert "22 диалога" in O.line({"size": 22})
    # Равенство: выше тема, что раньше в списке.
    assert O.line({"trust": 6, "price": 6}).startswith("🧩 Чаще всего сомневаются: дорого — 6")
    for key in O.NAMES:
        assert O.IDEAS[key]


class _Pool:
    def __init__(self, rows):
        self.rows, self.args = rows, None

    async def fetch(self, sql, *args):
        self.sql, self.args = sql, args
        return self.rows


def test_report_reads_own_dialogs_30_days():
    rows = [{"history": json.dumps([{"role": "user", "content": "доставка долго"}], ensure_ascii=False)}
            for _ in range(5)]
    pool = _Pool(rows)
    counts = asyncio.run(O.report(pool, 7))
    assert counts == {"delivery": 5}
    assert pool.args == (7,)
    assert "bot_sales_dialogs" in pool.sql and "owner_id = $1" in pool.sql and "30 days" in pool.sql
    assert O.line(counts).startswith("🧩 Чаще всего сомневаются: доставка — 5 диалогов")


def test_weekly_wiring():
    assert "🧩 x" in crm_weekly.digest_text({"objections": "🧩 x"})
    src = Path(O.__file__).read_text()
    assert "anthropic" not in src and "send_message" not in src
    assert "crm_objections" in Path(crm_weekly.__file__).read_text()
