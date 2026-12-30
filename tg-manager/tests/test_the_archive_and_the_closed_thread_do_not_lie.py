"""Две честности: архив экосистемы обратим, закрытая ветка — закрыта.

1. Бот спрашивал «Архивировать экосистему? Действие необратимо», а
   `ecosystem_brain.delete_ecosystem` всего лишь ставит status='archived' —
   это обратимо. Вдобавок списка архивных и возврата не было нигде: сеть
   просто пропадала из продукта (замыслы 8 и 10 docs/INTENT.md).

2. `close_entity_thread` помечал ветку архивной ДАЖЕ когда Telegram отказал
   закрыть тему: журнал обещал закрытую тему, которая в супергруппе открыта.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NE = (ROOT / "services" / "nodes_engine.py").read_text("utf-8")
ECO = (ROOT / "bot" / "handlers" / "ecosystems.py").read_text("utf-8")
EB = (ROOT / "services" / "ecosystem_brain.py").read_text("utf-8")


def _fn(src: str, name: str) -> str:
    """Тело функции по отступам. Подпись может занимать несколько строк —
    тело начинается после той строки заголовка, что кончается двоеточием."""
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


def test_бот_больше_не_называет_архив_необратимым() -> None:
    assert "Действие <b>необратимо</b>" not in ECO
    assert "это <b>не удаление</b>" in ECO


def test_у_подсистемы_есть_возврат_из_архива() -> None:
    body = _fn(EB, "async def restore_ecosystem(")
    assert "SET status='active'" in body
    assert "AND owner_id=$2 AND status='archived' RETURNING id" in body
    assert "return back is not None" in body


def test_бот_указывает_куда_вернуть_сеть() -> None:
    """Вторая копия экрана архива боту не нужна — нужен честный текст."""
    assert "вернуть сеть можно в мини-аппе" in ECO
    assert "Архив обратим" in ECO


def test_закрытие_ветки_не_архивирует_при_отказе() -> None:
    body = _fn(NE, "async def close_entity_thread(")
    assert "if not gone_text(str(exc)):" in body
    i_guard = body.index("gone_text(str(exc))")
    i_write = body.index("UPDATE bm_node_threads SET status='archived'")
    assert i_guard < i_write
    assert "return False" in body


def test_исчезнувшая_тема_распознаётся_по_тексту_ошибки() -> None:
    body = _fn(NE, "def gone_text(")
    for mark in ("topic not found", "message thread not found", "chat not found"):
        assert mark in body


def test_приметы_исчезнувшей_темы_совпадают_в_обоих_местах() -> None:
    """У бота ответ приходит исключением, у мини-аппа словарём — приметы одни."""
    api = (ROOT / "services" / "bot_api.py").read_text("utf-8")
    for mark in ("topic_not_modified", "topic not found", "topic_id_invalid",
                 "message thread not found", "chat not found"):
        assert mark in api and mark in NE


def test_в_миниаппе_можно_отобрать_архивные() -> None:
    js = (ROOT / "mini_app" / "screens" / "app_presence.js").read_text("utf-8")
    assert "function ecoFilterSet(" in js
    assert "'В архиве · '" in js or '"В архиве · "' in js
    assert "Архивных экосистем нет" in js
    assert "ECO_ROWS.filter(r => ecoArch(r)" in js


def test_срез_не_портит_загруженный_список() -> None:
    """Фильтр рисует из копии: догрузка не должна терять уже полученные строки."""
    js = (ROOT / "mini_app" / "screens" / "app_presence.js").read_text("utf-8")
    assert "const _rows = _f === 'all' ? ECO_ROWS" in js
    assert "ECO_ROWS = ECO_ROWS.filter(" not in js


def test_отказ_записывается_в_журнал_приложения() -> None:
    body = _fn(NE, "async def close_entity_thread(")
    assert "тема не закрыта, запись не трогаем" in body
