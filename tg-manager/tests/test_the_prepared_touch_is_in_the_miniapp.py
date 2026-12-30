"""Подготовленное второе касание отправляется из мини-аппа.

Изобретение №20 раскладывало карточки только в боте. В мини-аппе — ГЛАВНОМ
интерфейсе (docs/INTENT.md, замысел 3) — готовых касаний не было: деньги,
которые уже назвали себя, владелец видел лишь там, где он не работает
(замыслы 7, 8, 9).

Сторожа на границы подсистемы: текст собирается НА СЕРВЕРЕ (из браузера в
сообщение клиенту не попадает ничего), чужой разговор не читается, второй
раз то же касание не уходит, и «не нужно» выключает навсегда.
"""
from __future__ import annotations

from pathlib import Path

from tests.miniapp_source import api_routes
from tests.miniapp_source import api_source

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "services" / "mini_app_second_touch.py").read_text("utf-8")
SVC = (ROOT / "services" / "second_touch.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "sales_growth.js").read_text("utf-8")


def _fn(src: str, name: str) -> str:
    i = src.index(name)
    start = src.index("\n", i) + 1
    indent = len(src[:i].rsplit("\n", 1)[-1])
    out = []
    for line in src[start:].splitlines():
        if line.strip() and len(line) - len(line.lstrip()) <= indent:
            break
        out.append(line)
    return "\n".join(out)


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


def test_все_ручки_зарегистрированы() -> None:
    routes = api_routes()
    for path in ("/api/miniapp/touches",
                 "/api/miniapp/touch/{did}/send",
                 "/api/miniapp/touch/{did}/off"):
        assert path in routes, path


def test_модуль_подключён_к_приложению() -> None:
    api = api_source()
    assert "mini_app_second_touch.setup_routes(app, pool)" in api
    assert "from services import mini_app_second_touch" in api


def test_список_сужен_владельцем_в_самом_sql() -> None:
    reader = _fn(SVC, "async def due_for(")
    assert "d.owner_id = $1" in reader
    body = _fn(SRC, "async def touches(")
    assert "_st.due_for(pool, uid, limit)" in body


def test_текст_сообщения_собирается_на_сервере() -> None:
    body = _fn(SRC, "async def send(")
    assert "_st.draft(n, question=question" in body
    # Строка из браузера в сообщение клиенту не попадает.
    assert 'body_in.get("body")' not in body
    assert "body=text" in body


def test_чужой_разговор_не_читается() -> None:
    for name in ("async def send(", "async def off("):
        body = _fn(SRC, name)
        assert "_st.dialog_of(pool, did, uid)" in body, name
        assert "404" in body, name


def test_то_же_касание_второй_раз_не_уходит() -> None:
    body = _fn(SRC, "async def send(")
    assert "_st.touches_done(dialog)" in body
    assert "409" in body


def test_выключенные_касания_уважаются() -> None:
    body = _fn(SRC, "async def send(")
    assert "_st.touches_off(dialog)" in body


def test_номер_касания_в_пределах_подсистемы() -> None:
    body = _fn(SRC, "async def send(")
    assert "n > _st.MAX_TOUCHES" in body
    assert "400" in body


def test_без_владельца_ручки_молчат() -> None:
    for name in ("async def touches(", "async def send(", "async def off("):
        assert "Unauthorized" in _fn(SRC, name), name


def test_отправка_спрашивает_и_не_обещает_скидок() -> None:
    body = _js_fn("async function stSend(")
    assert "askConfirm(" in body
    assert "Скидок оно не обещает" in body


def test_не_нужно_предупреждает_что_навсегда() -> None:
    body = _js_fn("async function stOff(")
    assert "askConfirm(" in body
    assert "навсегда" in body


def test_блок_не_живёт_в_странице_первого_открытия() -> None:
    page = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert "stBox" not in page
    assert "stMount()" in _js_fn("async function stLoad(")
    assert "window['stLoad']" in _js_fn("function openSalesGrowth(")
