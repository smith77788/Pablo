"""Видно, что НЕ встало в отложенные публикации.

РАЗРЫВ. Экран отложенных показывал только будущее: `list_upcoming` выбирал
строки со `status='scheduled' AND slot_at > now()`. Посты, которые Telegram
отказался принять (`status='failed'` с текстом ошибки), и слоты, занятые перед
отправкой и так и не ушедшие (`status='claimed'`), не показывались НИГДЕ. Из
сорока заказанных постов вставало двадцать восемь, а экран говорил «стоит 28» —
и тишина читалась как успех. Действие у владельца есть: повторить постановку
или разобраться с аккаунтом, — но повода он не видел.

Замыслы 2, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

from services import scheduled_fill as sf
from tests.miniapp_source import api_function, js_function

ROOT = Path(__file__).resolve().parents[1]


def test_vyborka_tolko_svoikh_i_za_okno():
    w = sf._PROBLEM_WHERE
    assert "p.owner_id=$1" in w, "чужие посты нас не касаются"
    assert "make_interval(days => $2)" in w, "окно задаёт владелец"
    assert "p.status='failed'" in w and "p.status='claimed'" in w


def test_otmenennye_vladeltsem_bedoi_ne_schitayutsya():
    assert "cancelled" not in sf._PROBLEM_WHERE, (
        "пост, снятый самим владельцем, — не беда, а его решение")


def test_svezhii_zanyatyi_slot_ne_obyavlyaetsya_zavisshim():
    """Слот занимают за секунды до отправки — молодой claimed это норма."""
    assert sf.STUCK_MIN >= 15
    assert f"make_interval(mins => {sf.STUCK_MIN})" in sf._PROBLEM_WHERE


def test_prichina_otkaza_nazvana_slovami():
    assert sf.problem_words({"status": "failed", "error": "CHAT_WRITE_FORBIDDEN"}) == (
        "не поставился: CHAT_WRITE_FORBIDDEN")
    # Пустую причину нельзя выдавать за объяснение.
    assert sf.problem_words({"status": "failed", "error": ""}) == (
        "не поставился, причину Telegram не назвал")
    stuck = sf.problem_words({"status": "claimed"})
    assert "не ушёл в Telegram" in stuck and "оборвалась" in stuck


def test_okno_i_stranitsa_ogranicheny():
    src = (ROOT / "services" / "scheduled_fill.py").read_text("utf-8")
    body = src.split("async def list_problems")[1]
    assert "min(int(days or 7), 365)" in body and "min(int(limit or 20), 200)" in body


def test_ruchka_proveryaet_vvod_i_schitaet_stranitsu():
    fn = api_function("channels_scheduled_problems")
    assert "Неверный идентификатор канала" in fn
    assert "Окно — от 1 до 365 дней" in fn
    assert "_list_limit(request, 20, 200)" in fn and "_list_offset(request)" in fn
    assert "_page_meta(" in fn, "страница без итога — тот же обман, что и раньше"
    assert "Unauthorized" in fn


def test_ekran_pokazyvaet_i_pustotu_chestno():
    fn = js_function("_csProbPaint")
    assert "Что не встало в отложенные" in fn
    assert "Это не «всё вышло»" in fn, (
        "пустой список обязан объяснить, что он значит")
    assert "Отказов: " in fn and "зависших слотов: " in fn
    assert "UI.more(" in fn, "список обязан называть свой настоящий размер"


def test_ekran_imeet_dver_i_zovet_sam():
    scr = (ROOT / "mini_app" / "screens" / "channel_manage.js").read_text("utf-8")
    assert 'id="csProblems"' in scr, "разделу нужно место на экране"
    assert "loadChSchedProblems(ids.length === 1 ? ids[0] : null, 7)" in scr, (
        "раздел, который никто не зовёт, владелец не увидит")
    assert "retryCall('loadChSchedProblems'" in scr, "у ошибки должен быть повтор"


def test_marshrut_zaregistrirovan():
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text("utf-8")
    assert "/api/miniapp/channels/scheduled_problems" in snap
