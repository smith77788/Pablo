"""Видно, кто выбыл из флота и почему.

РАЗРЫВ. Журнал выбытия (`account_dropouts`) существовал ради ОДНОГО сообщения
в личку: «аккаунт выбыл». Пропустил сообщение — и потери флота нигде не видны.
А это главный ответ на вопрос, не слишком ли быстро мы гоним аккаунты: десять
выбывших за месяц с одной причиной — это не невезение, это режим работы.

Замыслы 1, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

from services import account_monitor as am
from tests.miniapp_source import api_function, js_function

ROOT = Path(__file__).resolve().parents[1]


def test_imya_beretsya_po_ubyvaniyu_tochnosti():
    assert am.dropout_label({"username": "sintet", "first_name": "Имя"}) == "@sintet"
    assert am.dropout_label({"username": "", "first_name": "Имя"}) == "Имя"
    assert am.dropout_label({"phone": "+70000000000"}) == "+70000000000"
    assert am.dropout_label({"account_id": 77}) == "Аккаунт #77"


def test_prichina_po_russki_a_neznakomyi_kod_kak_est():
    assert am.dropout_reason({"acc_status": "banned"}) == "аккаунт заблокирован Telegram"
    assert am.dropout_reason({"acc_status": "", "status_reason": "своя причина"}) == (
        "своя причина")
    assert "nebyvalyi_kod" in am.dropout_reason({"acc_status": "nebyvalyi_kod"}), (
        "прятать незнакомый код за общим словом значит скрывать, что в базе "
        "лежит что-то неожиданное")
    assert am.dropout_reason({}) == "причина не записана"


def test_vyborka_tolko_svoikh_i_za_period():
    src = (ROOT / "services" / "account_monitor.py").read_text("utf-8")
    sql = src.split("_DROPOUT_LIST_SQL = ")[1].split('"""', 2)[1]
    assert "d.owner_id = $1" in sql
    assert "a.owner_id = d.owner_id" in sql, (
        "джойн к аккаунтам без владельца показал бы чужое имя")
    assert "make_interval(days => $2)" in sql and "LIMIT $3" in sql
    counts = src.split("_DROPOUT_COUNT_SQL = ")[1].split('"""', 2)[1]
    assert "owner_id = $1" in counts, "счёт по причинам тоже только свой"


def test_period_zazhat_na_servise_i_na_dveri():
    src = (ROOT / "services" / "account_monitor.py").read_text("utf-8")
    fn = src.split("async def dropouts(")[1].split("\nasync def ")[0]
    assert "days = max(1, min(365, int(days)))" in fn
    assert "max(1, min(365, int(" in api_function("accounts_dropouts")


def test_dver_zakryta_vladelcem_i_tolko_na_chtenie():
    src = (ROOT / "services" / "mini_app_accounts.py").read_text("utf-8")
    assert ('app.router.add_get("/api/miniapp/accounts/dropouts", accounts_dropouts)'
            in src)
    assert 'add_post("/api/miniapp/accounts/dropouts"' not in src
    fn = api_function("accounts_dropouts")
    assert "not uid" in fn and '_err("Unauthorized", 401)' in fn


def test_ruchnoe_udalenie_ne_vydaetsya_za_vybytie():
    src = (ROOT / "services" / "account_monitor.py").read_text("utf-8")
    fn = src.split("async def dropouts(")[1].split("\nasync def ")[0]
    assert "удалённый вами вручную, выбытием не считается" in fn


def test_ekran_nazyvaet_prichiny_i_schitaet_ikh():
    fn = js_function("loadDropouts")
    assert "⚰️ Кто выбыл из флота" in fn
    assert "d.by_reason" in fn, "разбивка по причинам — это и есть вывод"
    assert "UI.segmented(" in fn and "'loadDropouts'" in fn


def test_pustoi_zhurnal_obyasnyaet_sebya():
    fn = js_function("loadDropouts")
    flat = " ".join(fn.replace("'\n        + '", "").split())
    assert "монитор не записал ни одного выбытия" in flat


def test_sboi_chteniya_ne_chitaetsya_kak_poter_net():
    fn = js_function("loadDropouts")
    tail = fn.split("} catch(e) {")[1]
    assert "Журнал выбытия не прочитался" in tail


def test_blok_est_na_ekrane_i_ne_lezet_v_monolit():
    js = (ROOT / "mini_app" / "screens" / "infra.js").read_text("utf-8")
    assert "loadDropouts();" in js, "блок без вызова не появится"
    assert "box.id = 'ihDropouts'" in js
    assert "ihDropouts" not in (ROOT / "mini_app" / "index.html").read_text("utf-8"), (
        "index.html только худеет — разметка живёт в модуле")
