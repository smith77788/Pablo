"""Незакрытый спрос сети виден владельцу в мини-аппе.

РАЗРЫВ. `services/demand_map.py` каждый день слышал запросы, под которые
товара не нашлось ни у кого, и отдавал их ОДНОЙ суточной сводкой в бот —
только продавцам первых трёх недель. Владельцу на четвёртой неделе эти слова
не показывались нигде, хотя это самый прямой ответ на вопрос «что закупить».

Замыслы 3, 8 и 9 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

from services import demand_map as dm
from tests.miniapp_source import api_function, js_function

ROOT = Path(__file__).resolve().parents[1]


def test_est_i_net_u_vas_eto_raznye_vyvody():
    rows = [{"word": "чехол", "asks": 5}, {"word": "зарядка", "asks": 3}]
    out = dm.mark_have(rows, ["Чехол силиконовый", "Кабель USB-C"])
    assert [r["have"] for r in out] == [True, False], out
    assert out[0]["asks"] == 5, "исходные поля не теряются"


def test_pustoi_prais_ne_delaet_vsekh_slov_nashimi():
    assert [r["have"] for r in dm.mark_have([{"word": "чехол"}], [])] == [False]
    assert [r["have"] for r in dm.mark_have([{"word": "чехол"}], ["   "])] == [False]


def test_slovo_sovpadaet_v_obe_storony():
    """«чехол» в прайсе и «чехол на айфон» в запросе — это одно и то же: иначе
    владелец закупал бы то, что у него уже лежит."""
    out = dm.mark_have([{"word": "чехол на айфон"}], ["Чехол"])
    assert out[0]["have"] is True


def test_dver_est_i_tolko_na_chtenie():
    src = (ROOT / "services" / "mini_app_sales_home.py").read_text("utf-8")
    assert 'app.router.add_get("/api/miniapp/sales/demand", demand)' in src
    assert 'add_post("/api/miniapp/sales/demand"' not in src


def test_ruchka_privyazana_k_vladelcu_i_ogranichivaet_period():
    fn = api_function("demand")
    assert "uid = _get_uid(request)" in fn and 'return _err("Unauthorized", 401)' in fn
    assert "max(1, min(90, int(" in fn, (
        "период из запроса без границ — это запрос на всю таблицу")
    assert "_dm.for_owner(pool, uid, days=days)" in fn


def test_vyborka_vladelca_ne_utekaet_v_chuzhoi_prais():
    src = (ROOT / "services" / "demand_map.py").read_text("utf-8")
    fn = src.split("async def for_owner(")[1].split("\ndef ")[0]
    assert fn.count("owner_id=$1") == 3, (
        "прайс, показ в поиске и скрытые товары читаются только по владельцу")
    assert "LIMIT 500" in fn


def test_ekran_otdelyaet_zakupit_ot_vas_ne_nashli():
    fn = js_function("spDemandHtml")
    assert "у вас такое есть — значит, вас не нашли" in fn
    assert "у вас такого нет" in fn
    assert "d.in_search === false" in fn, (
        "выключенный показ в поиске — настоящая причина, по которой не нашли")


def test_pustota_ne_vydaetsya_za_otsutstvie_sprosa():
    fn = js_function("spDemandHtml")
    tail = fn.split("if (!rows.length)")[1].split("const have")[0]
    assert "Это не значит, что спроса нет" in tail


def test_ekran_dostizhim_s_pulta_prodazh():
    js = (ROOT / "mini_app" / "screens" / "sales_manager.js").read_text("utf-8")
    assert 'onclick="spDemand()"' in js, "экран без кнопки недостижим"
    assert js_function("spDemand"), "кнопка зовёт функцию, которой нет"
    assert "_spScreen('s-demand'" in js_function("spDemand")


def test_period_perechityvaetsya_s_servera():
    fn = js_function("spDemandDays")
    assert "window._SPD_DAYS" in fn and "spDemand('re')" in fn, (
        "смена периода обязана перечитывать данные, а не фильтровать показанное")
