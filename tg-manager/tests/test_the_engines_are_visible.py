"""Моторы платформы видны владельцу: живые процессы по хартбитам.

РАЗРЫВ. `process_heartbeats` пишется с самого начала, а читали таблицу только
сторожа внутри кода — мини-апп не показывал НИ ОДНОГО процесса. Упавший и не
поднявшийся мотор владелец замечал по тишине: операции переставали
выполняться, а экран оставался прежним.

Замыслы 6, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

from services import replica_guard as rg
from tests.miniapp_source import api_function, js_function

ROOT = Path(__file__).resolve().parents[1]


def test_imya_mashiny_na_ekran_ne_uhodit():
    assert rg.short_worker("srv-prod-eu-1:4242:deadbeef") == "4242:deadbeef"
    assert "srv-prod" not in rg.short_worker("srv-prod-eu-1:4242:deadbeef")
    assert rg.short_worker("") == ""
    assert rg.short_worker("odinokiy") == "odinokiy"


def test_dver_zakryta_adminom_i_tolko_na_chtenie():
    src = (ROOT / "services" / "mini_app_admin.py").read_text("utf-8")
    assert 'app.router.add_get("/api/miniapp/admin/processes", admin_processes)' in src
    assert 'add_post("/api/miniapp/admin/processes"' not in src
    fn = api_function("admin_processes")
    assert "not _is_admin(uid)" in fn and "403" in fn
    assert "_rg.processes(pool)" in fn


def test_vyborka_ogranichena_sutkami_i_potolkom():
    src = (ROOT / "services" / "replica_guard.py").read_text("utf-8")
    fn = src.split("async def processes(pool")[1].split("\nasync def ")[0]
    assert "INTERVAL '1 day'" in fn, "весь журнал процессов экрану не нужен"
    assert "LIMIT $2" in fn
    assert "_ALIVE_WINDOW_SEC" in fn, (
        "«живой» обязан считаться тем же окном, что и у сторожей, иначе экран "
        "и сторож будут расходиться")


def test_net_ispolnitelei_nazvano_pryamo():
    js = js_function("loadAdminProcesses")
    assert "Живых исполнителей нет — операции сейчас никто не выполняет" in js


def test_pustoi_zhurnal_ne_vydaetsya_za_poryadok():
    js = js_function("loadAdminProcesses")
    flat = " ".join(js.replace("'\n        + '", "").split())
    assert "Это не «всё хорошо»" in flat, (
        "«ни одного процесса» без объяснения читается как «всё тихо и ладно»")


def test_lishnie_ispolniteli_nazvany_bedoi():
    js = js_function("loadAdminProcesses")
    assert "d.alive_executors > 1 && !d.multi_allowed" in js
    assert "мешать друг другу лимитами" in js


def test_blok_est_na_ekrane_i_zovetsya():
    js = (ROOT / "mini_app" / "screens" / "app_settings.js").read_text("utf-8")
    assert "⚙️ Моторы платформы" in js
    assert "loadAdminProcesses();" in js, "блок без вызова не появится"
    assert "method: 'POST'" not in js_function("loadAdminProcesses"), (
        "перезапуск мотора с экрана не делаем: это не кнопка мини-аппа"
    )
