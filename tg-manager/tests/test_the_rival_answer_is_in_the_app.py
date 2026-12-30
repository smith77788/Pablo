"""«А там дешевле» перестаёт быть тупиком и в мини-аппе.

НАХОДКА. Изобретение №17 (ответ на чужое предложение по своему прайсу и
потолку скидки) работало только в команде бота `/rival`. Владелец, которому
клиент прислал «а там дешевле» прямо в приложении, уходил в бота.

ВТОРАЯ НАХОДКА. Готовая фраза клиенту жила внутри `advice` тремя кусками
HTML. Мини-аппу нужен текст без разметки (его копируют в переписку), и
второй копии этих слов быть не должно — поэтому фраза вынесена в чистую
`reply_line`, а `advice` зовёт её.

Что стережётся здесь:
  * ручка НИЧЕГО не пишет и никому не отправляет;
  * без своего товара и без цены конкурента ответа нет — отказ назван
    словами, а не придуман по случайному товару;
  * потолок скидки владельца соблюдается: ниже границы ответа не бывает.

Замыслы 3 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_best_answers.py").read_text("utf-8")
RO = (ROOT / "services" / "rival_offer.py").read_text("utf-8")
WIRE = (ROOT / "services" / "mini_app_sales.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "sales_manager.js").read_text("utf-8")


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


def test_ручка_появилась_и_подключена() -> None:
    assert '"/api/miniapp/rival_offer"' in API
    assert "mini_app_best_answers.setup_rival_routes(app, pool)" in WIRE
    assert "api('/api/miniapp/rival_offer'" in JS


def test_ручка_ничего_не_пишет() -> None:
    body = API.split("def setup_rival_routes")[1]
    for forbidden in ("INSERT", "UPDATE", "DELETE", "pool.execute"):
        assert forbidden not in body, (
            f"{forbidden}: сравнение предложения — чтение, а не запись")


def test_без_своего_товара_ответа_нет() -> None:
    body = API.split("def setup_rival_routes")[1]
    assert "_ro.match_own(pool, int(persona[\"id\"]), said)" in body
    assert "о каком вашем товаре речь" in body
    assert '"ok": False' in body


def test_без_цены_конкурента_своя_не_подставляется() -> None:
    body = API.split("def setup_rival_routes")[1]
    assert 'v["kind"] == "unknown"' in body
    assert "Цены в присланном не видно" in body


def test_без_менеджера_честный_отказ() -> None:
    body = API.split("def setup_rival_routes")[1]
    assert "Сначала запустите менеджера продаж" in body and "409" in body


def test_фраза_клиенту_одна_на_бота_и_на_приложение() -> None:
    assert "def reply_line(product: dict, rival_cents: int, persona: dict) -> str:" in RO
    advice = RO.split("def advice(")[1].split("\ndef ")[0]
    assert "reply_line(product, rival_cents, persona)" in advice
    assert "не дороже, а забрать можно сегодня" not in advice, (
        "слова живут в reply_line, а не в двух местах")


def test_потолок_скидки_соблюдается() -> None:
    from services import rival_offer as ro

    own, cap = 300000, 10
    assert ro.verdict(own, 350000, cap)["kind"] == "cheaper"
    assert ro.verdict(own, 290000, cap)["kind"] == "match"
    hold = ro.verdict(own, 100000, cap)
    assert hold["kind"] == "hold"
    assert hold["offer_cents"] == hold["floor_cents"] == 270000


def test_фраза_соответствует_вердикту() -> None:
    from services import rival_offer as ro

    product = {"name": "Кроссовки", "price_cents": 300000}
    persona = {"discount_max_percent": 10, "order_rules": "доставим за свой счёт"}
    assert "не дороже" in ro.reply_line(product, 350000, persona)
    assert "как у них" in ro.reply_line(product, 290000, persona)
    assert "не уйдём" in ro.reply_line(product, 100000, persona)
    assert ro.reply_line(product, 0, persona) == "", (
        "без цены конкурента фразы быть не может"
    )


def test_экран_говорит_кто_отправляет() -> None:
    js = _js_fn("function spRivalHtml(")
    assert "бот клиенту ничего не писал" in js
    assert "r.cap_percent" in js and "r.floor_cents" in js


def test_отказ_на_экране_отличается_от_ответа() -> None:
    js = _js_fn("function spRivalHtml(")
    assert "if (!r.ok)" in js
    assert "r.reason" in js


def test_сбой_запроса_предлагает_повтор() -> None:
    js = _js_fn("async function spRivalAsk(")
    assert "errHtml(" in js and "spRivalAsk()" in js
