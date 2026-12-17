"""Дверь принимала стиль аватаров, а экран его никогда не отправлял.

РАЗРЫВ. `services/avatar_factory` рисует аватары создаваемым каналам,
группам и ботам в пяти стилях — у каждого свой набор фонов и рамок, и
`variant_space` считает, сколько разных аватаров стиль вообще даёт.
Однообразие аватаров — ровно то, ради чего модуль написан. В боте
(`bot/handlers/global_presence.py`) стиль выбирают из меню и смотрят
контактный лист из двенадцати примеров ДО запуска.

`POST /api/miniapp/global_presence` читал `body["avatar_style"]` с самого
начала. Экран его не отправлял НИКОГДА: мини-апп создавал все объекты
стилем по умолчанию, выбрать другой было нельзя, а увидеть, что получится,
негде. Это не «нет функции» — это функция, до которой не доходил провод.

ЧТО СТАЛО. `GET /api/miniapp/presence/avatar_styles` (подписи и число
вариантов — от движка), `GET /api/miniapp/presence/avatar_preview` (лист из
двенадцати примеров), выбор стиля в форме создания и превью под ним; стиль
уходит в payload.

ПОЧЕМУ PNG ВНУТРИ JSON. Двери мини-аппа требуют initData, а тег `<img>` его
не пошлёт: картинка по прямой ссылке получила бы 401. Data-URI в JSON — тот
же приём, что у QR входа в аккаунт.

ПОЧЕМУ ДВЕНАДЦАТЬ ПРИМЕРОВ, А НЕ ОДИН. Разнообразие видно только на
нескольких; один пример ничего не говорит о стиле.

ПОЧЕМУ ОТСУТСТВИЕ ШРИФТОВ НАЗВАНО ВСЛУХ. Без шрифтов аватары рисуются без
надписей. Это не поломка, но молча показанные пустые плашки прочитаются
именно как поломка.
"""
from __future__ import annotations

import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_routes, miniapp_source  # noqa: E402

HTML = miniapp_source()
API = (ROOT / "services" / "mini_app_presence.py").read_text(encoding="utf-8")
ENGINE = (ROOT / "services" / "avatar_factory.py").read_text(encoding="utf-8")


def _handler(name: str) -> str:
    body = API[API.index(f"async def {name}("):]
    cut = body.index("\n    async def ", 10) if "\n    async def " in body[10:] else len(body)
    tail = (body.index("\n    app.router.add_get")
            if "\n    app.router.add_get" in body else len(body))
    return body[:min(cut, tail)]


def test_both_doors_exist():
    routes = api_routes()
    for r in ("/api/miniapp/presence/avatar_styles",
              "/api/miniapp/presence/avatar_preview"):
        assert r in routes, f"нет маршрута {r}"


def test_the_labels_and_variant_counts_come_from_the_engine():
    body = _handler("presence_avatar_styles")
    assert "AVATAR_STYLES" in body and "variant_space" in body, (
        "подписи и число вариантов собираются не движком — на новом стиле "
        "бот и мини-апп скажут разное"
    )
    assert "fonts_available" in body, (
        "про отсутствие шрифтов не сказано: пустые плашки прочитаются как поломка"
    )


def test_an_unknown_style_is_refused():
    body = _handler("presence_avatar_preview")
    assert "not in _af.AVATAR_STYLES" in body, "неизвестный стиль не отвергается"
    assert "400" in body


def test_the_preview_shows_twelve_examples_not_one():
    body = _handler("presence_avatar_preview")
    assert "range(12)" in body, (
        "примеров меньше дюжины — разнообразие видно только на нескольких"
    )


def test_the_png_travels_inside_json_because_img_cannot_authenticate():
    body = _handler("presence_avatar_preview")
    assert "data:image/png;base64" in body, (
        "PNG отдаётся телом ответа: тег img не пошлёт initData и получит 401"
    )
    assert 'content_type="image/png"' not in body


def test_the_same_choice_gives_the_same_sheet():
    body = _handler("presence_avatar_preview")
    assert "int(uid)" in body, (
        "зерна примеров случайные — «пересчитать» подсунет другую картинку "
        "при том же выборе"
    )


def test_the_screen_sends_the_style_and_shows_the_preview():
    assert 'id="gpAvatarStyle"' in HTML and 'id="gpAvatarPreview"' in HTML, (
        "выбору стиля негде показаться"
    )
    # Payload'ов на экране много: нужен ИМЕННО тот, что уходит в присутствие.
    guard = (ROOT / "mini_app" / "factory_confirm.js").read_text(encoding="utf-8")
    payload = guard[guard.index("    name_pattern: namePattern,"):]
    payload = payload[:payload.index("\n  };")]
    assert "avatar_style:" in payload, (
        "стиль не уходит в payload — провод снова не доходит до двери"
    )
    assert "gpAvatarStylesLoad();" in HTML, "список стилей не грузится при открытии формы"


def test_the_engine_still_names_its_styles_in_russian():
    block = ENGINE[ENGINE.index("AVATAR_STYLES: dict[str, dict] = {"):]
    block = block[:block.index("\nDEFAULT_STYLE")]
    import re
    labels = re.findall(r'"label":\s*"([^"]+)"', block)
    assert len(labels) >= 5, "стилей стало меньше пяти — мерку править, не код"
    for lbl in labels:
        assert re.search(r"[А-Яа-яЁё]", lbl), (
            f"подпись стиля «{lbl}» без русских букв — экран покажет её как есть"
        )
