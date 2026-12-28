"""«Появилось» дотягивается оттуда, где спрос виден.

Рычаг лежал в карточке одного клиента: чтобы написать семерым, ждущим одно и
то же, владельцу пришлось бы открыть семь карточек. Отправка осталась одна
(services/crm_wish_notify) — вкладка желаний зовёт её же, второй копии пути
нет (docs/INTENT.md, пункты 2 и 9).
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROMISES = (ROOT / "mini_app" / "screens" / "promises.js").read_text(encoding="utf-8")
CLIENTS = (ROOT / "mini_app" / "screens" / "crm_clients.js").read_text(encoding="utf-8")


def test_отправка_одна_на_весь_продукт():
    # Вкладка не повторяет ни предпросмотр, ни отправку: зовёт тот же набор.
    assert "crmAct('tell', item)" in PROMISES
    assert "tell: item => wishTell(item, null)" in CLIENTS
    assert "/api/miniapp/uch/crm/wish-notify" not in PROMISES, "второго пути отправки быть не должно"


def test_кнопка_есть_только_там_где_есть_кому_писать():
    # В строке — только если человек сам просил сообщить.
    assert "w.waiting ? ' <button class=\"btn btn-s\" onclick=\"wishesTell(" in PROMISES
    # В группе — только если в ней есть ждущие, и с их числом.
    assert "Number(g.waiting) > 0" in PROMISES
    assert "📣 написать ' + num(g.waiting)" in PROMISES
    # Товар — слово человека: в onclick только через escJs.
    assert PROMISES.count("escJs(String(w.item || ''))") == 1
    assert PROMISES.count("escJs(String(g.item || ''))") == 1


def test_пустая_отправка_не_врёт_владельцу():
    # Раньше любой ноль получателей объяснялся одним «не писали боту».
    assert "Эти клиенты не писали боту" not in CLIENTS
    # Теперь их ещё и называют по именам (см. test_the_unreachable_are_named).
    assert "'Писать нечем: ' + (p.unreachable_who" in CLIENTS
    assert "эти клиенты не писали вашему боту" in CLIENTS
    assert "Сообщить об этом товаре никто не просил" in CLIENTS


def test_список_желаний_обновляется_после_отправки():
    # Отправка закрывает желания; список, из которого звали, должен это показать.
    i = PROMISES.index("async function wishesTell(")
    assert "return loadWishes();" in PROMISES[i:i + 400]
    # Счётчики экрана клиентов из чужого экрана не трогаем.
    assert "if (state) counts();" in CLIENTS
