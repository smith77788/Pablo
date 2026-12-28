"""Реферальную ссылку самопиара подставляли вопреки выбору владельца.

`self_promo_templates.add_referral` живёт с schema_v101 (DEFAULT TRUE). Бот
его показывает («+ реферальная ссылка добавляется автоматически») и уважает.
Рассылка из мини-аппа (`op_worker._exec_self_promo_blast`) его не читала
вовсе: у любого шаблона без своей ссылки кнопки она подставляла реф-ссылку,
то есть снятый в боте флаг здесь молча переворачивался.

Вторая половина — создание шаблона в мини-аппе: ручка писала
`add_referral=false` (экран этот флаг не спрашивал), хотя и схема, и бот
пишут TRUE. Так в базе копились шаблоны с выключенным флагом, которые ссылку
при этом получали, — поэтому фикс идёт вместе с миграцией
schema_v430, которая приводит такие строки к их же сегодняшнему поведению.

Падает без фикса: в SELECT исполнителя нет `add_referral`, условие
подстановки его не проверяет, галочки на экране нет, а умолчание ручки —
False.
"""
import pathlib
import re

from tests.miniapp_source import js_function, miniapp_html, py_function

_ROOT = pathlib.Path(__file__).resolve().parent.parent
# Исполнители разъехались по services/op_drivers/*.py (самопродвижение — в
# promo.py), а op_worker.py только переэкспортирует имена: читаем оба слоя.
WORKER = "\n".join(
    p.read_text(encoding="utf-8")
    for p in [_ROOT / "services" / "op_worker.py",
              *sorted((_ROOT / "services" / "op_drivers").glob("*.py"))])


def _blast() -> str:
    i = WORKER.index("async def _exec_self_promo_blast(")
    return WORKER[i:WORKER.index("\nasync def ", i + 10)]


def test_the_executor_reads_the_flag():
    body = _blast()
    assert "cta_url, add_referral FROM self_promo_templates" in body, (
        "исполнитель не выбирает флаг — уважать ему нечего"
    )


def test_the_link_is_added_only_when_the_template_asks():
    body = _blast()
    line = next(ln for ln in body.splitlines()
                if "if not cta_url and correct_link" in ln)
    assert 'tpl["add_referral"]' in line, line


def test_a_hardcoded_botmother_link_is_still_corrected():
    """Замена чужой ссылки на свою — исправление, а не подстановка.

    Флаг её не отменяет: шаблон с `t.me/BotMotherBot` из сидов обязан вести на
    бота владельца при любом значении add_referral.
    """
    body = _blast()
    fix = body[body.index("def _fix_link("):]
    assert "BotMotherBot" in fix
    assert "add_referral" not in fix[:fix.index("\n    content = ")]


def test_the_screen_asks_and_sends_the_choice():
    html = miniapp_html()
    i = html.index('id="mo-self-promo"')
    modal = html[i:html.index('<!-- Modal: Account Profile -->', i)]
    assert 'id="spAddRef"' in modal, "галочки реферальной ссылки в модале нет"
    assert "checked" in modal[modal.index('id="spAddRef"'):
                               modal.index(">", modal.index('id="spAddRef"'))], (
        "по умолчанию галочка обязана стоять — так пишут и схема, и бот")
    fn = js_function("submitSelfPromoCreate")
    assert "add_referral" in fn and "spAddRef" in fn
    assert js_function("openSelfPromoCreateModal").count("spAddRef") == 1, (
        "модал переиспользуется — галочку надо возвращать в исходное при открытии")


def test_the_route_defaults_to_true_like_the_schema():
    fn = py_function("services/mini_app_content.py", "self_promo_create")
    assert 'data.get("add_referral", True)' in fn, (
        "умолчание False расходится со схемой (DEFAULT TRUE) и с ботом")


def test_the_migration_keeps_todays_behaviour_for_old_rows():
    sql = (_ROOT / "schema_v579_self_promo_referral_choice.sql").read_text(encoding="utf-8")
    low = " ".join(sql.lower().split())
    assert "update self_promo_templates" in low
    assert "set add_referral = true" in low
    # Только те строки, которые ссылку получают и сегодня.
    assert "cta_url is null" in low
    checks = (_ROOT / "schema_checksums.txt").read_text(encoding="utf-8")
    assert "schema_v579_self_promo_referral_choice.sql" in checks, (
        "миграция не залочена — python deploy/scripts/lock_migrations.py")


def test_the_row_says_whether_the_link_goes():
    """Состояние флага видно в списке, а не только при создании.

    Ручка списка отдавала `add_referral` с самого начала, экран его не читал:
    два шаблона с разным поведением выглядели одинаково, и понять, у какого
    уйдёт реф-ссылка, было нельзя.
    """
    fn = js_function("openSelfPromo")
    assert "r.add_referral" in fn, "строка шаблона молчит о реферальной ссылке"
    assert "Реферальная ссылка" in fn
