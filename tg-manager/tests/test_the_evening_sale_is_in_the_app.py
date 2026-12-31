"""Вечерняя распродажа остатков настраивается в мини-аппе, а не только в боте.

НАХОДКА. Изобретение №13 включалось ОДНОЙ кнопкой в меню продавца в боте: час
начала там не спрашивают вовсе (всегда 19:00 по UTC), а ушло ли хоть одно
предложение, владелец не узнавал нигде — журнал `evening_sale_offers` не
читал никто. В мини-аппе — главном интерфейсе — распродажи не было совсем.

Что стережётся здесь:
  * цену назначает владелец: потолок берётся из настроек магазина, и нулевой
    потолок назван прямо, а не прикрыт включённым выключателем;
  * это не рассылка: список получателей отсюда не задаётся;
  * чужой магазин не отличается от «нет» — 404;
  * час проверяется до записи, а запись перечитывается;
  * час хранится по UTC, но владельцу показан и в его зоне.

Замыслы 3, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_evening_sale.py").read_text("utf-8")
ES = (ROOT / "services" / "evening_sale.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "sales_manager.js").read_text("utf-8")


def _js_fn(name: str) -> str:
    i = JS.index(name)
    start = JS.index("{", i)
    depth = 0
    for j in range(start, len(JS)):
        if JS[j] == "{":
            depth += 1
        elif JS[j] == "}":
            depth -= 1
            if depth == 0:
                return JS[i:j + 1]
    raise AssertionError(f"не нашёл конец функции {name}")


def test_marshruty_zaregistrirovany():
    assert 'add_get("/api/miniapp/sales/evening/{persona_id}", evening)' in API
    assert 'add_post("/api/miniapp/sales/evening/{persona_id}", evening_set)' in API
    sales = (ROOT / "services" / "mini_app_sales.py").read_text("utf-8")
    assert "mini_app_evening_sale.setup_routes(app, pool)" in sales
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text("utf-8")
    assert "POST /api/miniapp/sales/evening/{persona_id}" in snap


def test_staryi_vecherniy_itog_ne_zatert():
    """Рядом живёт другой модуль — итог дня. Его маршруты должны остаться."""
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text("utf-8")
    assert "GET /api/miniapp/evening" in snap
    assert "POST /api/miniapp/evening/mute" in snap
    assert (ROOT / "services" / "mini_app_evening.py").exists()


def test_est_dver_v_instrumentah_magazina():
    assert 'onclick="spEvening()"' in JS, "экран без кнопки недостижим"
    assert "async function spEvening(" in JS


def test_chuzhoi_magazin_ne_otlichaetsya_ot_net():
    assert API.count('return _err("Магазин не найден", 404)') == 2
    assert 'WHERE id=$1 AND owner_id=$2' in API, "владелец — в самом запросе"


def test_chas_proveryaetsya_do_zapisi():
    assert 'return _err("Час начала — число от 0 до 23")' in API
    assert "if not 0 <= hour <= _es.LAST_HOUR:" in API


def test_zapis_perechityvaetsya():
    block = API.split("async def evening_set(")[1]
    assert "saved = await _es.rule_of(pool, persona_id)" in block
    assert '"Настройка не сохранилась — попробуйте ещё раз", 503' in block


def test_nulevoi_potolok_nazvan_pryamo():
    assert "Потолок скидки в настройках магазина — 0%" in API
    assert "цену за вас мы не" in API and "придумываем" in API


def test_eto_ne_rassylka_i_poluchateli_otsyuda_ne_zadayutsya():
    assert "Это не рассылка." in API
    for bad in ("waiting_for", "buyer_chat_id", "send_message", "sweep("):
        assert bad not in API, f"отправка и получатели — не дело этой ручки: {bad}"


def test_chas_hranitsya_v_utc_a_pokazan_v_zone_vladeltsa():
    assert '"from_hour_local": await _local_hour(uid, hour)' in API
    fn = _js_fn("function spEveningHtml(")
    assert "по UTC" in fn and "у вас" in fn


def test_schetchik_predlozheniy_skvoz_tovar_i_personu():
    """У журнала нет своего owner_id: владелец проверяется через товар."""
    fn = ES.split("async def stats(")[1].split("\nasync def ")[0]
    assert "JOIN bot_sales_products pr ON pr.id = o.product_id" in fn
    assert "JOIN bot_sales_personas p ON p.id = pr.persona_id" in fn
    assert "p.owner_id=$2" in fn
    for bad in ("INSERT", "UPDATE", "DELETE"):
        assert bad not in fn, "счётчик только читает"


def test_oshibka_daet_povtor():
    fn = _js_fn("async function spEvening(")
    assert "errHtml(" in fn and "spEvening(\\'re\\')" in fn
