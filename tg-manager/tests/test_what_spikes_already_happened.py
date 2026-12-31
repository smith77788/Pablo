"""История всплесков накрутки видна, а не только идущий эпизод.

РАЗРЫВ. Экран защиты от накрутки показывал ТОЛЬКО идущий сейчас эпизод:
закончился всплеск — и он исчезал с экрана совсем. А решение «включать ли
защиту» принимается именно по прошлым всплескам: один случайный пик и три пика
за неделю требуют разного.

Замыслы 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

from services import flood_guard as fg
from tests.miniapp_source import api_function, js_function

ROOT = Path(__file__).resolve().parents[1]


def test_rezhim_vo_vremya_vspleska_nazvan():
    """«Пик 120/мин, подозрительных 0» при выключенном наблюдении и при
    включённой защите — два разных исхода."""
    off = fg.episode_words({"mode": "off", "suspected_count": 0})
    block = fg.episode_words({"mode": "block", "suspected_count": 40})
    assert "наблюдение было выключено" in off
    assert "подозрительным ничего не доставалось" in block
    assert "помечено подозрительных: 40" in block
    assert "подозрительных не помечено" in off


def test_neizvestnyi_rezhim_ne_vydaetsya_za_rabotu():
    assert "режим не записан" in fg.episode_words({"mode": "", "suspected_count": 0})


def test_vyborka_po_botu_i_za_period():
    src = (ROOT / "services" / "flood_guard.py").read_text("utf-8")
    fn = src.split("async def episodes(")[1].split("\nasync def ")[0]
    assert "WHERE bot_id = $1" in fn
    assert "make_interval(days => $2)" in fn and "LIMIT $3" in fn
    assert "days = max(1, min(365, int(days)))" in fn


def test_dver_proveryaet_vladelca_bota_i_tolko_chitaet():
    src = (ROOT / "services" / "mini_app_protection.py").read_text("utf-8")
    assert ('app.router.add_get("/api/miniapp/flood/{bot_id}/episodes", fg_episodes)'
            in src)
    assert 'add_post("/api/miniapp/flood/{bot_id}/episodes"' not in src
    fn = api_function("fg_episodes")
    assert "await _fg_owns(uid, bot_id)" in fn, (
        "без проверки владельца по {bot_id} читалась бы чужая история")
    assert '_err("Не найдено", 404)' in fn
    assert "max(1, min(365, int(" in fn


def test_vsplesk_pri_vyklyuchennoi_zashchite_nazvan_pryamo():
    src = (ROOT / "services" / "flood_guard.py").read_text("utf-8")
    fn = src.split("async def episodes(")[1].split("\nasync def ")[0]
    flat = " ".join(fn.replace('"\n                 "', "").split())
    assert "подозрительные остались в аудитории и в статистике" in flat


def test_blok_est_na_ekrane_i_zovetsya():
    js = (ROOT / "mini_app" / "screens" / "flood_guard.js").read_text("utf-8")
    assert "fgLoadEpisodes();" in js, "блок без вызова не появится"
    assert '<div id="fgEpisodes"' in js
    fn = js_function("fgLoadEpisodes")
    assert "UI.segmented(" in fn and "'fgLoadEpisodes'" in fn
    assert "Идёт сейчас" in fn, "идущий эпизод обязан отличаться от прошедших"


def test_pustaya_istoriya_obyasnyaet_sebya():
    fn = js_function("fgLoadEpisodes")
    flat = " ".join(fn.replace("'\n        + '", "").split())
    assert "всплесков не записано" in flat


def test_sboi_chteniya_ne_chitaetsya_kak_tishina():
    fn = js_function("fgLoadEpisodes")
    tail = fn.split("} catch(e) {")[1]
    assert "История всплесков не прочиталась" in tail
