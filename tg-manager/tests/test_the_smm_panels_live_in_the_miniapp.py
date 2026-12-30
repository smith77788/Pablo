"""SMM-панели можно завести прямо в мини-аппе, и подсказка больше не врёт.

Форма заказа продвижения ТРЕБУЕТ активную панель и сама писала: «её
добавляют в боте командой /promo». Добавить, включить, проверить или убрать
панель в главном интерфейсе (docs/INTENT.md, замысел 3) было нельзя — тупик
посреди собственного экрана (замысел 8).

API-ключ панели — секрет: шифруется при записи и НИКОГДА не возвращается
наружу, даже маскированным.

Попутно исправлены восемь моих же вызовов `askConfirm(заголовок, пояснение)`:
у этой функции один аргумент, и всё пояснение просто пропадало — владелец
видел голый вопрос без слов о последствиях.
"""
from __future__ import annotations

from pathlib import Path

from tests.miniapp_source import api_routes
from tests.miniapp_source import api_source
from tests.miniapp_source import miniapp_html
from tests.miniapp_source import screen_files

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "services" / "mini_app_smm.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "app_complaints_audience.js").read_text("utf-8")


def _fn(src: str, name: str) -> str:
    i = src.index(name)
    indent = len(src[:i].rsplit("\n", 1)[-1])
    lines = src[i:].splitlines()
    head = 0
    for n, line in enumerate(lines):
        if line.rstrip().endswith(":") and (
                n == 0 or len(line) - len(line.lstrip()) == indent):
            head = n
            break
    out = []
    for line in lines[head + 1:]:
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


def test_маршруты_панелей_зарегистрированы() -> None:
    routes = api_routes()
    for path in ("/api/miniapp/smm/panels", "/api/miniapp/smm/panel",
                 "/api/miniapp/smm/panel/{pid}/toggle",
                 "/api/miniapp/smm/panel/{pid}/check",
                 "/api/miniapp/smm/panel/{pid}"):
        assert path in routes


def test_модуль_подключён_к_приложению() -> None:
    api = api_source()
    assert "from services import mini_app_smm" in api
    assert "mini_app_smm.setup_routes(app, pool)" in api


def test_ключ_панели_наружу_не_уходит() -> None:
    body = _fn(SRC, "def _out(")
    assert "api_key" not in body
    # И в самом модуле ключ только пишется, зашифрованным.
    assert "encrypt_token(api_key)" in SRC
    assert '"api_key_enc"' not in _fn(SRC, "async def panels(")


def test_адрес_панели_проверяется_до_записи() -> None:
    body = _fn(SRC, "async def panel_add(")
    assert 'api_url.startswith("https://")' in body
    i_check = body.index('startswith("https://")')
    i_write = body.index("INSERT INTO smm_panels")
    assert i_check < i_write


def test_панель_заводится_только_своему_владельцу() -> None:
    body = _fn(SRC, "async def panel_add(")
    assert "INSERT INTO smm_panels(owner_id" in body
    mine = _fn(SRC, "async def _mine(")
    assert "WHERE id=$1 AND owner_id=$2" in mine
    assert "Панель не найдена" in mine


def test_переключение_перечитывается_из_базы() -> None:
    body = _fn(SRC, "async def panel_toggle(")
    assert "SELECT is_active FROM smm_panels" in body
    assert "База не подтвердила новое состояние панели" in body
    assert "503" in body


def test_проверка_баланса_не_выдаёт_молчание_за_успех() -> None:
    body = _fn(SRC, "async def panel_check(")
    assert '"balance" not in data' in body
    assert '"ok": False' in body
    assert "Проверьте адрес и ключ" in body


def test_ответ_панели_это_данные_а_не_текст_для_показа() -> None:
    body = _fn(SRC, "async def panel_check(")
    assert "[:120]" in body
    assert "похож на число" in SRC


def test_занятую_заказом_панель_не_удалить() -> None:
    body = _fn(SRC, "async def panel_delete(")
    assert "FROM promo_orders WHERE owner_id=$1" in body
    assert "409" in body
    assert body.index("FROM promo_orders") < body.index("DELETE FROM smm_panels")


def test_без_владельца_ручки_молчат() -> None:
    for name in ("panels", "panel_add", "panel_toggle", "panel_check",
                 "panel_delete"):
        assert "Unauthorized" in _fn(SRC, f"async def {name}(")


def test_экран_больше_не_отправляет_в_бота() -> None:
    page = miniapp_html()
    assert "Добавьте через Telegram-бота командой /promo" not in page
    assert "smmRenderPanels(panels)" in page
    body = _js_fn("function smmRenderPanels(")
    assert "smmPanelAdd()" in body
    assert "smmPanelCheck(" in body and "smmPanelToggle(" in body
    # Список обновляется своей ручкой, а не перекачкой всего экрана.
    loader = _js_fn("async function smmLoadPanels(")
    assert "/api/miniapp/smm/panels" in loader
    assert "smmRenderPanels(" in loader


def test_подтверждения_не_теряют_пояснение() -> None:
    """askConfirm принимает ОДНУ строку: второй аргумент молча пропадал."""
    import re

    bad = []
    for path in screen_files():
        src = Path(path).read_text("utf-8") if not isinstance(path, str) or Path(path).exists() \
            else ""
        for m in re.finditer(r"askConfirm\(", src):
            tail = src[m.end():m.end() + 400]
            depth, i = 1, 0
            while i < len(tail) and depth:
                if tail[i] == "(":
                    depth += 1
                elif tail[i] == ")":
                    depth -= 1
                i += 1
            call = tail[:i - 1]
            # Запятая вне скобок и вне строк — это второй аргумент.
            d, q = 0, ""
            for ch in call:
                if q:
                    q = "" if ch == q else q
                    continue
                if ch in "'\"`":
                    q = ch
                elif ch in "([{":
                    d += 1
                elif ch in ")]}":
                    d -= 1
                elif ch == "," and d == 0:
                    bad.append(str(path))
                    break
    assert not bad, f"askConfirm со вторым аргументом: {sorted(set(bad))}"
