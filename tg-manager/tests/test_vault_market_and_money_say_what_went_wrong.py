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
import textwrap

import pytest

from services import (
    mini_app_cf, mini_app_cloud, mini_app_community_builder,
    mini_app_community_core, mini_app_crm, mini_app_dm, mini_app_fleet,
    mini_app_growth_plan, mini_app_infra, mini_app_mp, mini_app_vault,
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


def _assert_caught_exception_passed(src: str) -> None:
    """Associate each response call with its nearest actual except body."""
    tree = ast.parse(src)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    calls = [node for node in ast.walk(tree)
             if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
             and node.func.attr == "response" and isinstance(node.func.value, ast.Name)
             and node.func.value.id == "_owner_reason"]
    assert calls, "модуль не зовёт owner_reason"
    for call in calls:
        child = call
        handler = None
        while child in parents:
            parent = parents[child]
            if isinstance(parent, ast.ExceptHandler):
                if child in parent.body:
                    handler = parent
                break
            if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda,
                                   ast.ClassDef, ast.ListComp, ast.SetComp, ast.DictComp,
                                   ast.GeneratorExp)):
                break
            child = parent
        assert handler is not None and handler.name, (
            f"строка {call.lineno}: owner_reason вне except с привязанным исключением")
        keyword_args = [kw.value for kw in call.keywords if kw.arg == "exc"]
        arg = call.args[0] if call.args else (
            keyword_args[0] if len(keyword_args) == 1 else None)
        assert isinstance(arg, ast.Name) and arg.id == handler.name, (
            f"строка {call.lineno}: owner_reason не получает {handler.name} из ближайшего except")


@pytest.mark.parametrize("mod", MODS, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
def test_the_exception_is_actually_passed_on(mod):
    """Причина — именно исключение, пойманное ближайшим обработчиком."""
    _assert_caught_exception_passed(inspect.getsource(mod))


def test_nested_optional_failure_does_not_steal_outer_exception_binding():
    # Same source shape as CRM: a nearby inner refusal is not the outer handler.
    _assert_caught_exception_passed(textwrap.dedent("""
        async def read():
            try:
                try:
                    await optional()
                except Exception:
                    return denied()
            except Exception as exc:
                return _owner_reason.response(exc, fallback="Причина")
    """))


def test_long_handler_and_keyword_caught_exception_are_checked():
    _assert_caught_exception_passed(textwrap.dedent("""
        def read():
            try:
                read_source()
            except Exception as caught:
                first()
                second()
                third()
                fourth()
                fifth()
                sixth()
                seventh()
                return _owner_reason.response(exc=caught, fallback="Причина")
    """))


@pytest.mark.parametrize("source", [
    """try:
        f()
    except Exception:
        _owner_reason.response(exc)
    """,
    """try:
        f()
    except Exception as exc:
        _owner_reason.response(other)
    """,
    """try:
        f()
    except Exception as exc:
        _owner_reason.response(exc=other, fallback="Причина")
    """,
    """try:
        f()
    except Exception as outer:
        try:
            g()
        except Exception:
            return_value = _owner_reason.response(outer)
    """,
    """try:
        f()
    except Exception as outer:
        try:
            g()
        except Exception as inner:
            _owner_reason.response(outer)
    """,
    """try:
        f()
    except ValueError as exc:
        handle()
    except Exception:
        _owner_reason.response(exc)
    """,
    """try:
        f()
    except Exception as exc:
        handle()
    _owner_reason.response(exc)
    """,
    """try:
        f()
    except Exception as exc:
        def nested(exc):
            _owner_reason.response(exc)
    """,
    """try:
        f()
    except Exception as exc:
        handle()
    """,
], ids=["missing-binding", "wrong-positional", "wrong-keyword", "nested-unbound",
        "nested-outer-argument", "sibling-handler", "outside-handler", "nested-scope",
        "no-response"])
def test_caught_exception_guard_rejects_invalid_source(source):
    # Align the body of each fixture with its first try statement.
    source = textwrap.dedent("    " + source)
    with pytest.raises(AssertionError):
        _assert_caught_exception_passed(source)
