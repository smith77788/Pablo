"""Отказ движка, который ручка форвардит владельцу, написан по-русски.

РАЗРЫВ. Языковых сторожей в наборе больше двадцати, и ни один не видел этого
класса: `tests/test_the_error_text_the_owner_sees_is_russian.py` читает
литералы, попавшие в `_err(...)` внутри `services/mini_app_*.py`, а здесь текст
рождается в ДРУГОМ файле — в движке, — и ручка отдаёт его целиком:
`_json_resp(result)` либо `_err(result.get("error"), 400)`. Для сторожа,
смотрящего на литералы ручки, такого текста не существует.

Что лежало за этой слепой зоной на 29.11.2026:

  * `broadcaster.mass_broadcast_with_scheduling` — «Empty message text»,
    «Invalid characters in message text», «Bot not found», а при отказе
    постановки ещё и `str(exc)[:200]`, то есть текст исключения базы;
  * `broadcaster.get_broadcast_analytics` — «Invalid parameters»,
    «Broadcast not found»;
  * `network_builder.create_template` / `create_instance` / `delete_template`
    — `str(e)` и «Template not found» (экран «Схемы и экземпляры»);
  * `stars_optimizer.evaluate_experiment` — «not found»;
  * `ranking_engine.record_position` — `str(e)`.

Отдельно про `proxy_selector.probe_proxy`: там отказы шли кодами («empty»,
«proxy URL too long»), а ручка прокси зовёт общую дверь `_owner_ru`. Дверь
английский не пропускает, но взамен ставит «Операция не выполнена —
подробности в журнале»: владелец читал заглушку вместо причины, то есть
по-русски и ни о чём. Поэтому коды там тоже заменены причинами.

КАК МЕРЯЕТСЯ. Сначала ищем функции, чей `result` ручка мини-аппа отдаёт
владельцу целиком, потом смотрим их литералы `error`. Машинный код
(`no_session`, `flood_wait`, `timeout` — одно слово в snake_case) не считается
текстом для экрана: такие коды экран разбирает сам, и переводить их значило бы
сломать разбор.

ПОЧЕМУ МЕРКЕ МОЖНО ВЕРИТЬ. Форвардящих функций она находит 93, а находок
давала 2 — это и есть признак точной мерки, а не той, что сыплет десятками
(правило из CLAUDE.md). Обе стороны проверяются пробниками ниже: заведомо
больной пример мерка обязана поймать, заведомо здоровый — пропустить.
"""
from __future__ import annotations

import ast
import glob
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
_RU = re.compile(r"[А-Яа-яЁё]")
_LAT = re.compile(r"[A-Za-z]")
# Машинный код: одно слово в snake_case. Его разбирает экран, а не читает глаз.
_CODE = re.compile(r"^[a-z][a-z0-9_]*$")

_FORWARDS = re.compile(
    r'_json_resp\((?:result|res)\)'
    r'|(?:result|res)\.get\("error"\)'
    r'|(?:result|res)\["error"\]')


def _src(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _forwarded_names() -> set[str]:
    """Имена функций, чей результат ручка отдаёт владельцу целиком."""
    out: set[str] = set()
    for path in sorted(glob.glob(str(ROOT / "services" / "mini_app_*.py"))):
        src = pathlib.Path(path).read_text(encoding="utf-8")
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            body = ast.get_source_segment(src, node) or ""
            if not _FORWARDS.search(body):
                continue
            for sub in ast.walk(node):
                if not (isinstance(sub, ast.Assign)
                        and isinstance(sub.value, ast.Await)):
                    continue
                targets = [t.id for t in sub.targets if isinstance(t, ast.Name)]
                if "result" not in targets and "res" not in targets:
                    continue
                call = sub.value.value
                if not isinstance(call, ast.Call):
                    continue
                func = call.func
                name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
                if name:
                    out.add(name)
    return out


def _english_refusals(names: set[str]) -> list[str]:
    bad = []
    for path in sorted(glob.glob(str(ROOT / "services" / "*.py"))):
        src = pathlib.Path(path).read_text(encoding="utf-8")
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if node.name not in names:
                continue
            for sub in ast.walk(node):
                if not isinstance(sub, ast.Dict):
                    continue
                for key, val in zip(sub.keys, sub.values):
                    if not (isinstance(key, ast.Constant) and key.value == "error"):
                        continue
                    if not (isinstance(val, ast.Constant)
                            and isinstance(val.value, str)):
                        continue
                    text = val.value
                    if (_LAT.search(text) and not _RU.search(text)
                            and not _CODE.match(text)):
                        bad.append(
                            f"{pathlib.Path(path).name}:{sub.lineno} "
                            f"{node.name}: {text!r}")
    return sorted(bad)


# ── Мерка видит обе стороны ────────────────────────────────────────────────

def test_the_measure_finds_the_forwarding_handlers():
    names = _forwarded_names()
    assert len(names) > 50, f"форвардящих функций найдено {len(names)} — мало"
    # Заведомо живые примеры: их результат ручка отдаёт целиком.
    for known in ("mass_broadcast_with_scheduling", "get_broadcast_analytics",
                  "create_instance", "evaluate_experiment"):
        assert known in names, f"{known} из форвардящих выпала — разбор сломан"


def test_the_measure_catches_a_sick_refusal_and_spares_a_code():
    """Пробник на двух примерах, где ответ известен заранее."""
    names = _forwarded_names()
    assert "probe_proxy" in names
    # Больной пример берём из истории этого же файла: такой текст уезжал на
    # экран. Проверяем сам предикат, а не состояние продукта.
    sick, code, ru = "Broadcast not found", "flood_wait", "Рассылка не найдена"
    def _is_bad(t):
        return bool(_LAT.search(t) and not _RU.search(t) and not _CODE.match(t))
    assert _is_bad(sick), "мерка не видит английский текст отказа"
    assert not _is_bad(code), "мерка приняла машинный код за текст для экрана"
    assert not _is_bad(ru), "мерка ругает русский текст"


# ── Собственно правило ────────────────────────────────────────────────────

def test_no_forwarded_refusal_is_in_english():
    bad = _english_refusals(_forwarded_names())
    assert not bad, (
        "эти отказы ручка отдаёт владельцу целиком, а он читает по-русски:\n  "
        + "\n  ".join(bad))


# ── Анти-гниль: текст исключения — тоже не для владельца ──────────────────

def test_the_fixed_places_do_not_forward_an_exception_text():
    """`str(e)` в `error` — это английское тело исключения базы на экране."""
    for rel, fn in (("services/broadcaster.py", "mass_broadcast_with_scheduling"),
                    ("services/network_builder.py", "create_template"),
                    ("services/network_builder.py", "create_instance"),
                    ("services/ranking_engine.py", "record_position")):
        src = _src(rel)
        i = src.index(f"async def {fn}(")
        body = src[i:]
        nxt = re.search(r"\n(?:async )?def ", body[1:])
        body = body[:nxt.start() + 1] if nxt else body
        for form in ('"error": str(e)', "'error': str(e)",
                     '"error": str(exc)', "'error': str(exc)"):
            assert form not in body, f"{rel}:{fn} снова отдаёт текст исключения"
