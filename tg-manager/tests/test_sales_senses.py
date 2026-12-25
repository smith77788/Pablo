"""Голосовое и фото клиента (services/sales_senses): заказ без набора текста."""
from __future__ import annotations

import os

import pytest

from services import bot_sales_persona as bsp
from services import sales_media, sales_senses as ss
from tests.test_sales_group import BOT, OWN, _shop

pg = pytest.mark.skipif(not os.getenv("INFRAGRAM_TEST_DSN", ""), reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
MENU = [{"id": i, "name": n, "price_cents": 100, "is_active": True, "in_stock": True}
        for i, n in enumerate(("Кружка синяя", "Ваза", "Торт", "Свеча", "Плед"), 1)]


def test_товар_выбирает_прайс_а_не_модель():
    assert [p["name"] for p in ss.match("На столе стоит ваза с цветами", MENU)] == ["Ваза"]
    assert ss.match("Кот на диване", MENU) == []
    assert ss.match("ваза, торт, свеча, плед и кружка", MENU) == [], "всё сразу — это не узнавание"
    assert ss.match("ваза", [{**MENU[1], "in_stock": False}]) == []


@pg
def test_голосовое_заказ_фото_товар_с_кнопкой(monkeypatch):
    from services import ai_gateway, sales_desk
    staff, said = [], {"voice": "закажу кофе", "seen": "Чашка, в ней кофе"}

    async def _download(http, token, file_id, size=0):
        return b"\xff\xd8\xff", "f.jpg"

    async def _hear(data, filename, owner_id, **kw):
        assert filename == "voice.ogg" and owner_id == OWN
        return said["voice"]

    async def _see(data, *, owner_id=None, hint="", **kw):
        assert "Кофе" in hint
        return ai_gateway.AiReply(text=said["seen"])

    async def _staff(pool, http, **kw):
        staff.append(kw["summary"])
        return 1

    async def body(pool, p, prod, press, sent, edits):
        monkeypatch.setattr(sales_media, "download", _download)
        monkeypatch.setattr(ss, "transcribe", _hear)
        monkeypatch.setattr(ai_gateway, "describe_image", _see)
        monkeypatch.setattr(sales_desk, "notify_staff", _staff)

        async def _copied(*a):
            return True
        monkeypatch.setattr(sales_media, "_copy_to", _copied)

        async def got(**m):
            return await sales_media.intake(pool, None, "t", BOT, OWN, 7, {"from": {"id": 7}, **m}, {})
        text = await got(voice={"file_id": "v", "duration": 4})
        r = await bsp.handle_incoming(pool, BOT, OWN, 7, text, name="Ира")
        assert r["order_id"] and staff == []
        assert await got(voice={"file_id": "v", "duration": 999}) == "" and staff, "длинное — человеку"

        photo = [{"file_id": "p", "file_size": 1}]
        assert await got(photo=photo, caption="такой есть?") == ""
        assert "1000.00 RUB" in sent[-1]["text"]
        assert sent[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == f"sp:buy:{prod['id']}"
        # Не узнали — фото у человека, а на подпись отвечает продавец.
        said["seen"] = "Велосипед"
        assert await got(photo=photo, caption="такой есть?") == "такой есть?"
        assert "На фото: Велосипед" in staff[-1]
        assert await got(animation={"file_id": "x"}, caption="привет") == "привет", "подпись не теряется"
    _shop(monkeypatch, body)
