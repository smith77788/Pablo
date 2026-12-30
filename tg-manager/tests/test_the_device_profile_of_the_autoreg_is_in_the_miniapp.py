"""Параметры устройства авторега настраиваются в мини-аппе, а не только в боте.

Закрепление производителя и версии Telegram жило в `bot/handlers/
auto_registrar.py` («🧬 Параметры устройства»). В мини-аппе — ГЛАВНОМ
интерфейсе (docs/INTENT.md, замысел 3) — экран авторега показывал итог
регистраций, но настроить то, КАК эмулируется устройство, было нельзя:
настройка есть, места у неё нет (замысел 8).

Сторожа: значение сверяется со списком устройств (чужая строка выдала бы
флот на той стороне), «авто» выражается пустотой и возвращает NULL, и после
записи ручка перечитывает базу, а не верит себе на слово.
"""
from __future__ import annotations

from pathlib import Path

from tests.miniapp_source import api_routes
from tests.miniapp_source import api_source

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "services" / "mini_app_autoreg_device.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "app_links_proxies.js").read_text("utf-8")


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


def test_обе_ручки_зарегистрированы() -> None:
    routes = api_routes()
    assert "/api/miniapp/autoreg/device" in routes


def test_модуль_подключён_к_приложению() -> None:
    api = api_source()
    assert "mini_app_autoreg_device.setup_routes(app, pool)" in api
    assert "from services import mini_app_autoreg_device" in api


def test_чтение_отдаёт_и_выбранное_и_список_выбора() -> None:
    body = _fn(SRC, "async def device_get(")
    assert "get_autoreg_device_profile" in body
    for key in ('"manufacturer"', '"app_version"', '"manufacturers"', '"app_versions"'):
        assert key in body, key


def test_список_выбора_берётся_из_того_же_пула_что_у_бота() -> None:
    body = _fn(SRC, "def _choices(")
    assert "device_manufacturers" in body
    assert "app_versions" in body


def test_чужое_значение_не_сохраняется() -> None:
    body = _fn(SRC, "def _pick(")
    assert "val in allowed" in body
    setter = _fn(SRC, "async def device_set(")
    assert "Такого производителя нет в списке устройств" in setter
    assert "Такой версии приложения нет в списке" in setter
    assert "400" in setter


def test_авто_выражается_пустотой_и_ложится_как_null() -> None:
    body = _fn(SRC, "def _pick(")
    assert "return None, True" in body
    assert 'val in ("", AUTO)' in body


def test_запись_перечитывает_базу_и_не_врёт_об_успехе() -> None:
    body = _fn(SRC, "async def device_set(")
    assert body.index("set_autoreg_device_profile") < body.index("saved =")
    assert "503" in body
    assert "База не подтвердила сохранение" in body


def test_без_владельца_ручки_молчат() -> None:
    for name in ("async def device_get(", "async def device_set("):
        assert "Unauthorized" in _fn(SRC, name), name


def test_экран_авторега_читает_и_пишет_параметры() -> None:
    opener = _js_fn("async function openAutoreg(")
    # Через `window`, а не голой ссылкой: нарезка держит в странице всё, что
    # зовут по имени из того, что уже в ней.
    assert "window['ardLoad']" in opener
    loader = _js_fn("async function ardLoad(")
    assert "/api/miniapp/autoreg/device" in loader
    saver = _js_fn("async function _ardSave(")
    assert "method:'POST'" in saver


def test_возврат_на_авто_спрашивает_подтверждение() -> None:
    body = _js_fn("async function ardReset(")
    assert "askConfirm(" in body
    assert "manufacturer: null" in body


def test_экран_говорит_что_сохранилось_а_что_нет() -> None:
    body = _js_fn("async function _ardSave(")
    assert "✅ Сохранено" in body
    assert "errRu(e" in body


def test_блок_не_живёт_в_странице_первого_открытия() -> None:
    page = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert "ardBox" not in page
    assert "_ardMount()" in _js_fn("async function ardLoad(")
