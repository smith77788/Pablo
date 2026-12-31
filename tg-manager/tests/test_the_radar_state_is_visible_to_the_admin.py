"""Состояние радара Telegram видно админу платформы.

РАЗРЫВ. Сводки радара живут в telegram_radar_posts со своими исходами, и два
из них не видел НИКТО: publish_failed (Telegram отказал — можно повторить) и
publish_unknown (ответа не было — вслепую повторять нельзя). Кнопки решения
уходят админам в бот одним сообщением на черновик; сорвавшуюся публикацию, как
и факт «радар выключен» или «канал не задан», не показывал ни один экран.
Радар мог молчать неделями, и это выглядело как «нечего публиковать».

Замыслы 6, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

import inspect
from pathlib import Path

from services import telegram_radar as radar
from tests.miniapp_source import api_function, js_function

ROOT = Path(__file__).resolve().parents[1]


def test_vse_iskhody_perevedeny():
    """Словарь обязан покрывать ровно те коды, что пишет модуль."""
    src = (ROOT / "services" / "telegram_radar.py").read_text("utf-8")
    for code in ("draft", "pending_approval", "publishing", "published",
                 "rejected", "publish_failed", "publish_unknown", "skipped"):
        assert code in radar.STATUS_RU, f"исход {code} остался кодом"
        assert f"'{code}'" in src or f'"{code}"' in src
    assert all(not v.isascii() for v in radar.STATUS_RU.values())
    assert all(not v.isascii() for v in radar.MODE_RU.values())


def test_neizvestnyi_otvet_nazvan_opasnym():
    assert radar.STATUS_RU["publish_unknown"] == (
        "ответа от Telegram не было — вслепую не повторяем")
    assert radar.STATUS_RU["publish_failed"] == (
        "Telegram отказал — можно опубликовать снова")


def test_vyklyuchennyi_radar_ne_vydaetsya_za_rabotayushchii():
    assert radar.state_words({"enabled": False}) == (
        "радар выключен — сводки не готовятся и не публикуются")


def test_nezadannyi_kanal_nazvan():
    words = radar.state_words({"enabled": True, "mode": "scheduled_auto",
                               "chat_set": False, "needs_attention": 0})
    assert words == ("режим: сама по расписанию; канал не задан — публиковать "
                     "некуда; сорвавшихся публикаций нет")


def test_sorvavshiesya_publikatsii_schitayutsya_vmeste():
    src = inspect.getsource(radar.overview)
    assert 'by_status.get("publish_failed", 0)' in src
    assert 'by_status.get("publish_unknown", 0)' in src
    assert "min(int(days or 30), 365)" in src


def test_kanal_naruzhu_ne_uhodit():
    src = inspect.getsource(radar.overview)
    assert '"chat_set": bool(st.chat)' in src
    assert '"chat": st.chat' not in src, (
        "адрес канала — административная настройка, экрану нужен только факт")


def test_ruchka_tolko_dlya_admina_i_tolko_chtenie():
    fn = api_function("admin_radar")
    assert "Раздел только для владельца платформы" in fn
    assert "_is_admin(uid)" in fn
    assert "Окно — от 1 до 365 дней" in fn
    assert "Не удалось прочитать состояние радара." in fn
    src = (ROOT / "services" / "mini_app_admin.py").read_text("utf-8")
    assert 'add_get("/api/miniapp/admin/radar"' in src
    assert 'add_post("/api/miniapp/admin/radar"' not in src, (
        "публикация сводки идёт через бота с подтверждением, а не кнопкой экрана")


def test_razdel_est_i_ego_zovut():
    scr = (ROOT / "mini_app" / "screens" / "app_settings.js").read_text("utf-8")
    assert "📡 Радар Telegram" in scr and 'id="admRadar"' in scr
    assert "loadAdminRadar();" in scr, "раздел, который никто не зовёт, не виден"
    fn = js_function("loadAdminRadar")
    assert "Это не «радар " in fn, "пустота обязана объяснить, что она значит"
    assert "Ждут решения админов" in fn
    assert "loadAdminRadar()" in fn, "у ошибки должен быть повтор"


def test_marshrut_zaregistrirovan():
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text("utf-8")
    assert "/api/miniapp/admin/radar" in snap
