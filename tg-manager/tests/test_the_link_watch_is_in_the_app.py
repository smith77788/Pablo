"""Сторож подключений виден в мини-аппе: что сломано и кто на этом ждёт.

НАХОДКА. Изобретение №30 (связь рвётся тихо: токен бота отозвали, ключ ИИ
кончился, аккаунт в карантине — а продавец отвечает каждому клиенту дежурной
фразой) жило только в команде бота `/links`. В мини-аппе — главном
интерфейсе — владелец видел продажи без единого слова о том, что ответы
клиентам уже не настоящие.

Что стережётся здесь:
  * состояние НЕ считается заново: боты из `bot_health`, аккаунты из
    `infra_memory`, ИИ — по следу в диалогах;
  * настоящая проверка провайдера делается ТОЛЬКО по нажатию: она стоит
    запроса и не должна ходить сама при каждом открытии экрана;
  * поломка показана с её ценой прямо сейчас — сколько клиентов ждут;
  * здоровые связи экран не перечисляет: это шум, а не польза.

Замыслы 3, 6 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_best_answers.py").read_text("utf-8")
LW = (ROOT / "services" / "link_watch.py").read_text("utf-8")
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


def test_ручки_появились_и_подключены() -> None:
    assert '"/api/miniapp/link_watch"' in API
    assert '"/api/miniapp/link_watch/ai/{persona_id}/check"' in API
    assert "setup_link_watch_routes(app, pool)" in WIRE
    assert "api('/api/miniapp/link_watch')" in JS


def test_состояние_берётся_у_своих_источников() -> None:
    """Второго счёта здоровья быть не должно."""
    body = API.split("def setup_link_watch_routes")[1]
    assert "_lw.links(pool, uid)" in body
    assert "SELECT" not in body, "состояние считает link_watch, а не эта ручка"
    assert "bot_health" in LW and "infra_memory" in LW


def test_провайдер_спрашивается_только_по_нажатию() -> None:
    body = API.split("def setup_link_watch_routes")[1]
    get_part = body.split("async def links_check_ai")[0]
    assert "check_ai" not in get_part, (
        "проверка провайдера стоит запроса: при открытии экрана её быть не должно")
    assert "add_post" in body


def test_чужой_продавец_не_проверяется() -> None:
    body = API.split("async def links_check_ai")[1]
    assert "Эта персона не ваша." in body
    assert '"Продавец не найден", 404' in body


def test_поломка_показана_с_её_ценой() -> None:
    assert '"waiting": int(r.get("waiting") or 0)' in API
    js = _js_fn("function spLinksHtml(")
    assert "l.waiting" in js and "ждут" in js


def test_здоровые_связи_не_перечисляются() -> None:
    js = _js_fn("function spLinksHtml(")
    assert "filter(l => !l.ok)" in js
    assert "if (!bad.length) return ''" in js


def test_сбой_сторожа_не_роняет_экран_продаж() -> None:
    assert "api('/api/miniapp/link_watch').catch(() => null)" in JS
    js = _js_fn("function spLinksHtml(")
    assert "data === null" in js


def test_итог_проверки_не_выдаёт_молчание_за_ответ() -> None:
    js = _js_fn("async function spLinkCheckAi(")
    assert "r.ok" in js
    assert "Провайдер не ответил" in js
    assert "дежурные фразы были не из-за него" in js


def test_кнопка_проверки_только_у_связи_с_ии() -> None:
    js = _js_fn("function spLinksHtml(")
    assert "l.fix === 'ai'" in js


def test_ответ_провайдера_отдаётся_как_причина_а_не_как_вывод() -> None:
    body = API.split("async def links_check_ai")[1]
    assert '"error": " ".join(str(res.get("error") or "").split())[:400]' in body
