"""Ветку узла можно закрыть из мини-аппа, и запись не врёт о Telegram.

Список веток в мини-аппе был только для чтения: номер видно, перейти в
переписку можно, а закрыть отработавшую ветку нечем — это умел лишь бот
(замыслы 3 и 8 docs/INTENT.md).

Главное здесь — честность записи. Статус в базе меняется ТОЛЬКО когда
Telegram подтвердил или прямо сказал, что темы больше нет. «Не смог» не
превращается в «архивировано», иначе журнал обещает закрытую тему, которая в
супергруппе открыта.
"""
from __future__ import annotations

from pathlib import Path

from tests.miniapp_source import api_function
from tests.miniapp_source import api_routes

ROOT = Path(__file__).resolve().parents[1]
NE = (ROOT / "services" / "nodes_engine.py").read_text("utf-8")
API = (ROOT / "services" / "bot_api.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "app_bot_people.js").read_text("utf-8")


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


def test_маршрут_зарегистрирован() -> None:
    assert "/api/miniapp/node/thread/{thread_id}/state" in api_routes()


def test_у_бот_апи_появились_темы_форума() -> None:
    assert "async def close_forum_topic(" in API
    assert "async def reopen_forum_topic(" in API
    assert '"closeForumTopic"' in API and '"reopenForumTopic"' in API


def test_исчезнувшая_тема_отличается_от_сбоя() -> None:
    body = _fn(API, "def topic_is_gone(")
    assert 'data.get("outcome_unknown")' in body
    assert "topic not found" in body
    # Неизвестный исход — не повод объявлять тему исчезнувшей.
    assert "return False" in body


def test_запись_меняется_только_по_подтверждению() -> None:
    body = _fn(NE, "async def set_thread_state(")
    assert "_api.topic_is_gone(data)" in body
    assert 'if not (isinstance(data, dict) and data.get("ok")) and not gone:' in body
    i_guard = body.index("and not gone:")
    i_write = body.index("UPDATE bm_node_threads SET status=$1")
    assert i_guard < i_write, "запись идёт только после проверки ответа"


def test_чужая_ветка_не_трогается() -> None:
    body = _fn(NE, "async def set_thread_state(")
    assert "WHERE t.id=$1 AND n.owner_id=$2" in body
    assert "Ветка не найдена" in body


def test_без_токена_менеджера_честный_отказ() -> None:
    body = _fn(NE, "async def set_thread_state(")
    assert "Бот-менеджер не настроен" in body


def test_открытие_ветки_возвращает_её_в_открытые() -> None:
    body = _fn(NE, "async def set_thread_state(")
    assert 'want = "archived" if closed else "open"' in body


def test_ручка_не_выдаёт_отказ_за_успех() -> None:
    body = api_function("node_thread_state")
    assert '"ok": False' in body
    assert "404" in body
    assert "asyncio.TimeoutError" in body


def test_без_владельца_ручка_молчит() -> None:
    assert "Unauthorized" in api_function("node_thread_state")


def test_кнопка_есть_в_строке_ветки() -> None:
    assert "${card}${ntStateBtn(t)}" in JS
    body = _js_fn("function ntStateBtn(")
    assert "ntSetState(" in body
    assert "Закрыть ветку" in body and "Открыть ветку" in body


def test_закрытие_спрашивает_и_объясняет() -> None:
    body = _js_fn("async function ntSetState(")
    assert "if (closed && !await askConfirm(" in body
    assert "переписка останется" in body


def test_экран_показывает_отказ_телеграма() -> None:
    body = _js_fn("async function ntSetState(")
    assert "if (!r.ok)" in body
    assert "r.reason" in body
