"""«Настройка словами» дошла до мини-аппа, и правило можно убрать по одному.

НАХОДКА. Изобретение №27 (правило фразой: «заказы из Киева — Оле, крупные —
мне») работало ТОЛЬКО в скрытой команде бота `/rules`. В меню её нет, в
мини-аппе не было ничего: владелец, который ведёт продажи в приложении, не
мог ни увидеть свои правила, ни добавить новое. Мини-апп — главный
интерфейс (замысел 3).

ВТОРАЯ НАХОДКА. Убрать одно правило было нельзя НИГДЕ: в сервисе
существовал только `forget` — «стереть все». Владелец с девятью рабочими
правилами и одним мешающим мог лишь удалить всё и набрать заново.

Замыслы 3, 8 и 10 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_word_rules.py").read_text("utf-8")
WR = (ROOT / "services" / "word_rules.py").read_text("utf-8")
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


def test_ручки_правил_появились_и_подключены() -> None:
    for route in ('"/api/miniapp/word_rules"',
                  '"/api/miniapp/word_rules/{index}"'):
        assert route in API
    assert "mini_app_word_rules.setup_routes(app, pool)" in WIRE


def test_экран_продаж_их_зовёт() -> None:
    assert "api('/api/miniapp/word_rules')" in JS
    assert "'/api/miniapp/word_rules/' + Number(index)" in JS


def test_одно_правило_теперь_убирается() -> None:
    assert "async def remove(pool, owner_id: int, index: int)" in WR
    body = WR.split("async def remove")[1].split("\nasync def")[0]
    assert "index >= len(rules)" in body, "номер вне списка — не удаление"
    assert "return None" in body


def test_непонятое_не_выдаётся_за_сохранённое() -> None:
    body = API.split("async def rules_add")[1].split("\n    async def")[0]
    assert '"ok": False' in body
    assert '"skipped"' in body
    js = _js_fn("async function spRuleAdd(")
    assert "if (!r.ok)" in js, "экран обязан показать, что не разобрано"


def test_предел_правил_назван_числом_а_не_отказом_молча() -> None:
    body = API.split("async def rules_add")[1].split("\n    async def")[0]
    assert "_wr.MAX_RULES" in body and "409" in body
    js = _js_fn("function spRulesHtml(")
    assert "data.max_rules" in js


def test_правило_показывает_чем_оно_подтверждено() -> None:
    """«Поймало бы N из M прошлых заказов» — то же мерило, что при добавлении."""
    assert "_wr.check(pool, uid, r)" in API
    js = _js_fn("function spRulesHtml(")
    assert "поймало бы" in js


def test_сбой_правил_не_роняет_экран_продаж() -> None:
    assert "api('/api/miniapp/word_rules').catch(() => null)" in JS
    js = _js_fn("function spRulesHtml(")
    assert "data === null" in js
    assert "не прочитались" in js


def test_пустой_список_объясняет_что_написать() -> None:
    js = _js_fn("function spRulesHtml(")
    assert "Правил нет" in js
    assert "из Киева" in js, "пример фразы — часть подсказки"


def test_удаление_спрашивает_подтверждение() -> None:
    js = _js_fn("async function spRuleDel(")
    assert "askConfirm(" in js
    assert "Остальные останутся на месте" in js


def test_чужих_правил_не_видно() -> None:
    """Все четыре чтения и записи идут по uid из запроса, а не по номеру."""
    for call in ("_wr.load(pool, uid)", "_wr.add(pool, uid, text)",
                 "_wr.remove(pool, uid, index)"):
        assert call in API


def test_пустая_фраза_отвергается_до_разбора() -> None:
    body = API.split("async def rules_add")[1].split("\n    async def")[0]
    assert '"Напишите правило словами", 400' in body
    assert "500 знаков" in body
