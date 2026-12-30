"""Аудиторию бота можно собрать из мини-аппа, а не только из бота.

Экран аудитории ПОКАЗЫВАЛ базу, а пополнить её теми, кто уже написал боту,
было нечем: сбор из необработанных обновлений умел только бот (меню
«Аудитория» → «Сканировать»). Это замыслы 3, 8 и 9 docs/INTENT.md.

Главный сторож здесь — оффсет. Сбор аудитории читает обновления, НЕ
подтверждая их: сдвинь его, и разобранные сообщения пропадут для
автоответчика, воронки и оператора.
"""
from __future__ import annotations

from pathlib import Path

from tests.miniapp_source import api_routes
from tests.miniapp_source import api_source

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "services" / "mini_app_bots.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "app_operations.js").read_text("utf-8")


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


def test_ручка_зарегистрирована() -> None:
    assert "/api/miniapp/bot/{bot_id}/audience/scan" in api_routes()
    assert "bot_audience_scan" in api_source()


def test_оффсет_не_двигается() -> None:
    body = _fn(SRC, "async def bot_audience_scan(")
    assert "get_update_offset" in body
    # Ни одной записи оффсета: сбор читает обновления, не подтверждая их.
    assert "set_update_offset" not in body
    assert "update_offset=" not in body


def test_чужой_бот_не_сканируется() -> None:
    body = _fn(SRC, "async def bot_audience_scan(")
    assert "_db.get_bot(pool, bot_id, uid)" in body
    assert "404" in body


def test_недоступные_обновления_это_причина_а_не_падение() -> None:
    body = _fn(SRC, "async def bot_audience_scan(")
    assert "UpdatesUnavailable" in body
    assert '"scanned": False' in body
    assert '"reason": reason' in body


def test_молчаливый_таймаут_не_выдаётся_за_успех() -> None:
    body = _fn(SRC, "async def bot_audience_scan(")
    assert "asyncio.TimeoutError" in body
    assert "asyncio.timeout(60)" in body


def test_нерасшифрованный_токен_говорит_об_этом() -> None:
    body = _fn(SRC, "async def bot_audience_scan(")
    assert "decrypt_token" in body
    assert "409" in body
    assert "переподключите бота" in body


def test_итог_считается_базой_а_не_страницей() -> None:
    body = _fn(SRC, "async def bot_audience_scan(")
    assert "upsert_users(pool, bot_id, users)" in body
    assert body.count("get_audience_count(pool, bot_id)") == 2


def test_новых_считает_разница_в_базе_а_не_ответ_апсерта() -> None:
    """`upsert_users` возвращает затронутые строки, а не новых людей.

    Повторный сбор того же хвоста getUpdates вернул бы то же число, и экран
    пообещал бы «+N новых», хотя не пришёл никто. Поэтому «новых» — это
    разница счёта базы до и после.
    """
    body = _fn(SRC, "async def bot_audience_scan(")
    assert "before = await _db.get_audience_count" in body
    assert 'max(0, int(total or 0) - int(before or 0))' in body
    assert "added = await _db.upsert_users" not in body


def test_без_владельца_ручка_молчит() -> None:
    assert "Unauthorized" in _fn(SRC, "async def bot_audience_scan(")


def test_экран_собирает_и_перечитывает_базу() -> None:
    body = _js_fn("async function audScan(")
    assert "/audience/scan" in body
    assert "loadAudience(" in body


def test_экран_показывает_причину_отказа() -> None:
    body = _js_fn("async function audScan(")
    assert "!r.scanned" in body
    assert "r.reason" in body


def test_экран_называет_числа_словами_владельца() -> None:
    body = _js_fn("async function audScan(")
    assert "новых: +" in body
    assert "всего активных" in body


def test_кнопка_не_живёт_в_странице_первого_открытия() -> None:
    page = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert "audScanBox" not in page
    assert "audScanMount(botId, botName)" in _js_fn("async function openAudience(")
