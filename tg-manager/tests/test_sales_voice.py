"""Голос менеджера: отвечает по сути, честен про ИИ, пишет оформленно и без служебных строк."""
from services import bot_sales_persona as bsp


def test_разметка_для_telegram():
    out = bsp.to_telegram_html("Доставка:\n- Яндекс **3000 ₽**\n* СДЭК <5000> & ко")
    assert out == "Доставка:\n• Яндекс <b>3000 ₽</b>\n• СДЭК &lt;5000&gt; &amp; ко"
    assert bsp.to_telegram_html("**жирно** и *курсив*") == "<b>жирно</b> и *курсив*"


def test_промпт_просит_ответ_по_сути_и_честность():
    sp = bsp.build_system_prompt({"name": "Ника"}, [])
    assert "Сначала отвечай на сам вопрос" in sp
    assert "ответь честно, что ты ИИ-помощник" in sp
    assert "РЕАЛЬНЫЙ живой человек" not in sp and "Ошибайся" not in sp
    assert "«• »" in sp


def test_пауза_печатает_короче():
    assert bsp.typing_delay("") == 0.5 and bsp.typing_delay("x" * 2000) == 2.0
