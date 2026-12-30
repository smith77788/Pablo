"""Отзыв по сделке биржи можно оставить из мини-аппа, а не только из бота.

НАХОДКА. Звёзды и текст отзыва умел ТОЛЬКО бот: кнопки под сообщением о
завершении заказа и `/review` в группе. Владелец, который ведёт биржу в
мини-аппе, видел чужие отзывы и мог их прятать (модерация), а поставить свой
по собственной сделке было негде — он уходил в бота.

ВТОРАЯ НАХОДКА. Право на отзыв (сторона сделки, завершённый заказ, окно в 30
дней, «звёзды один раз») жило только внутри `add_review`, то есть узнать о нём
можно было лишь по отказу на нажатии. Теперь правило одно —
`community_exchange.review_state` — и его читает и экран, и запись.

Замыслы 2, 3 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from tests.miniapp_source import screen_files

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_community_builder.py").read_text("utf-8")
EX = (ROOT / "services" / "community_exchange.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "community_builder.js").read_text("utf-8")

_ORDER = {"id": 7, "buyer_tg": 111, "seller_tg": 222, "status": "completed",
          "completed_at": datetime.now(timezone.utc) - timedelta(days=1)}


def _js_fn(name: str) -> str:
    i = JS.index(name)
    start = JS.index("{", i)
    depth = 0
    for j in range(start, len(JS)):
        if JS[j] == "{":
            depth += 1
        elif JS[j] == "}":
            depth -= 1
            if depth == 0:
                return JS[i:j + 1]
    raise AssertionError(f"не нашёл конец функции {name}")


def test_ручка_отзыва_появилась() -> None:
    assert '"/api/miniapp/cb/community/{cid}/order/{oid}/review"' in API
    assert "cb_order_review" in API


def test_экран_зовёт_именно_её() -> None:
    assert "'/order/' + Number(o.id) + '/review'" in _js_fn(
        "async function _cbOrderReviewSend(")


def test_право_на_отзыв_приходит_с_биржи_а_не_считается_экраном() -> None:
    """Экран, который решает сам, решит иначе, чем проверка на записи."""
    assert "review_state" in API
    assert "st.can_stars" in JS and "st.can_body" in JS
    assert "completed_at" not in JS.split("cbMyReviewHtml")[1][:1500]


def test_участник_сделки_может_оценить_один_раз() -> None:
    from services import community_exchange as ex

    st = ex.review_state(_ORDER, [], 111)
    assert st["role"] == "buyer" and st["can_stars"] and not st["can_body"]
    after = ex.review_state(_ORDER, [{"author_tg": 111, "stars": 5, "body": ""}], 111)
    assert not after["can_stars"], "звёзды ставятся один раз"
    assert after["can_body"], "текст можно дописать позже"
    assert after["stars"] == 5


def test_посторонний_оценить_не_может() -> None:
    from services import community_exchange as ex

    st = ex.review_state(_ORDER, [], 999)
    assert not st["can_stars"] and not st["can_body"]
    assert "участник сделки" in st["reason"]


def test_по_незавершённому_заказу_отзыва_нет() -> None:
    from services import community_exchange as ex

    st = ex.review_state({**_ORDER, "status": "in_progress"}, [], 111)
    assert not st["can_stars"]
    assert "завершённому" in st["reason"]


def test_после_окна_в_30_дней_отзыва_нет() -> None:
    from services import community_exchange as ex

    old = {**_ORDER,
           "completed_at": datetime.now(timezone.utc) - timedelta(days=31)}
    st = ex.review_state(old, [], 111)
    assert not st["can_stars"] and not st["can_body"]
    assert str(ex.REVIEW_WINDOW_DAYS) in st["reason"]


def test_правило_срока_одно_на_запись_и_на_экран() -> None:
    """В `add_review` не должно остаться своей копии условия о сроке."""
    add = EX.split("async def add_review")[1].split("\nasync def")[0]
    assert "make_interval" not in add, "у записи не должно быть своей копии срока"
    assert EX.count("def window_open(") == 1
    assert "window_open(o[\"completed_at\"])" in add


def test_отказ_приходит_по_русски_и_с_кодом_а_не_500() -> None:
    body = API.split("async def cb_order_review")[1].split("async def")[0]
    assert "409" in body
    assert "state[\"reason\"]" in body


def test_сохранение_перечитывается_прежде_чем_сказать_готово() -> None:
    body = API.split("async def cb_order_review")[1].split("async def")[0]
    assert body.count("order_history") == 2, "ответ обязан читать запись заново"
    assert "503" in body


def test_кнопки_нет_там_где_запись_откажет() -> None:
    body = _js_fn("function cbMyReviewHtml(")
    assert "if (!st.role) return ''" in body
    assert "st.reason" in body, "причину отказа нужно показать словами"


def test_необратимость_оценки_названа_до_нажатия() -> None:
    body = _js_fn("async function cbOrderRate(")
    assert "askConfirm(" in body
    assert "один раз" in body


def test_экран_биржи_не_читает_монолит() -> None:
    assert any(p.name == "community_builder.js" for p in screen_files())
