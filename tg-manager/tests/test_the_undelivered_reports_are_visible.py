"""Задержанные отчёты видны владельцу в ленте уведомлений.

РАЗРЫВ. Очередь недоставленных отчётов (`notification_outbox`) работала молча:
доставленные приходили, окончательно потерянные уходили в счётчик Prometheus, а
ЖДУЩИЕ не были видны нигде. Не получив отчёт об операции, владелец не мог
отличить «ещё летит» от «уже потерян».

Замыслы 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

from services import notify_outbox as nb
from tests.miniapp_source import api_function, js_function

ROOT = Path(__file__).resolve().parents[1]


def test_pustaya_ochered_nichego_ne_govorit():
    assert nb.waiting_words({"waiting": 0}) == "", (
        "«ждёт 0 отчётов» — это шум поверх пустой ленты")


def test_zhdushchie_i_srok_sdachi_nazvany():
    w = nb.waiting_words({"waiting": 3, "oldest_age_s": 7200, "give_up_hours": 24})
    assert "Отчётов ждёт отправки: 3" in w
    assert "2 ч" in w and "24 ч" in w, w


def test_svezhaya_zaderzhka_ne_pugaet_srokom():
    w = nb.waiting_words({"waiting": 1, "oldest_age_s": 60, "give_up_hours": 24})
    assert "попытки прекратятся" not in w, (
        "минутная задержка — это не близкая потеря отчёта")


def test_dver_privyazana_k_vladelcu_i_tolko_na_chtenie():
    src = (ROOT / "services" / "mini_app_notifications.py").read_text("utf-8")
    assert ('app.router.add_get("/api/miniapp/notifications/waiting", feed_waiting)'
            in src)
    assert 'add_post("/api/miniapp/notifications/waiting"' not in src
    fn = api_function("feed_waiting")
    assert "uid = _get_uid(request)" in fn and '_err("Unauthorized", 401)' in fn
    assert "_nb.waiting_for(pool, uid)" in fn


def test_vyborka_tolko_svoikh_otchetov():
    src = (ROOT / "services" / "notify_outbox.py").read_text("utf-8")
    fn = src.split("async def waiting_for(pool, user_id: int)")[1].split("\ndef ")[0]
    assert fn.count("WHERE user_id=$1") == 2, (
        "и счёт, и строки обязаны быть по получателю")
    assert "LIMIT 10" in fn


def test_tekstov_soobshchenii_na_ekran_ne_uhodit():
    """В очереди лежит готовый текст отчёта. На экран уходит тема, время и
    причина отказа — пересказывать содержимое незачем."""
    src = (ROOT / "services" / "notify_outbox.py").read_text("utf-8")
    fn = src.split("async def waiting_for(pool, user_id: int)")[1].split("\ndef ")[0]
    assert '"text"' not in fn and "reply_markup" not in fn
    assert '"last_error"' in fn


def test_banner_est_i_zovetsya():
    js = (ROOT / "mini_app" / "screens" / "notifications_feed.js").read_text("utf-8")
    assert "loadNotificationsWaiting();" in js, "баннер без вызова не появится"
    # Место под баннер создаёт сам экран: index.html только худеет.
    assert '<div id="nfWaiting">' not in (
        ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert "box.id = 'nfWaiting'" in js and "insertBefore(box, chips)" in js, (
        "месту баннера неоткуда взяться")
    fn = js_function("loadNotificationsWaiting")
    assert "if (!d.waiting) { box.innerHTML = ''; return; }" in fn


def test_sboi_chteniya_ocheredi_ne_chitaetsya_kak_vse_dostavleno():
    fn = js_function("loadNotificationsWaiting")
    tail = fn.split("} catch(e) {")[1]
    assert "Это не «всё доставлено»" in tail
