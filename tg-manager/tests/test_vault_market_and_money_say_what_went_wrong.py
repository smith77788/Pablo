"""Хранилище, маркетплейс, входящие, конструктор сообщества, облако и пулы
говорят причину сбоя, а не «Повторите позже» (пачка 8).

ПОЧЕМУ. `services/owner_reason` переводит понятный сбой — такая запись уже
есть, текст длиннее поля, связанная запись удалена, база или сервис не
ответили — в русскую причину с кодом. Пачки 1–7 перевели на него экраны
аккаунтов, платежей, запусков, продаж, контента и управления; шесть модулей
остались с `_err(_INTERNAL_ERROR, 500)` (к ним добавились цели роста,
личные рассылки, ядро сообщества и пул Cloudflare), и на них владелец получал «Повторите
позже» на любую поломку: на занятое имя услуги, на архив без прав, на
переполненный диск облака — одинаково. Повторять было нечего: причина не
менялась от повтора, а узнать её человек не мог.

ХРАНИЛИЩЕ ВЕЛ ОТДЕЛЬНЫЙ ПОТОК (пачка 7 так и писала в своём docstring), но
поток закончился, не переведя его, и экран остался немым.

Проверка идёт по исходнику, а не по вызову: ручек здесь около полусотни, и
поднимать на каждую настоящую базу дороже, чем держать границу «в модуле нет
немого 500». Фраза-подсказка (`fallback`) обязана быть русской — её видит
владелец, когда причина неизвестна.
"""
from __future__ import annotations

import ast
import inspect
import re

import pytest
from services import (
    mini_app_cf,
    mini_app_cloud,
    mini_app_community_builder,
    mini_app_community_core,
    mini_app_crm,
    mini_app_dm,
    mini_app_fleet,
    mini_app_growth_plan,
    mini_app_infra,
    mini_app_mp,
    mini_app_vault,
)

MODS = (mini_app_cf, mini_app_cloud, mini_app_community_builder,
        mini_app_community_core, mini_app_crm, mini_app_dm, mini_app_fleet,
        mini_app_growth_plan, mini_app_infra, mini_app_mp, mini_app_vault)


@pytest.mark.parametrize("mod", MODS, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
def test_an_exception_comes_back_with_its_reason(mod):
    src = inspect.getsource(mod)
    assert "_owner_reason.response(" in src, (
        "модуль не зовёт owner_reason — сбой вернётся без причины")
    assert "_err(_INTERNAL_ERROR, 500)" not in src, (
        "осталась немая пятисотка: владелец увидит «Повторите позже» вместо "
        "причины")


@pytest.mark.parametrize("mod", MODS, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
def test_the_hint_phrase_is_russian(mod):
    """Подсказка для неизвестной причины — то, что читает владелец."""
    src = inspect.getsource(mod)
    phrases = re.findall(r'fallback="([^"]+)"', src)
    assert phrases, "ни одна ручка не называет, что именно не получилось"
    for phrase in phrases:
        assert re.search(r"[а-яА-ЯёЁ]", phrase), (
            f"фраза «{phrase}» не по-русски — владелец не понимает английский")


def _response_binding_errors(src: str) -> list[int]:
    """Проверяем лексическую привязку аргумента, а не соседние строки.

    Вложенное необязательное чтение может иметь собственный except без
    переменной. Ответ внешнего except обязан передавать его собственную
    переменную. Полный анализ последующих присваиваний здесь не выполняется.
    """
    tree = ast.parse(src)
    parents = {child: node for node in ast.walk(tree)
               for child in ast.iter_child_nodes(node)}
    calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "response"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "_owner_reason"
    ]
    assert calls, "нет реальных вызовов owner_reason.response"
    errors = []
    for call in calls:
        child = call
        handler = None
        while child in parents:
            parent = parents[child]
            if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef,
                                   ast.Lambda, ast.ClassDef)):
                break
            if isinstance(parent, ast.ExceptHandler):
                if child in parent.body:
                    handler = parent
                break
            child = parent
        named = [kw.value for kw in call.keywords if kw.arg == "exc"]
        arg = None
        if call.args and not named:
            arg = call.args[0]
        elif not call.args and len(named) == 1:
            arg = named[0]
        if not (handler and handler.name and isinstance(arg, ast.Name)
                and arg.id == handler.name):
            errors.append(call.lineno)
    return errors


@pytest.mark.parametrize("mod", MODS, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
def test_the_exception_is_actually_passed_on(mod):
    errors = _response_binding_errors(inspect.getsource(mod))
    assert not errors, f"исключение не доходит до owner_reason: строки {errors}"


@pytest.mark.parametrize("src", [
    """def route():
    try:
        try:
            read_optional()
        except Exception:
            note_unavailable()
        return result
    except Exception as exc:
        return _owner_reason.response(exc)
""",
    """def route():
    try:
        read()
    except Exception as exc:
        if allowed:
            return _owner_reason.response(exc=exc)
""",
])
def test_reason_binding_accepts_correct_nested_handler(src):
    assert not _response_binding_errors(src)


@pytest.mark.parametrize("src", [
    """def route():
    try:
        read()
    except Exception:
        return _owner_reason.response(error)
""",
    """def route():
    try:
        read()
    except Exception as exc:
        return _owner_reason.response(other)
""",
    """def route():
    try:
        read()
    except Exception as exc:
        try:
            read_optional()
        except Exception:
            return _owner_reason.response(exc)
""",
    """def route():
    return _owner_reason.response(other)
""",
    """def route():
    try:
        read()
    except Exception as exc:
        def deferred():
            return _owner_reason.response(exc)
        return deferred
""",
    """def route():
    try:
        read()
    except Exception as exc:
        note()
        note()
        note()
        note()
        note()
        note()
        note()
        return _owner_reason.response(other)
""",
])
def test_reason_binding_rejects_missing_or_wrong_binding(src):
    assert _response_binding_errors(src)


def test_reason_binding_requires_a_real_call():
    with pytest.raises(AssertionError, match="нет реальных вызовов"):
        _response_binding_errors("# _owner_reason.response(exc)")
