"""«Забытые деньги» видно в мини-аппе, а не только в боте.

Кто спрашивал о покупке и не получил ответа, жило в `/forgotten` бота —
карточками по одной. В мини-аппе, ГЛАВНОМ интерфейсе (docs/INTENT.md,
замысел 3), самой близкой выручки владельца не было вовсе: ни списка, ни
поиска, ни отправки (замыслы 7, 8, 9).

Сторожа на правила подсистемы: само ничего не уходит, читается только своя
переписка, и причина «не ушло» показывается словами, а не падением.
"""
from __future__ import annotations

from pathlib import Path

from tests.miniapp_source import api_routes
from tests.miniapp_source import api_source

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "services" / "mini_app_forgotten.py").read_text("utf-8")
SVC = (ROOT / "services" / "sales_forgotten.py").read_text("utf-8")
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
    for path in ("/api/miniapp/forgotten",
                 "/api/miniapp/forgotten/scan",
                 "/api/miniapp/forgotten/{lead_id}/send",
                 "/api/miniapp/forgotten/{lead_id}/skip"):
        assert path in routes, path


def test_модуль_подключён_к_приложению() -> None:
    api = api_source()
    assert "mini_app_forgotten.setup_routes(app, pool)" in api
    assert "from services import mini_app_forgotten" in api


def test_список_и_готовый_ответ_считает_подсистема_а_не_экран() -> None:
    body = _fn(SRC, "async def forgotten(")
    assert "_sf.pending(pool, uid)" in body
    assert "_sf.summary(pool, uid)" in body
    reader = _fn(SVC, "async def pending(")
    assert "reply_text(" in reader
    assert "_waiting(pool, owner_id)" in reader


def test_чужой_аккаунт_читать_нельзя() -> None:
    body = _fn(SRC, "async def scan(")
    assert "_sf.accounts(pool, uid)" in body
    assert body.index("mine =") < body.index("_sf.scan_account")
    assert "404" in body


def test_источник_поиска_проверяется() -> None:
    body = _fn(SRC, "async def scan(")
    assert 'src == "vault"' in body
    assert 'src != "account"' in body
    assert "400" in body


def test_причина_не_ушедшего_ответа_не_падение() -> None:
    body = _fn(SRC, "async def send(")
    assert '"sent": False' in body
    assert '"reason": why' in body
    assert '"sent": True' in body


def test_убранный_клиент_отвечает_честно() -> None:
    body = _fn(SRC, "async def skip(")
    assert '"skipped"' in body
    assert "404" in body


def test_без_владельца_ручки_молчат() -> None:
    for name in ("async def forgotten(", "async def scan(",
                 "async def send(", "async def skip("):
        assert "Unauthorized" in _fn(SRC, name), name


def test_отправка_спрашивает_подтверждение_и_шлёт_по_одному() -> None:
    body = _js_fn("async function fmSend(")
    assert "askConfirm(" in body
    assert "/send" in body
    # Ни одного вызова «отправить всем»: экран шлёт по одному клиенту.
    assert "forEach" not in body and "map(" not in body


def test_экран_показывает_причину_а_не_ошибку() -> None:
    body = _js_fn("async function fmSend(")
    assert "r.sent" in body
    assert "r.reason" in body


def test_экран_читает_и_ищет() -> None:
    loader = _js_fn("async function fmLoad(")
    assert "/api/miniapp/forgotten" in loader
    scan = _js_fn("async function fmScan(")
    assert "/api/miniapp/forgotten/scan" in scan
    assert "source" in scan


def test_блок_не_живёт_в_странице_первого_открытия() -> None:
    page = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert "fmBox" not in page
    assert "fmMount()" in _js_fn("async function fmLoad(")
    assert "window['fmLoad']" in _js_fn("function openSalesGrowth(")
