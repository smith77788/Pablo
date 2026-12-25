"""Подарок без адреса (services/sales_gift)."""
from services import sales_gift as sg


def test_подарок_узнаётся():
    assert sg.is_gift("это в подарок маме")
    assert sg.is_gift("Сюрприз для друга")
    assert not sg.is_gift("доставка завтра")


def test_дарителю_ссылка_для_получателя():
    t = sg.buyer_note("warm_bot", "abc123")
    assert "t.me/warm_bot?start=gift_abc123" in t and "Получатель сам укажет адрес" in t


def test_получателю_не_раскрываем_подарок():
    assert "сюрприз" in sg.RECIPIENT_HELLO and "адрес" in sg.RECIPIENT_HELLO
