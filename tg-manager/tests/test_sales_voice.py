"""Голос менеджера: отвечает по сути, честен про ИИ, пишет оформленно и без служебных строк."""
from services import bot_sales_persona as bsp


def test_разметка_для_telegram():
    out = bsp.to_telegram_html("Доставка:\n- Яндекс **3000 ₽**\n* СДЭК <5000> & ко")
    assert out == "Доставка:\n• Яндекс <b>3000 ₽</b>\n• СДЭК &lt;5000&gt; &amp; ко"
    assert bsp.to_telegram_html("**жирно** и *курсив*") == "<b>жирно</b> и *курсив*"


def test_промпт_просит_ответ_по_сути_и_честность():
    sp = bsp.build_system_prompt({"name": "Ника"}, [])
    assert "Сначала ответь на тот вопрос, который задал клиент" in sp
    assert "ответь честно, что ты ИИ-помощник" in sp
    assert "РЕАЛЬНЫЙ живой человек" not in sp and "Ошибайся" not in sp
    assert "«• »" in sp


def test_пауза_печатает_короче():
    assert bsp.typing_delay("") == 0.5 and bsp.typing_delay("x" * 2000) == 2.0


def test_телефон_адрес_и_обещание():
    from services import sales_contact as c
    assert c.plausible_phone("+7 900 123-45-67") and c.plausible_phone("+380 67 123 4567")
    for bad in ("1234567890", "+7 (999 12-3-45-67", "+7 0000000000", "+7 9001234567 8"):
        assert c.plausible_phone(bad) is None, bad
    assert c.find_phone("мой номер 7900 11") == (None, False)
    assert c.find_phone("+7 9001234567 8")[1] is True
    assert c.plausible_address("Москва, Тверская 7") and not c.plausible_address("ул Пушкина дом Колотушкина")
    assert c.promises_handoff("Сейчас передам вас менеджеру")
    assert not c.promises_handoff("После оформления вас соединит наш менеджер")


def test_кривой_номер_не_принят_и_просим_заново():
    a = bsp.detect_actions("мой телефон +7 (999 12-3-45-67", {})
    assert a["phone"] is None and a["phone_bad"] is True


def test_выдуманный_адрес_не_ложится_в_заказ():
    from services import sales_orders as so
    got = so.from_model({"данные": {"Адрес доставки": "ул Пушкина дом Колотушкина"}},
                        ["Адрес доставки"])
    assert got == {}
    c = {so.AWAIT_KEY: "Адрес доставки"}
    assert so.take_answer(c, "тест") is False and so.take_answer(c, "Киев, Крещатик 22") is True


def test_в_карточке_передачи_состав_заказа():
    from services import sales_orders as so
    line = so.handoff_summary([{"name": "Латте", "qty": 2}], 12000, "UAH",
                              {"phone": "+380 67 123 4567", "address": "Киев, Крещатик 22",
                               so.AWAIT_KEY: "Имя"}, bsp.format_price)
    assert line.startswith("🛒 В заказе: Латте ×2 — 120.00 UAH")
    assert "Телефон: +380 67 123 4567" in line and "Адрес: Киев" in line and "_awaiting" not in line
    assert so.handoff_summary([], 0, "UAH", {so.AWAIT_KEY: "Адрес"}, bsp.format_price) == ""


def test_заказ_принят_с_записанными_телефоном_и_адресом():
    from services import sales_orders as so
    rb = so.readback({"phone": "+7 900 123-45-67", "address": "Москва, ул. Выдуманная 5"})
    assert "Телефон: +7 900 123-45-67" in rb and "Адрес: Москва, ул. Выдуманная 5" in rb
    assert "поправлю" in rb and so.readback({}) == ""


def test_пока_человек_не_ответил_менеджер_говорит_и_пересылает(monkeypatch):
    import asyncio
    from services import bot_sales_persona as bsp

    async def turn(*a, **k):
        return {"reply": "Отвечу пока сам", "silent": False, "handoff": False}

    monkeypatch.setattr(bsp, "_handle_turn", turn)

    class Pool:
        def __init__(self, waiting):
            self.waiting = waiting

        async def fetchval(self, q, *a):
            assert "assigned_user_id IS NULL" in q
            return self.waiting

    run = asyncio.new_event_loop().run_until_complete
    r = run(bsp.handle_incoming(Pool(True), 5, 7, 9, "а доставка?"))
    assert r["reply"] and r["forward_to_staff"]
    r = run(bsp.handle_incoming(Pool(None), 5, 7, 9, "а доставка?"))
    assert "forward_to_staff" not in r
    assert "скоро подключится" in bsp.HANDOFF_DEFAULT and "помочь сам" in bsp.HANDOFF_DEFAULT
