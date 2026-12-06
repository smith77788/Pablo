"""В мини-аппе владелец начинал с пустого списка шаблонов.

РАЗРЫВ. `services/preset_templates` — 67 КБ готовых настроек: 26 пресетов на
четыре типа актива (канал, группа, бот, пост). У каждого название, описание,
настраиваемые поля с подстановками `{{KEY}}` и готовый шаблон — у ботов ещё
и команды с приветствием. Дверь была одна, в боте
(`bot/handlers/asset_templates.py`: библиотека, предпросмотр, «клонировать в
мои»).

Мини-апп показывал на экране «Шаблоны» только СВОИ шаблоны владельца.
Библиотеки, из которой их берут, там не было вовсе: человек открывал пустой
список и сочинял описание канала с нуля — при том, что в продукте лежало
двадцать шесть готовых.

ЧТО СТАЛО. `GET /api/miniapp/preset_library` (пресеты по типам, поля
настройки и предпросмотр), `POST /api/miniapp/preset_library/clone` (копия в
свои шаблоны) и экран «📚 Библиотека пресетов» с кнопкой из «Шаблонов».

ПОЧЕМУ ПОДСТАНОВКИ ДЕЛАЕТ СЕРВЕР. `render_template` — единственный источник
правды для `{{KEY}}`, и его докстринг помнит, за что: сырые `{{COMPANY}}`
один раз уже доставались людям. Собери подстановку экран сам — она разъедется
с ботом.

ПОЧЕМУ ПОДСТАВЛЯЮТСЯ ТОЛЬКО ОБЪЯВЛЕННЫЕ ПОЛЯ. Иначе телом запроса можно было
бы подменить любую строку шаблона, а не только то, что пресет объявил
настраиваемым.

ПОЧЕМУ ПРЕДПРОСМОТР РАЗНЫЙ ПО ТИПАМ. У бота главное — команды и приветствие,
у канала — название и описание, у поста — текст. В «универсальной» выжимке у
бота не осталось бы команд, а их и спрашивают в первую очередь.
"""
from __future__ import annotations

import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_routes, miniapp_html  # noqa: E402

HTML = miniapp_html()
API = (ROOT / "services" / "mini_app_broadcast.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "preset_library.js").read_text(encoding="utf-8")
ENGINE = (ROOT / "services" / "preset_templates.py").read_text(encoding="utf-8")


def _handler(name: str) -> str:
    body = API[API.index(f"async def {name}("):]
    cut = body.index("\n    async def ", 10) if "\n    async def " in body[10:] else len(body)
    tail = (body.index("\n    app.router.add_post")
            if "\n    app.router.add_post" in body else len(body))
    return body[:min(cut, tail)]


def test_both_doors_exist():
    routes = api_routes()
    for r in ("/api/miniapp/preset_library", "/api/miniapp/preset_library/clone"):
        assert r in routes, f"нет маршрута {r} — библиотека снова только в боте"


def test_the_preview_is_rendered_and_not_raw():
    body = _handler("preset_library")
    assert "render_template" in body and "default_subs" in body, (
        "предпросмотр показывается сырым шаблоном — на экран уедет "
        "{{COMPANY}}, что людям один раз уже доставалось"
    )


def test_only_declared_fields_can_be_substituted():
    body = _handler("preset_library_clone")
    assert "customize_fields" in body and "allowed" in body, (
        "подставляется что угодно из тела запроса — так можно подменить "
        "любую строку шаблона, а не только объявленное пресетом"
    )
    assert "render_template" in body, "подстановку делает не движок"


def test_an_unknown_preset_is_refused():
    body = _handler("preset_library_clone")
    assert "get_preset_by_key" in body and "404" in body


def test_the_clone_is_scoped_to_the_owner():
    body = _handler("preset_library_clone")
    assert "INSERT INTO asset_templates(owner_id" in body, (
        "копия сохраняется без владельца"
    )


def test_the_preview_is_shaped_by_the_asset_type():
    assert "def _preset_preview(" in API
    prev = API[API.index("def _preset_preview("):]
    prev = prev[:prev.index("\ndef ", 10)] if "\ndef " in prev[10:] else prev
    assert "commands" in prev and "welcome" in prev, (
        "в выжимке бота нет команд и приветствия — а их и спрашивают "
        "в первую очередь"
    )
    assert "_plPreview" in SCREEN and "v.commands" in SCREEN


def test_the_screen_exists_and_is_reachable_from_templates():
    assert 'id="s-presetlib"' in HTML, "экрану библиотеки негде показаться"
    assert "openPresetLibrary()" in HTML, (
        "из «Шаблонов» в библиотеку не попасть — экран был бы недостижим"
    )
    assert 'id="plList"' in HTML and 'id="plTypes"' in HTML


def test_the_engine_still_holds_presets_for_every_type():
    for atype in ("channel", "group", "bot", "post"):
        assert f'"{atype}": [' in ENGINE, (
            f"тип актива «{atype}» исчез из движка — вкладка библиотеки "
            "опустеет молча"
        )
    assert "def render_template(" in ENGINE and "def default_subs(" in ENGINE
