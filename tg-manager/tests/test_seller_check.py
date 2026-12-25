"""Проверка продавца пересылкой (services/seller_check)."""
from services import seller_check as sc


def test_признаки_схем_в_тексте():
    t = "Только сегодня! Полная предоплата на карту 4111 1111 1111 1111, можно USDT"
    flags = sc.scan(t)
    assert any("номер карты" in f for f in flags)
    assert any("полную предоплату" in f for f in flags)
    assert any("криптовалют" in f for f in flags)
    assert any("торопит" in f for f in flags)


def test_обычный_текст_без_тревоги():
    assert sc.scan("Здравствуйте! Свитер есть в размере M, отправим Новой почтой.") == []


def test_возраст_аккаунта_оценивается():
    old = sc.age_days(100_000_000)
    new = sc.age_days(8_000_000_000)
    assert old is not None and old > 3000
    assert new is None or new < old


def test_ответ_с_открытой_историей():
    out = sc.render("Ромашка", "user", 2000, [], {"done": 42, "buyers": 30,
                                                  "cancelled": 1, "since": "06.2026"})
    assert "Продаёт через Infragram" in out and "42" in out and "30" in out
    assert "Тревожных признаков не нашёл" in out


def test_новый_аккаунт_и_схема_дают_совет():
    out = sc.render("Вася", "user", 10, ["просит полную предоплату"], None)
    assert "совсем новый" in out and "не переводите всю сумму" in out


def test_имя_экранируется():
    assert "<b>Проверка: &lt;b&gt;</b>" in sc.render("<b>", "channel", None, [], None)
