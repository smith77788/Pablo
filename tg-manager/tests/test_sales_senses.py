"""Приватные голосовые клиента и фото: локальные правила и передача человеку."""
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
def test_голосовое_человеку_текстовый_заказ_фото_товар_с_кнопкой(monkeypatch):
    from services import sales_desk
    staff, said = [], {"voice": "закажу кофе", "seen": "Чашка, в ней кофе"}

    # Downstream controls: inject a synthetic already-recognized receipt at
    # the recognition boundary, never recreate an external provider in tests.
    async def _hear(http, token, owner_id, media, duration):
        assert owner_id == OWN
        return said["voice"] if duration <= ss.VOICE_MAX_SEC else None

    async def _see(pool, http, token, owner_id, persona, media, caption):
        assert owner_id == OWN
        products = await bsp.list_products(pool, persona["id"], active_only=True)
        assert any(p["name"] == "Кофе" for p in products)
        return ss.match(said["seen"], products), said["seen"]

    async def _staff(pool, http, **kw):
        staff.append(kw["summary"])
        return 1

    async def body(pool, p, prod, press, sent, edits):
        monkeypatch.setattr(ss, "hear", _hear)
        monkeypatch.setattr(ss, "look", _see)
        monkeypatch.setattr(sales_desk, "notify_staff", _staff)

        async def _copied(*a):
            return True
        monkeypatch.setattr(sales_media, "_copy_to", _copied)

        async def got(**m):
            return await sales_media.intake(pool, None, "t", BOT, OWN, 7, {"from": {"id": 7}, **m}, {})
        before = await pool.fetchval("SELECT count(*) FROM bot_sales_orders WHERE owner_id=$1", OWN)
        text = await got(voice={"file_id": "v", "duration": 4})
        assert text == "" and len(staff) == 1, "голосовое человеку, не в обычный ход"
        assert await pool.fetchval("SELECT count(*) FROM bot_sales_orders WHERE owner_id=$1", OWN) == before
        # Existing deliberately typed text continues to drive the sales rules.
        r = await bsp.handle_incoming(pool, BOT, OWN, 7, "закажу кофе", name="Ира")
        assert r["order_id"]
        assert await got(voice={"file_id": "v", "duration": 999}) == "" and len(staff) >= 2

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


@pg
def test_private_media_stays_in_existing_human_path_without_recognition(monkeypatch):
    from services import ai_gateway, ai_providers, sales_desk
    calls, staff = [], []

    async def forbidden(*args, **kwargs):
        calls.append("recognition")
        raise AssertionError("private media recognition must not run")

    def no_discovery(*args, **kwargs):
        calls.append("provider")
        raise AssertionError("must not discover providers")

    async def _staff(pool, http, **kwargs):
        staff.append(kwargs["summary"])
        return 1

    async def _copied(*args):
        return True

    async def body(pool, p, prod, press, sent, edits):
        monkeypatch.setattr(ai_providers, "configured_providers", no_discovery)
        monkeypatch.setattr(ai_gateway, "describe_image", forbidden)
        monkeypatch.setattr(sales_media, "download", forbidden)
        monkeypatch.setattr(sales_desk, "notify_staff", _staff)
        monkeypatch.setattr(sales_media, "_copy_to", _copied)
        before = await pool.fetchval("SELECT count(*) FROM bot_sales_orders WHERE owner_id=$1", OWN)
        async def got(**m):
            return await sales_media.intake(pool, None, "t", BOT, OWN, 7, {"from": {"id": 7}, **m}, {})
        assert await got(voice={"file_id": "synthetic-voice", "duration": 4}) == ""
        assert await got(photo=[{"file_id": "synthetic-photo", "file_size": 1}],
                         caption="такой есть?") == "такой есть?"
        assert len(staff) == 2 and all("На фото:" not in item for item in staff)
        assert all("sp:buy:" not in str(item.get("reply_markup", "")) for item in sent)
        assert await pool.fetchval("SELECT count(*) FROM bot_sales_orders WHERE owner_id=$1", OWN) == before
        assert calls == []
    _shop(monkeypatch, body)
