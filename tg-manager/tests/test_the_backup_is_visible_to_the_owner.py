"""Состояние копии базы видно владельцу платформы.

РАЗРЫВ (P0, целостность данных). Единственным следом бэкапа была строка
`platform_settings('db_backup_last_ok')`, и читал её только сам планировщик.
Три разные беды выглядели одинаково — никак: бэкапы выключены; бэкапы включены,
но слать их некуда; бэкапы идут, но последний успех был позавчера. Пока не
видно ни одной, владелец считает, что копия есть.

Замыслы 6, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

from services import db_backup as bk
from tests.miniapp_source import api_function, js_function

ROOT = Path(__file__).resolve().parents[1]


class _Pool:
    def __init__(self, value=None, boom: Exception | None = None):
        self._value, self._boom = value, boom

    async def fetchval(self, *a, **k):
        if self._boom:
            raise self._boom
        return self._value


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_tri_bedy_nazvany_po_raznomu():
    base = {"enabled": True, "destination": True, "age_hours": 1, "overdue": False}
    assert "выключены" in bk.health_words({**base, "enabled": False})
    assert "некуда" in bk.health_words({**base, "destination": False})
    assert "дольше срока" in bk.health_words({**base, "age_hours": 40, "overdue": True})
    assert "Отметки об успешном бэкапе нет" in bk.health_words(
        {**base, "age_hours": None})
    ok = bk.health_words(base)
    assert "1 ч назад" in ok and "дольше" not in ok


def test_svezhaya_otmetka_ne_schitaetsya_prosrochennoi():
    h = _run(bk.health(_Pool(datetime.now(timezone.utc) - timedelta(hours=1))))
    assert h["overdue"] is False and h["age_hours"] is not None
    assert h["age_hours"] < 2


def test_staraya_otmetka_schitaetsya_prosrochennoi():
    old = datetime.now(timezone.utc) - timedelta(hours=100)
    h = _run(bk.health(_Pool(old)))
    assert h["overdue"] is True, h
    # Строка называет САМУЮ раннюю беду: если слать некуда, возраст последнего
    # успеха — уже следствие, а не причина.
    assert "дольше срока" in bk.health_words({**h, "destination": True})


def test_nechitaemaya_otmetka_ne_vydaetsya_za_otsutstvie_kopii():
    h = _run(bk.health(_Pool(boom=RuntimeError("нет связи с базой"))))
    assert h["mark_error"], "причина обязана дойти до экрана"
    assert h["overdue"] is False, "не прочитали — не значит «просрочено»"
    js = js_function("loadAdminBackup")
    assert "Это не «копии нет» — мы не" in js


def test_sekretov_v_otvete_net():
    """Адрес назначения и ключи на экран не уходят: только «задано/не задано»."""
    h = _run(bk.health(_Pool(None)))
    assert set(h) == {"enabled", "destination", "encrypted", "interval_hours",
                      "last_ok", "age_hours", "overdue", "excluded_tables",
                      "mark_error", "words"}
    assert h["destination"] in (True, False)
    src = (ROOT / "services" / "db_backup.py").read_text("utf-8")
    fn = src.split("async def health(pool)")[1].split("\ndef _cli(")[0]
    assert "backup_chat_id() is not None" in fn, (
        "идентификатор чата бэкапов — секрет, на экран уходит только факт")
    assert "DB_BACKUP_KEY" not in fn


def test_dver_zakryta_adminom_i_tolko_na_chtenie():
    src = (ROOT / "services" / "mini_app_admin.py").read_text("utf-8")
    assert 'app.router.add_get("/api/miniapp/admin/backup", admin_backup)' in src
    assert 'add_post("/api/miniapp/admin/backup"' not in src, (
        "дамп всей базы — не кнопка экрана")
    fn = api_function("admin_backup")
    assert "not _is_admin(uid)" in fn and "403" in fn


def test_ekran_pokazyvaet_sostoyanie_i_ne_obeshchaet_knopku():
    js = (ROOT / "mini_app" / "screens" / "app_settings.js").read_text("utf-8")
    assert "loadAdminBackup();" in js, "блок без вызова не появится"
    assert "🗄 Копия базы" in js
    fn = js_function("loadAdminBackup")
    assert "d.words" in fn and "d.overdue" in fn
    assert "кнопки на экране у него нет" in fn, (
        "обещать кнопку, которой нет, нельзя — это ложь экрана")
    assert "method: 'POST'" not in fn
