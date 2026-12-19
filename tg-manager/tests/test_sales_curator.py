"""Куратор знаний бота-продавца: чистые правила и проводка.

База — tests/test_sales_curator_postgres.py.
"""
from __future__ import annotations

import os

import pytest

from services import sales_curator as sc

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OWNER = 555


def test_личные_данные_вычищаются():
    t = sc.anonymize("Звоните +7 (900) 123-45-67 или пишите ivan@mail.ru, @ivan_petrov, "
                     "сайт https://shop.ru/x и t.me/shop")
    for leak in ("900", "ivan@mail.ru", "@ivan_petrov", "https://", "t.me/shop"):
        assert leak not in t, leak
    assert "[номер]" in t and "[почта]" in t and "[ник]" in t and "[ссылка]" in t


def test_одинаковый_вопрос_один_кандидат():
    assert sc.dedup_key("faq", "Сколько стоит доставка?") == sc.dedup_key("faq", "сколько СТОИТ доставка")
    assert sc.dedup_key("faq", "доставка") != sc.dedup_key("gap", "доставка")


def test_пустые_реплики_не_знание():
    assert not sc.worth_it("ок", "Отлично, ждём вас завтра в 10")
    assert not sc.worth_it("Сколько стоит доставка?", "да")
    assert sc.worth_it("Сколько стоит доставка?", "Доставка по городу бесплатная от 2 штук")
    assert sc.worth_it("Есть ли гарантия на кофемолку?")


def test_пробел_только_когда_модель_не_знала():
    assert sc.is_gap("Хороший вопрос, уточню и вернусь с ответом", {"provider": "groq"})
    assert not sc.is_gap("Уточните, пожалуйста, адрес доставки", {"provider": "groq"}), \
        "вопрос клиенту — не пробел"
    assert not sc.is_gap("Дайте секунду, уточню", {"provider": None}), "сбой ИИ — не пробел"
    assert sc.is_gap("Дайте секунду", {"provider": "x", "blocked": True}), \
        "назвал цену не из прайса — пробел"


def _msg(mid, who, text, **kw):
    return {"id": mid, "type": "message", "from_id": who, "text": text, **kw}


def test_пары_из_выгрузки_чата():
    me, cl = f"user{OWNER}", "user777"
    data = {"type": "personal_chat", "messages": [
        _msg(1, cl, "Здравствуйте"),
        _msg(2, me, "Добрый день!"),
        _msg(3, cl, "Сколько стоит доставка по городу?"),
        _msg(4, cl, [{"type": "plain", "text": "И за сколько привезёте?"}]),
        _msg(5, me, "Доставка бесплатная от двух штук, привозим за день. Мой номер +79001234567"),
        {"id": 6, "type": "service", "action": "pin_message"},
        _msg(7, cl, "ок"),
    ]}
    pairs = sc.export_pairs(data, OWNER)
    assert len(pairs) == 1, pairs
    q, a = pairs[0]
    assert "доставка по городу" in q and "привезёте" in q, "реплики клиента склеиваются"
    assert "бесплатная" in a and "+7900" not in a and "[номер]" in a


def test_выгрузка_всего_аккаунта_и_группы_отклоняются():
    with pytest.raises(ValueError, match="одного чата"):
        sc.export_pairs({"chats": {"list": []}}, OWNER)
    with pytest.raises(ValueError, match="группы"):
        sc.export_pairs({"type": "private_supergroup", "messages": []}, OWNER)
    with pytest.raises(ValueError):
        sc.export_pairs([], OWNER)


def test_проводка():
    def src(*p):
        return open(os.path.join(ROOT, *p), encoding="utf-8").read()
    assert "sales_curator.from_staff_reply(" in src("services", "sales_desk.py")
    assert "sales_curator.notify_owners(" in src("services", "sales_desk.py")
    assert "sales_curator.record_gap(" in src("services", "bot_sales_persona.py")
    main = src("main.py")
    assert "sales_knowledge_handler.router" in main
    # Меню команд ограничено 13 пунктами: /knowledge работает, но в меню не стоит.
    assert 'Command("knowledge")' in src("bot", "handlers", "sales_knowledge.py")
    h = src("bot", "handlers", "sales_knowledge.py")
    for action in ("menu", "ok", "no", "next", "answer", "all", "upload", "persona"):
        assert f'KnowledgeCb.filter(F.action == "{action}")' in h, action
    from bot.callbacks import KnowledgeCb
    assert KnowledgeCb(action="menu").pack() == "kbc:menu:0", \
        "кнопка в сводке Куратора (sales_curator.notify_owners) собрана строкой"
