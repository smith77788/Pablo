"""Дожим по молчавшим: вторая кампания по тем, кто не ответил на первую.

Отчёт честно считал ответивших, но сделать с этим было нечего: список
промолчавших нигде не показывался, и собрать по ним вторую кампанию можно было
только руками. Самая дешёвая продажа — повторное касание того, кто первое
сообщение уже видел, — просто не случалась.
"""
from __future__ import annotations

from pathlib import Path

from services import campaign_followup as cf

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "app_campaigns.js").read_text("utf-8")
DM = (ROOT / "services" / "mini_app_dm.py").read_text("utf-8")


def test_имя_черновика_говорит_что_это_и_по_кому():
    assert cf.name_for("Весенняя рассылка") == "Дожим: Весенняя рассылка"
    # Дожим по дожиму не превращается в «Дожим: Дожим: …».
    assert cf.name_for("Дожим: Весенняя рассылка") == "Дожим: Весенняя рассылка"
    assert cf.name_for("") == "Дожим: рассылка"
    assert cf.name_for(None) == "Дожим: рассылка"
    assert len(cf.name_for("я" * 300)) <= cf.NAME_LIMIT


def test_объяснение_не_врёт_про_неизмеримые_отправки():
    said = cf.note({"silent": 40, "unknown": 12})
    assert "40" in said and "12" in said
    assert "не измерить" in said, "про неизмеримые отправки говорим вслух"
    assert "не уйдёт сам" in said, "владелец должен знать, что это черновик"
    # Молчавших нет — предлагать нечего, и причина разная.
    assert "ответили все" in cf.note({"silent": 0, "unknown": 0})
    assert "не из кого" in cf.note({"silent": 0, "unknown": 5})
    assert cf.note(None) == ""


def test_окно_ответа_общее_со_счётом_ответов():
    from services import campaign_replies as cr
    assert cf.WINDOW_DAYS == cr.WINDOW_DAYS, (
        "«ответившие» и «промолчавшие» в одном отчёте считаются по одному правилу")
    assert f"INTERVAL '{cf.WINDOW_DAYS} days'" in cf._FROM


def test_в_дожим_попадают_только_те_чей_ответ_мы_увидели_бы():
    assert "cov AS (" in cf._FROM and "inbox_messages" in cf._FROM
    assert "AS seen" in cf._FROM
    assert "WHERE q.seen AND NOT q.replied" in cf._LIST_SQL, (
        "отправка с аккаунта без сбора входящих — не «промолчал»")
    assert "c.owner_id = $1" in cf._FROM, "чужую кампанию дожать нельзя"
    assert "l.status = 'sent'" in cf._FROM, "дожимают тех, кому ДОШЛО"


def test_ручка_отвечает_честно_а_не_нулями():
    body = DM[DM.index("async def dm_campaign_followup"):][:2600]
    assert 'return _err("Не найдено", 404)' in body, "чужая кампания — 404"
    assert body.count("503") == 2, "база не ответила — отказ, а не нули"
    assert '"note": _cf.note(st)' in body and '"targets"' in body
    assert "add_get(\"/api/miniapp/dm_campaign/{campaign_id}/followup\"" in DM, (
        "посмотреть, сколько молчит, можно без создания черновика")


def test_вторую_дверь_создания_кампаний_не_завели():
    body = DM[DM.index("async def dm_campaign_followup"):][:2600]
    assert "INSERT INTO dm_campaigns" not in body, (
        "кампанию создаёт одна дверь: tests/test_dm_campaign_single_create_route.py")
    assert "_obus" not in body, "ручка ничего не ставит в очередь операций"
    assert "dm_campaign/{campaign_id}/followup\",\n                        " not in DM, (
        "POST на этот маршрут не регистрируем")


def test_кнопка_стоит_в_отчёте_и_ведёт_через_подтверждение():
    assert "_dmrFollowupHtml(d.replies)" in JS
    fn = JS[JS.index("async function dmrFollowup()"):][:1600]
    assert "askConfirm(" in fn, "создание — после подтверждения"
    assert "d.note" in fn, "в подтверждении стоит объяснение с сервера"
    assert "api('/api/miniapp/dm_campaigns'" in fn, (
        "черновик создаёт та же дверь, что и обычную кампанию")
    assert "target_type: 'import_list'" in fn and "import_list: d.targets" in fn
    assert "openDmCampaigns()" in fn, "черновик видно сразу, с кнопкой запуска"
    assert "errRu(e" in fn, "отказ сервера показываем по-русски"


def test_про_обрезанный_список_говорят_вслух():
    said = cf.note({"silent": cf.MAX_TARGETS + 10, "unknown": 0})
    assert str(cf.MAX_TARGETS) in said and "следующим" in said
    assert str(cf.MAX_TARGETS) not in cf.note({"silent": 3, "unknown": 0})


def test_потолок_дожима_назван_в_обработчике():
    """Потолок списка тот же, о котором говорит note(): виден в ручке, а не
    только в подписи функции (tests/test_a_ceiling_hides_in_a_callees_signature.py)."""
    from tests.miniapp_source import api_function
    body = api_function("dm_campaign_followup")
    assert "_cf.targets(pool, uid, campaign_id, limit=_cf.MAX_TARGETS)" in body
