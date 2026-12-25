"""Человеку показывали текст исключения — по-английски.

Отказ сервера в мини-аппе выглядел так:

    except Exception as exc:
        return _err(str(exc), 500)

и человек видел на экране `'NoneType' object has no attribute 'id'` или
`relation "vault_messages" does not exist`. Владелец продукта английского не
читает вовсе — для него это пустая строка символов; но и тому, кто читает,
делать с ней нечего: это внутреннее устройство, а не то, что можно исправить
своими действиями.

Таких мест было 398, плюс три десятка английских литералов вроде
`Failed to create broadcast` и `db error`. Восемьдесят два из них вообще не
оставляли следа в логах: отказ уходил человеку и нигде не сохранялся, так что
узнать о поломке было нечем.

Теперь наружу уходит русская фраза, а исключение целиком — в лог. Этот
храповик держит оба условия: всякое сообщение с кодом 5xx — русское, и всякий
обработчик, который отвечает 5xx, пишет в лог.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

SERVICES = Path(__file__).resolve().parents[1] / "services"
CYRILLIC = re.compile("[а-яёА-ЯЁ]")


def _modules() -> list[Path]:
    return sorted(SERVICES.glob("mini_app*.py"))


def _err_calls(tree: ast.AST):
    """Вызовы `_err(...)`, у которых код состояния — 5xx."""
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "_err"):
            continue
        status = node.args[1] if len(node.args) > 1 else None
        code = status.value if isinstance(status, ast.Constant) else None
        if isinstance(code, int) and code >= 500:
            yield node


def _reason_calls(tree: ast.AST):
    """Отказы через `owner_reason.response(exc, fallback=…)` — туда переехали ветки исключений."""
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "response" and isinstance(node.func.value, ast.Name)
                and node.func.value.id.endswith("owner_reason")):
            yield node


def test_the_probe_sees_the_refusals():
    """Страховка измерителя: не найдя вызовов, тест молча «проходит» всегда."""
    trees = [ast.parse(p.read_text("utf-8")) for p in _modules()]
    total = sum(len(list(_err_calls(t))) + len(list(_reason_calls(t))) for t in trees)
    assert total > 300, (
        f"найдено всего {total} отказов 5xx — проверка измеряет не то")


# Константы фраз отказа живут в движке очереди: `operation_bus` объявляет их
# один раз, и те же строки печатает бот. Такой отказ — не «вычисленный текст»,
# и измеритель, который видит только литерал на месте первого аргумента,
# требовал бы дублировать фразу в каждой ручке, то есть ровно того, из-за чего
# в этом продукте уже расходились подписи между ботом и мини-аппом.
# Откуда можно брать фразу отказа по имени: модуль-движок, объявивший её
# строковой константой. Послабление НЕ в том, что текст не проверяется, —
# константа читается и обязана быть русской, ровно как литерал. Послабление
# только в форме записи: одна фраза на бот и мини-апп лучше двух копий.
_ENGINE_MODULES = {
    "_obus": "operation_bus",
    "operation_bus": "operation_bus",
    "cai": "community_ai",
    "community_ai": "community_ai",
}


def _engine_phrase(node) -> str | None:
    """Текст константы-фразы, если первый аргумент `_err` — она."""
    if not (isinstance(node, ast.Attribute) and node.attr.endswith("_MESSAGE")):
        return None
    if not isinstance(node.value, ast.Name):
        return None
    mod_name = _ENGINE_MODULES.get(node.value.id)
    if mod_name is None:
        return None
    import importlib

    try:
        mod = importlib.import_module(f"services.{mod_name}")
    except Exception:
        return None
    value = getattr(mod, node.attr, None)
    return value if isinstance(value, str) else None


def test_the_engine_phrase_probe_reads_a_real_constant():
    """Пробник: измеритель обязан читать настоящую константу, а не форму."""
    good = ast.parse("_err(_obus.DEAD_LETTER_SOURCE_BUSY_MESSAGE, 503)")
    call = good.body[0].value
    phrase = _engine_phrase(call.args[0])
    assert phrase and CYRILLIC.search(phrase), (
        "фраза движка не читается — послабление стало бы дырой")
    nope = ast.parse("_err(str(exc), 503)").body[0].value
    assert _engine_phrase(nope.args[0]) is None
    missing = ast.parse("_err(_obus.NO_SUCH_MESSAGE, 503)").body[0].value
    assert _engine_phrase(missing.args[0]) is None, (
        "несуществующая константа принимается как фраза")
    # Движок может быть не один: фраза читается у любого объявленного модуля,
    # и у чужого имени — не читается вовсе.
    other = ast.parse("_err(cai.COVER_FAILED_MESSAGE, 503)").body[0].value
    phrase = _engine_phrase(other.args[0])
    assert phrase and CYRILLIC.search(phrase), (
        "фраза второго движка не читается — дверь снова начнёт копировать текст")
    alien = ast.parse("_err(random_module.SOME_MESSAGE, 503)").body[0].value
    assert _engine_phrase(alien.args[0]) is None, (
        "фразой считается что угодно с подходящим именем — это дыра")


def _mimvox_privacy_phrase(node, path: Path) -> str | None:
    """Только фиксированная фраза закрытого маршрута, не произвольный атрибут."""
    if path.name != "mini_app_mimvox.py" or not (
        isinstance(node, ast.Attribute) and node.attr == "PRIVACY_BLOCKED"
        and isinstance(node.value, ast.Name) and node.value.id == "mimvox"
    ):
        return None
    tree = ast.parse((SERVICES / "mimvox.py").read_text("utf-8"))
    values = [stmt.value for stmt in tree.body if isinstance(stmt, ast.Assign)
              and any(isinstance(target, ast.Name) and target.id == "PRIVACY_BLOCKED"
                      for target in stmt.targets)]
    if len(values) != 1 or not isinstance(values[0], ast.Constant):
        return None
    value = values[0].value
    return value if isinstance(value, str) else None


def test_mimvox_phrase_probe_is_exact():
    path = SERVICES / "mini_app_mimvox.py"
    reference = ast.parse("mimvox.PRIVACY_BLOCKED", mode="eval").body
    phrase = _mimvox_privacy_phrase(reference, path)
    assert phrase and CYRILLIC.search(phrase) and "Внешняя передача запрещена" in phrase
    for other in ("mimvox.anything", "other.PRIVACY_BLOCKED", "str(exc)"):
        assert _mimvox_privacy_phrase(ast.parse(other, mode="eval").body, path) is None
    assert _mimvox_privacy_phrase(reference, SERVICES / "mini_app_other.py") is None


def test_every_server_refusal_speaks_russian():
    bad = []
    for p in _modules():
        src = p.read_text("utf-8")
        for node in _err_calls(ast.parse(src)):
            msg = node.args[0]
            # Общая фраза объявлена один раз в mini_app_api; её текст
            # проверяется отдельным тестом ниже.
            if isinstance(msg, ast.Name) and msg.id == "_INTERNAL_ERROR":
                continue
            if isinstance(msg, ast.Constant) and isinstance(msg.value, str) \
                    and CYRILLIC.search(msg.value):
                continue
            # Фраза отказа ДВИЖКА, объявленная константой: та же гарантия, что
            # у литерала, и даже сильнее — один текст на все интерфейсы
            # продукта, бот и мини-апп. Проверяем не форму записи, а сам
            # текст: константу читаем и требуем русского (см. _engine_phrase).
            privacy = _mimvox_privacy_phrase(msg, p)
            if privacy is not None and CYRILLIC.search(privacy):
                continue
            if _engine_phrase(msg) is not None:
                phrase = _engine_phrase(msg)
                if CYRILLIC.search(phrase):
                    continue
                shown = ast.dump(msg)[:80]
                bad.append(f"{p.name}:{node.lineno} {shown} → {phrase!r}")
                continue
            shown = ast.dump(msg)[:80]
            bad.append(f"{p.name}:{node.lineno} {shown}")
    assert not bad, (
        "отказ сервера уходит человеку не русской фразой, а вычисленным "
        "текстом (чаще всего — текстом исключения):\n" + "\n".join(bad[:20]))


def _fallback(node: ast.Call) -> ast.AST | None:
    """Запасная фраза вызова owner_reason: `fallback=` или второй аргумент."""
    for kw in node.keywords:
        if kw.arg == "fallback":
            return kw.value
    return node.args[1] if len(node.args) > 1 else None


def test_every_fallback_phrase_speaks_russian():
    """Запасная фраза — русский литерал, а не вычисленный текст.

    `fallback=str(exc)` вернул бы человеку текст исключения ровно тем путём,
    который owner_reason и закрывал: проверка литерала его не видела.
    """
    bad = []
    for p in _modules():
        for node in _reason_calls(ast.parse(p.read_text("utf-8"))):
            fb = _fallback(node)
            if fb is None or (isinstance(fb, ast.Constant) and fb.value is None):
                continue
            if (isinstance(fb, ast.Constant) and isinstance(fb.value, str)
                    and CYRILLIC.search(fb.value)):
                continue
            bad.append(f"{p.name}:{node.lineno} fallback={ast.unparse(fb)[:60]}")
    assert not bad, (
        "запасная фраза owner_reason не русский литерал:\n" + "\n".join(bad[:20]))


def test_the_fallback_probe_catches_computed_text():
    """Пробник: вычисленная запасная фраза находится, русский литерал — нет."""
    good = ast.parse("_owner_reason.response(exc, fallback='Не удалось')").body[0].value
    bad = ast.parse("_owner_reason.response(exc, fallback=str(exc))").body[0].value
    assert list(_reason_calls(good)) and list(_reason_calls(bad))
    assert _fallback(good).value == "Не удалось"
    assert not isinstance(_fallback(bad), ast.Constant)


def test_owner_reason_phrases_are_russian():
    """Без `fallback` человеку уходит фраза самого owner_reason — она русская."""
    # Источник читается, а не импортируется: модулю нужен настоящий asyncpg.
    tree = ast.parse((SERVICES / "owner_reason.py").read_text("utf-8"))
    phrases = [n.value.value for n in tree.body
               if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant)
               and any(isinstance(t, ast.Name) and t.id == "GENERIC" for t in n.targets)]
    assert phrases, "общая фраза owner_reason пропала"
    phrases += [n.args[1].value for n in ast.walk(tree)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                and n.func.id == "Reason" and len(n.args) > 1
                and isinstance(n.args[1], ast.Constant)]
    assert len(phrases) > 5, "причины owner_reason не нашлись — проверка измеряет не то"
    bad = [p for p in phrases if not CYRILLIC.search(p) or re.search(r"[A-Za-z]{4}", p)]
    assert not bad, f"фраза owner_reason не по-русски: {bad}"


def test_the_shared_phrase_is_russian_and_says_what_to_do():
    # Источник — ВЕСЬ API-слой через общую дверь, а не путь к монолиту:
    # привязка к `services/mini_app_api.py` слепнет при первом же выносе
    # ручки (храповик `test_tests_do_not_pin_the_monolith`).
    from tests.miniapp_source import api_source

    m = re.search(r'^_INTERNAL_ERROR = "([^"]+)"', api_source(), re.M)
    assert m, "общая фраза отказа пропала — её место займёт текст исключения"
    phrase = m.group(1)
    assert CYRILLIC.search(phrase), "общая фраза отказа не на русском"
    assert not re.search(r"[A-Za-z]{4}", phrase), (
        f"в общей фразе отказа английские слова: {phrase!r}")


def test_a_server_refusal_leaves_a_trace_in_the_log():
    """Отказ, о котором не узнал никто, — поломка, которой как бы и нет."""
    silent = []
    for p in _modules():
        src = p.read_text("utf-8")
        lines = src.split("\n")
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if not isinstance(node, ast.ExceptHandler):
                continue
            # owner_reason отвечает 5xx на неизвестное исключение — такой
            # обработчик тоже обязан оставить след в логе.
            if not (any(_err_calls(node)) or any(_reason_calls(node))):
                continue
            has_log = any(
                isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                and isinstance(c.func.value, ast.Name) and c.func.value.id == "log"
                for c in ast.walk(node))
            if not has_log:
                head = lines[node.lineno - 1].strip()
                silent.append(f"{p.name}:{node.lineno} {head}")
    assert not silent, (
        "обработчик отвечает 500 и ничего не пишет в лог — о поломке не "
        "узнает никто:\n" + "\n".join(silent[:20]))

# ── Отказы 4xx ───────────────────────────────────────────────────────────────

def test_literal_refusals_speak_russian_at_any_status():
    """4xx тут уже в порядке — тест держит это состояние.

    Из 1666 литеральных сообщений с кодом 4xx по-английски было два:
    `Unauthorized` (619 раз) и `Invalid Telegram initData`. Оба с кодом 401, и
    до человека их текст не доходит — мини-апп на 401 показывает свою фразу
    «Сессия истекла, перезапустите приложение». Остальное — русское, и пусть
    таким остаётся.

    Вычисленные сообщения (`_err(str(ve), 400)`) намеренно не проверяются: в
    `services/account_manager.py` ValueError поднимают русским текстом именно
    для показа человеку («Неверный код — проверьте и введите снова»). Запрет
    пробросить его обратил бы осмысленную подсказку в общую фразу.
    """
    allowed = {"Unauthorized", "Invalid Telegram initData"}
    bad = []
    for p in _modules():
        for node in ast.walk(ast.parse(p.read_text("utf-8"))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "_err"):
                continue
            status = node.args[1] if len(node.args) > 1 else ast.Constant(400)
            code = status.value if isinstance(status, ast.Constant) else None
            if not isinstance(code, int) or code >= 500:
                continue
            msg = node.args[0]
            if not (isinstance(msg, ast.Constant) and isinstance(msg.value, str)):
                continue
            v = msg.value
            if v in allowed or CYRILLIC.search(v) or not re.search("[A-Za-z]{3}", v):
                continue
            bad.append(f"{p.name}:{node.lineno} {v!r}")
    assert not bad, (
        "человеку показывают английский отказ:\n" + "\n".join(bad[:20]))
