"""Правило автоматизации бота можно изменить, а не только создать и удалить.

РАЗРЫВ. Правило заводилось, включалось, выключалось и удалялось — но не
правилось. Опечатка в приветствии или не то ключевое слово лечились
«удалить и создать заново»: правило теряло свой номер, а при полном
потолке правил владелец сперва оставался без него совсем.

Замыслы 2, 8 и 10 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

from tests.miniapp_source import api_function, js_function

ROOT = Path(__file__).resolve().parents[1]


def test_razbor_polei_toi_zhe_dveryu_chto_i_sozdanie():
    upd = api_function("automation_update")
    cre = api_function("automation_create")
    assert "validate_rule(body, funnel_ids)" in upd and "validate_rule(body, funnel_ids)" in cre, (
        "второй разбор принимал бы не то, что принимает создание")
    assert "SELECT id FROM funnels WHERE bot_id=$1" in upd, (
        "цепочка чужого бота не должна проходить проверку")


def test_chuzhoi_bot_i_chuzhoe_pravilo_ne_menyayutsya():
    upd = api_function("automation_update")
    assert "_BOT_SQL, bot_id, uid" in upd, "бот проверяется по владельцу"
    assert "b.added_by=$3" in upd and "b.deleted_at IS NULL" in upd, (
        "сама запись обязана быть скоуплена владельцем, а не только проверка выше")


def test_propavshee_pravilo_eto_otkaz():
    upd = api_function("automation_update")
    assert "Правило не найдено — возможно, оно удалено" in upd and "404" in upd
    assert "Автоматизация доступна с тарифа" in upd, "правка — тоже редактирование"


def test_ruchka_otvechaet_sokhranennym_pravilom():
    upd = api_function("automation_update")
    assert "RETURNING r.id, r.name, r.trigger_type" in upd
    assert '{"ok": True, "rule": _rule(row)}' in upd
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text("utf-8")
    assert "/api/miniapp/bot/{bot_id}/automation/{rule_id}" in snap


def test_ekran_otkryvaet_pravilo_i_nichego_ne_shlet_do_knopki():
    fn = js_function("botAutoDo")
    i_edit = fn.index("if (kind === 'edit')")
    assert "state.editing = rule.id" in fn and "state.editFill = true" in fn
    # До «Сохранить изменения» режим правки не делает ни одного запроса.
    head = fn[i_edit:fn.index("return;", i_edit)]
    assert "api(" not in head, head
    assert "kind === 'save'" in fn and "Сохраняем изменения…" in fn
    assert "data.rules = (data.rules || []).map(" in fn, (
        "на экране должно остаться то, что вернул сервер")


def test_potolok_pravil_ne_zapirayet_pravku():
    src = (ROOT / "mini_app" / "screens" / "bot_automation.js").read_text("utf-8")
    assert "(rules.length >= data.max_rules && !state.editing)" in src, (
        "при полном потолке «изменить» означало бы «сперва удалить»")
    assert "state.editing ? 'Изменить правило' : 'Новое правило'" in src
    assert "botAutoCancelEdit" in src, "из режима правки должен быть выход"


def test_otmena_pravki_vozvrashchaet_formu_novogo_pravila():
    fn = js_function("botAutoCancelEdit")
    assert "state.editing = 0" in fn and "botAutoRender()" in fn
