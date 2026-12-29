"""Город в поиске по сети — отбор, а не украшение.

Покупатель в Киеве пишет «пуховик до 5000 Киев». Пуховик из другой страны ему
не товар: показать его как найденное — обман, за который он поедет зря. Город
узнаётся по списку городов, где у сети вообще есть продавцы, и из слов товара
убирается; пусто в его городе — об этом говорится словом.
"""
from __future__ import annotations

import asyncio

import pytest

from services import net_search as ns

KNOWN = {"киев", "львов", "одесса"}


def test_город_отделяется_от_слов_товара():
    words = ns.parse("@bot пуховик до 5000 Киев")["words"]
    rest, city = ns.split_city(words, KNOWN)
    assert city == "киев"
    assert "киев" not in rest and "пуховик" in rest, (
        "город в словах товара тянет наверх «пуховик Киевский»")


def test_город_узнаётся_только_по_списку_сети():
    # Гадать по виду слова нельзя: «пуховик» и «Житомир» выглядят одинаково.
    rest, city = ns.split_city(["пуховик", "житомир"], KNOWN)
    assert city == "" and rest == ["пуховик", "житомир"]
    # Городов у сети нет вовсе — отбора нет, а не «ничего не найдено».
    assert ns.split_city(["пуховик", "киев"], set()) == (["пуховик", "киев"], "")


def test_из_одного_города_товар_не_исчезает():
    # «@bot Киев» — город без товара: отбирать нечего, ищем как раньше.
    rest, city = ns.split_city(["киев"], KNOWN)
    assert city == "киев" and rest == []


class _Pool:
    """Запоминает города и отдаёт товары, которые выбрал бы Postgres."""

    def __init__(self, items, cities=KNOWN):
        self.items, self.cities, self.calls = items, cities, []

    async def fetch(self, q, *a):
        if "DISTINCT lower(p.city)" in q:
            return [{"city": c} for c in sorted(self.cities)]
        city = str(a[3] or "")
        self.calls.append(city)
        return [dict(it) for it in self.items
                if not city or str(it.get("city", "")).lower() == city]


def _item(name, city, pid=1):
    return {"id": pid, "owner_id": 1, "name": name, "price_cents": 100000,
            "currency": "UAH", "city": city, "shop": "Дом", "bot_username": "b"}


def test_чужой_город_в_выдачу_не_попадает():
    pool = _Pool([_item("Пуховик тёплый", "Киев"), _item("Пуховик лёгкий", "Львов", 2)])
    got = asyncio.run(ns.find(pool, "@bot пуховик Киев"))
    assert [it["city"] for it in got["items"]] == ["Киев"]
    assert got["city"] == "киев" and got["elsewhere"] is False
    assert pool.calls[0] == "киев", "отбор по городу обязан дойти до запроса"


def test_пусто_в_его_городе_названо_честно():
    pool = _Pool([_item("Пуховик лёгкий", "Львов", 2)])
    got = asyncio.run(ns.find(pool, "@bot пуховик Киев"))
    assert got["elsewhere"] is True, "другие города — не находка в его городе"
    assert [it["city"] for it in got["items"]] == ["Львов"]
    text, _rows = ns.render(got["query"], got["items"], "bot",
                            city=got["city"], elsewhere=got["elsewhere"])
    assert "в городе Киев" in text and "никто не продаёт" in text
    assert "Есть в других городах" in text


def test_без_города_ничего_не_меняется():
    pool = _Pool([_item("Пуховик тёплый", "Киев"), _item("Пуховик лёгкий", "Львов", 2)])
    got = asyncio.run(ns.find(pool, "@bot пуховик"))
    assert len(got["items"]) == 2 and got["city"] == "" and got["elsewhere"] is False
    text, _rows = ns.render(got["query"], got["items"], "bot")
    assert "в сети Infragram:" in text and "в городе" not in text


def test_пустой_ответ_называет_город():
    pool = _Pool([])
    got = asyncio.run(ns.find(pool, "@bot пуховик Киев"))
    assert got["items"] == [] and got["elsewhere"] is False
    text, rows = ns.render(got["query"], got["items"], "bot",
                           city=got["city"], elsewhere=got["elsewhere"])
    assert "в городе Киев" in text and rows == []
    assert "start=errand" in text, "пустой ответ — не конец: поручение сети"


def test_запрос_без_слов_в_базу_не_ходит():
    class Boom:
        async def fetch(self, *a):
            raise AssertionError("искать нечего")
    assert asyncio.run(ns.find(Boom(), "@bot"))["items"] == []


def test_упавший_список_городов_не_ломает_поиск():
    class Half(_Pool):
        async def fetch(self, q, *a):
            if "DISTINCT lower(p.city)" in q:
                raise RuntimeError("нет связи")
            return await super().fetch(q, *a)
    pool = Half([_item("Пуховик тёплый", "Киев")])
    got = asyncio.run(ns.find(pool, "@bot пуховик Киев"))
    assert got["city"] == "" and len(got["items"]) == 1, (
        "без списка городов ищем как раньше, а не отдаём пустоту"


    )


@pytest.mark.parametrize("text", ["@bot пуховик киев", "@bot ПУХОВИК КИЕВ",
                                   "@bot Киев пуховик"])
def test_город_узнаётся_в_любом_месте_и_регистре(text):
    pool = _Pool([_item("Пуховик тёплый", "Киев")])
    assert asyncio.run(ns.find(pool, text))["city"] == "киев"
