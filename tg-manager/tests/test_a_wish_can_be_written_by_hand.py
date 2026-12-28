"""Желание можно записать руками, и оно ложится тем же спросом.

До этого желания появлялись только разбором переписки: товар, названный в
звонке, на встрече или в чужом мессенджере, записать было негде, а пустой
экран всё равно обещал, что «добавить можно и руками». Теперь путь есть
(docs/INTENT.md, пункт 8: рабочий ввод, без фальшивых подписей).

Главное здесь — один вид товара. Руками записанное «Синее Платье» и
«синее платье» от ИИ обязаны быть одной строкой спроса: иначе сводка
покажет два разных товара по одному человеку, а «Появилось» (ищет по
точному item) найдёт половину ждущих.
"""
from pathlib import Path

import pytest

from services import crm_promises

ROOT = Path(__file__).resolve().parents[1]
CLIENTS = (ROOT / "mini_app" / "screens" / "crm_clients.js").read_text(encoding="utf-8")
PROMISES = (ROOT / "mini_app" / "screens" / "promises.js").read_text(encoding="utf-8")
UCH = (ROOT / "services" / "mini_app_uch.py").read_text(encoding="utf-8")


def test_товар_приводится_к_одному_виду():
    assert crm_promises.wish_item("  Синее  ПЛАТЬЕ   M ") == "синее платье m"
    assert crm_promises.wish_item(None) == ""
    assert len(crm_promises.wish_item("ё" * 200)) == crm_promises.WISH_ITEM_MAX
    # Отпечаток один и тот же, как бы владелец ни написал.
    assert (crm_promises.fingerprint("wish", crm_promises.wish_item("Синее Платье"), None)
            == crm_promises.fingerprint("wish", crm_promises.wish_item("синее   платье"), None))
    # Разбор переписки пользуется той же приводкой, а не своей копией.
    assert "item = wish_item(d.get(\"item\"))" in (
        ROOT / "services" / "crm_promises.py").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_add_wish_не_ругается_на_повтор_и_не_снимает_ожидание():
    calls = {}

    class _Pool:
        async def fetchrow(self, sql, *args):
            calls["sql"], calls["args"] = sql, args
            return {"id": 7, "fresh": True}

    wid, fresh = await crm_promises.add_wish(
        _Pool(), 5, "c0ffee00-0000-0000-0000-000000000000", " Синее  Платье ",
        kind="price", want_price=4500, notify=True)
    assert (wid, fresh) == (7, True)
    assert calls["args"][2] == "синее платье", "товар пишется приведённым"
    # Повтор обновляет строку, а не падает, и просьбу сообщить только включает.
    assert "ON CONFLICT (owner_id, contact_id, fingerprint) DO UPDATE" in calls["sql"]
    assert "notify = crm_wishes.notify OR EXCLUDED.notify" in calls["sql"]


@pytest.mark.asyncio
async def test_мусор_не_пишется():
    class _Pool:
        async def fetchrow(self, sql, *args):   # pragma: no cover - не должен позваться
            raise AssertionError("в базу уходить нечему")

    with pytest.raises(ValueError):
        await crm_promises.add_wish(_Pool(), 5, "c0ffee00-0000-0000-0000-000000000000", " ")
    with pytest.raises(ValueError):
        await crm_promises.add_wish(_Pool(), 5, "c0ffee00-0000-0000-0000-000000000000",
                                    "платье", kind="выдумка")
    with pytest.raises(ValueError):
        await crm_promises.add_wish(_Pool(), 5, "c0ffee00-0000-0000-0000-000000000000",
                                    "платье", want_price=-1)


def test_ввод_есть_в_продукте_и_подпись_не_врёт():
    assert "crmAct('wishAdd')" in CLIENTS and "Записать, что просил" in CLIENTS
    assert "promise, promiseAdd, promiseScan, wish, wishAdd," in CLIENTS
    assert "send('/crm/wishes'" in CLIENTS
    # Спрашиваем ровно то, что нужно строке: товар, причина, цена, сообщать ли.
    assert "Почему не продали?" in CLIENTS and "Сообщить ему, когда появится?" in CLIENTS
    assert "'⚠️ Введите сумму числом'" in CLIENTS
    # Пустой экран желаний называет этот путь, а не отсылает в никуда.
    assert "«Другие действия», «Записать, что просил»" in PROMISES
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text(encoding="utf-8")
    assert "POST /api/miniapp/uch/contacts/{contact_id}/crm/wishes" in snap


def test_ручка_проверяет_и_не_молчит():
    assert 'uch_crm_wish_add' in UCH
    assert '"Контакт не найден", 404' in UCH
    assert 'Напишите, что просил клиент' in UCH
    assert 'log.exception("uch_crm_wish_add uid=%s", uid)' in UCH
