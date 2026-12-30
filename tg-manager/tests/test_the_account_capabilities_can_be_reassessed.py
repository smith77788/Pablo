"""Возможности аккаунтов можно переоценить из мини-аппа.

Карточка аккаунта показывает шесть возможностей (личные сообщения, инвайт,
создание канала и бота, юзернейм, 2FA) и суточные лимиты из таблицы
`account_capabilities`. Заполнял её ровно ОДИН обработчик бота («🔄 Обновить
возможности» в аналитике инфраструктуры): без него у всего флота честно, но
вечно стояло «Не проверено» — смотреть есть на что, а обновить нечем
(замыслы 3 и 8 docs/INTENT.md).

Оценка базовая и названа базовой: она считается по статусу и доверию, без
единого запроса в Telegram. Точную проверку («Проверить все») она не
подменяет.
"""
from __future__ import annotations

from pathlib import Path

from tests.miniapp_source import api_routes

ROOT = Path(__file__).resolve().parents[1]
CAPS = (ROOT / "services" / "account_capabilities.py").read_text("utf-8")
ACC = (ROOT / "services" / "mini_app_accounts.py").read_text("utf-8")
BOT = (ROOT / "bot" / "handlers" / "infra_analytics.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "app_accounts.js").read_text("utf-8")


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


def test_ручка_переоценки_зарегистрирована() -> None:
    assert "/api/miniapp/accounts/capabilities/discover" in api_routes()


def test_оценка_живёт_в_общем_месте() -> None:
    assert "def estimate(" in CAPS
    assert "async def discover(" in CAPS


def test_оценка_не_ходит_в_телеграм() -> None:
    """Базовая — значит по статусу и доверию, без запросов наружу."""
    assert "acc_status" in CAPS and "trust_score" in CAPS
    for forbidden in ("TelegramClient", "bot_api", "aiohttp", "telethon"):
        assert forbidden not in CAPS


def test_оцениваются_только_свои_живые_аккаунты() -> None:
    body = _fn(CAPS, "async def discover(")
    assert "WHERE owner_id=$1 AND is_active=TRUE" in body


def test_запись_идёт_одной_пачкой() -> None:
    body = _fn(CAPS, "async def discover(")
    assert "executemany(_UPSERT, caps)" in body
    assert "ON CONFLICT(account_id) DO UPDATE" in CAPS


def test_пустой_флот_не_выдаётся_за_успешную_оценку() -> None:
    body = _fn(CAPS, "async def discover(")
    assert '"updated": 0' in body


def test_бот_и_мини_апп_считают_одинаково() -> None:
    """Пороги доверия — в одном месте, а не в трёх копиях."""
    assert "_caps.discover(pool, uid)" in BOT
    assert "_caps.discover(pool, uid)" in ACC
    # Единственная оставшаяся запись в боте (инициализация флота) берёт
    # пороги оттуда же, а своих чисел не держит.
    assert '_caps.estimate("active", max(trust, 0.5))' in BOT
    assert "init_trust >= 0.3" not in BOT
    assert "trust >= 0.7 else" not in BOT


def test_ручка_честно_называет_оценку_базовой() -> None:
    body = _fn(ACC, "async def accounts_capabilities_discover(")
    assert "базовая оценка" in body
    assert "Проверить все" in body


def test_без_владельца_ручка_молчит() -> None:
    assert "Unauthorized" in _fn(ACC, "async def accounts_capabilities_discover(")


def test_карточка_отдаёт_дату_оценки() -> None:
    assert "daily_invite_limit, last_discovery" in ACC


def test_на_карточке_видно_оценивалось_ли_вообще() -> None:
    assert "caps.last_discovery" in JS
    assert "Возможности ещё не оценивались." in JS
    assert "accCapsDiscover()" in JS


def test_после_оценки_карточка_перечитывается() -> None:
    body = _js_fn("async function accCapsDiscover(")
    assert "/api/miniapp/accounts/capabilities/discover" in body
    assert "openAccount(cur.id)" in body
