"""Шаблон ответа новому человеку можно поправить, а не только стереть.

Шаблон жил «только создать и удалить»: опечатку в тексте на четыре тысячи
знаков владелец правил, стирая шаблон и набирая его заново. Подпись кнопки
бывает своя, а бывает взята из начала текста — после правки текста взятую
берём заново, иначе на кнопке осталась бы первая строка СТАРОГО текста.
Замыслы 2, 8 и 10 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

from services import lead_desk as ld

ROOT = Path(__file__).resolve().parents[1]
SRV = (ROOT / "services" / "lead_desk.py").read_text(encoding="utf-8")
API = (ROOT / "services" / "mini_app_leads.py").read_text(encoding="utf-8")
JS = (ROOT / "mini_app" / "screens" / "lead_desk.js").read_text(encoding="utf-8")


def _body() -> str:
    return SRV[SRV.index("async def update_template"):SRV.index("async def delete_template")]


def test_the_checks_are_the_same_as_when_adding() -> None:
    body = _body()
    assert '"Пустой текст шаблона"' in body
    assert "len(body) > 4000" in body


def test_the_owner_scope_is_in_both_statements() -> None:
    body = _body()
    assert body.count("owner_id = $2") == 2, body
    assert '"Шаблон не найден — возможно, он удалён"' in body


def test_a_derived_title_is_taken_anew() -> None:
    """Подпись, взятая из текста, после правки берётся из нового текста."""
    body = _body()
    assert 'was["title"] == template_title(was["body"])' in body
    assert "template_title(body) if derived" in body
    # Та же подпись, что при добавлении: отдельного правила здесь нет.
    assert ld.template_title("Здравствуйте, чем помочь?") == "Здравствуйте, чем помочь?"
    long_body = "Очень длинное начало текста, которое не влезет в подпись кнопки"
    assert ld.template_title(long_body).endswith("…")
    assert len(ld.template_title(long_body)) <= ld.TEMPLATE_TITLE_MAX


def test_a_custom_title_is_kept() -> None:
    assert ld.template_title("любой текст", "Своя подпись") == "Своя подпись"


def test_the_route_exists() -> None:
    assert 'app.router.add_post("/api/miniapp/leads/templates/{tpl_id}", lead_template_update)' in API
    # Шаблонный маршрут не должен перехватывать литеральный «templates».
    assert API.index('"/api/miniapp/leads/templates"') < API.index('"/api/miniapp/leads/templates/{tpl_id}"')


def test_the_row_offers_the_edit() -> None:
    assert "_ldEditTpl" in JS
    assert 'aria-label="Изменить шаблон"' in JS
    i = JS.index("async function _ldEditTpl")
    body = JS[i:JS.index("async function _ldDelTpl")]
    assert "'/api/miniapp/leads/templates/' + id" in body
    # Пустое и неизменённое запроса не посылают.
    assert "Напишите текст шаблона" in body and "ничего не поменялось" in body
    # Встроенные шаблоны правке не подлежат: кнопка только у своих.
    assert "${t.custom ?" in JS
