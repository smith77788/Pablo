"""«Голос клиента в работу» (№21) дошёл до пульта продаж в мини-аппе.

НАХОДКА. Расшифровка, суть и готовый черновик приходили карточкой ТОЛЬКО в
бот. Человек, который ведёт диалоги с пульта в мини-аппе, не получал ничего:
он слушал голосовое и писал ответ заново. Выключатель тоже жил одной кнопкой
в боте (/voice) — узнать в мини-аппе, включено ли это, было негде.

Что стережётся здесь:
  * ручка черновика только ЧИТАЕТ: клиенту отсюда ничего не уходит;
  * отправляет человек той же кнопкой, что и свой текст, — нового пути
    наружу не появилось;
  * чужой диалог черновика не даёт: владелец в самом запросе draft_for;
  * пустая реплика названа прямо, а не выдана за пустой черновик;
  * расход распознавания назван на экране, а не спрятан;
  * выключатель перечитывается после записи.

Замыслы 3, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DESK = (ROOT / "services" / "mini_app_sales_desk.py").read_text("utf-8")
HOME = (ROOT / "services" / "mini_app_sales_home.py").read_text("utf-8")
VW = (ROOT / "services" / "voice_to_work.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "sales_desk.js").read_text("utf-8")
SM = (ROOT / "mini_app" / "screens" / "sales_manager.js").read_text("utf-8")


def _draft_block() -> str:
    return DESK.split("async def desk_draft(request")[1].split("\n    app.router")[0]


def _voice_block() -> str:
    return HOME.split("async def voice(request)")[1].split("\n    app.router")[0]


def test_marshruty_v_snimke():
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text("utf-8")
    assert "GET /api/miniapp/sales/desk/{bot_id}/{chat_id}/draft" in snap
    assert "GET /api/miniapp/sales/voice" in snap
    assert "POST /api/miniapp/sales/voice" in snap


def test_est_dveri():
    assert "_sddraft" in JS and "🎧 Черновик ответа" in JS
    assert 'onclick="spVoice()"' in SM


def test_chernovik_nichego_ne_otpravlyaet():
    block = _draft_block()
    for bad in ("send_draft", "send_message", "INSERT", "UPDATE", "deliver"):
        assert bad not in block, f"ручка черновика только читает: {bad}"
    assert "_vw.draft_for(pool, bot_id, chat_id, uid)" in block


def test_chuzhoi_dialog_chernovika_ne_daet():
    """Владелец стоит в самом запросе сервиса, а не проверкой после чтения."""
    fn = VW.split("async def draft_for(")[1].split("\nasync def ")[0]
    assert "d.owner_id=$3" in fn
    assert "int(owner_id)" in fn


def test_pustaya_replika_nazvana_pryamo():
    block = _draft_block()
    assert "черновик собирать не из чего" in block
    assert 'if not said:' in block


def test_otpravka_idet_staroi_knopkoi():
    """Новый путь наружу не появился: черновик встаёт в поле ответа."""
    # Границы структурные: обработчик черновика целиком, от своего forEach до
    # следующего. Окно «столько-то символов» сломалось бы от первой правки.
    i = JS.index("_sddraft').forEach")
    block = JS[i:].split("s.body.querySelectorAll('._sdtake')")[0]
    assert "box.value = d2.draft" in block
    assert "/reply" not in block, "отправляет человек прежней кнопкой «Отправить»"


def test_vyklyuchatel_perechityvaetsya():
    block = _voice_block()
    assert "await _vw.set_enabled(pool, uid, on)" in block
    assert "if await _vw.enabled(pool, uid) is not on:" in block
    assert "503" in block


def test_rashod_nazvan_na_ekrane():
    block = _voice_block()
    assert "в счёт вашего тарифа" in block
    assert "esc((d && d.cost)" in SM, "расход должен попасть на экран"


def test_oshibka_daet_povtor():
    assert "spVoice(\\'re\\')" in SM
