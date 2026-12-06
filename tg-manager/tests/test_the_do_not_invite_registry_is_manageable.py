"""Реестр «не приглашать» нельзя было ни увидеть, ни разобрать из мини-аппа.

РАЗРЫВ. `invite_target_log` дедупит инвайты только внутри ОДНОЙ группы:
человек, явно попросивший больше не писать, снова получал приглашение в
следующей кампании. Против этого в продукте есть глобальный реестр
`services/contact_opt_out` — он исключает цель из ВСЕХ будущих кампаний.

Управлять им можно было только из бота (`bot/handlers/mass_inviter.py`:
меню реестра, добавление построчно, снятие). В мини-аппе отказ ставился
поштучно из карточки контакта, а увидеть весь реестр, добавить несколько
целей разом или СНЯТЬ отказ было нельзя вообще. То есть ошибочный отказ
исправлялся только через бота.

ЧТО СТАЛО. Три двери (`/api/miniapp/invite/optout`, `.../add`,
`.../remove`) и раскрывающийся блок на экране инвайта: список со страницами,
добавление построчно с причиной и снятие по подтверждению.

ПОЧЕМУ НЕРАСПОЗНАННЫЕ СТРОКИ ВОЗВРАЩАЮТСЯ. `normalize_target` отдаёт None
на «@ник с точкой» или телефон с опечаткой. Проглоти такую строку молча — и
человек уверен, что отказ стоит, а цель попадёт в следующую кампанию.

ПОЧЕМУ СНЯТИЕ НЕСУЩЕСТВУЮЩЕЙ ЦЕЛИ — 404. Молчаливое «ок» на «такого в
реестре нет» оставляет человека в уверенности, что отказ снят.

ПОЧЕМУ У СПИСКА ДОБАВЛЕН ВТОРОЙ КЛЮЧ СОРТИРОВКИ. По одной `created_at` две
записи, добавленные одним запросом, могли бы оказаться на двух страницах
разом или не попасть ни на одну.
"""
from __future__ import annotations

import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_routes, miniapp_html  # noqa: E402

HTML = miniapp_html()
API = (ROOT / "services" / "mini_app_invite.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "invite.js").read_text(encoding="utf-8")
ENGINE = (ROOT / "services" / "contact_opt_out.py").read_text(encoding="utf-8")


def _handler(name: str) -> str:
    body = API[API.index(f"async def {name}("):]
    cut = body.index("\n    async def ", 10) if "\n    async def " in body[10:] else len(body)
    tail = (body.index("\n    app.router.add_get")
            if "\n    app.router.add_get" in body else len(body))
    return body[:min(cut, tail)]


def test_all_three_doors_exist():
    routes = api_routes()
    for r in ("/api/miniapp/invite/optout", "/api/miniapp/invite/optout/add",
              "/api/miniapp/invite/optout/remove"):
        assert r in routes, f"нет маршрута {r} — реестром снова правят только из бота"


def test_the_list_is_paged_and_ordered_uniquely():
    body = _handler("invite_optout_list")
    assert "_page_meta" in body and "_list_offset" in body, "реестр отдаётся без страниц"
    assert "count_for_owner" in body, "нет общего числа — подпись «показаны N из M» нечем собрать"
    assert "ORDER BY created_at DESC, target" in ENGINE, (
        "у страницы реестра один ключ сортировки: записи одного запроса "
        "могут попасть на две страницы разом или ни на одну"
    )


def test_unrecognised_targets_are_named_and_not_swallowed():
    body = _handler("invite_optout_add")
    assert '"bad"' in body, (
        "нераспознанные строки не возвращаются — человек будет уверен, что "
        "отказ стоит, а цель попадёт в следующую кампанию"
    )
    assert "(added if t else bad)" in body
    assert "d.bad_count" in SCREEN, "экран не говорит о нераспознанных строках"


def test_removing_what_is_not_there_is_not_a_silent_ok():
    body = _handler("invite_optout_remove")
    assert "404" in body, (
        "снятие несуществующей цели отвечает «ок» — человек решит, что "
        "отказ снят"
    )


def test_removing_asks_first():
    body = SCREEN[SCREEN.index("async function removeInviteOptout("):]
    assert "askConfirm(" in body, (
        "снятие отказа не спрашивает подтверждения, а цель после него снова "
        "попадёт в кампании"
    )


def test_the_registry_has_a_place_on_the_invite_screen():
    inv = HTML[HTML.index('id="s-massinvite"'):]
    inv = inv[:inv.index('id="s-invacc"')]
    for el in ('id="invOptoutList"', 'id="invOptoutInput"', 'id="invOptoutCnt"'):
        assert el in inv, f"нет {el} — реестру негде показаться"
    assert "не приглашать" in inv
    # Раскрывашка зовёт именованную открывашку (invOptoutOpen — этого требует
    # tests/test_no_dead_onclick_handlers), а та уже грузит список.
    import os as _os
    _js = open(_os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),
                             "mini_app", "screens", "invite.js"), encoding="utf-8").read()
    _opener = _js[_js.index("function invOptoutOpen("):]
    _opener = _opener[:_opener.index("\n}\n")]
    assert "loadInviteOptout" in inv or (
        "invOptoutOpen()" in inv and "loadInviteOptout" in _opener), (
        "список не грузится при раскрытии блока")
