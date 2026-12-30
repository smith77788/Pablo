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

import inspect
import re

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


@pytest.mark.parametrize("mod", MODS, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
def test_the_exception_is_actually_passed_on(mod):
    """`except Exception:` без `as exc` рядом с owner_reason значит, что
    причину потеряли по дороге: классификатору нечего разбирать."""
    src = inspect.getsource(mod)
    # Между `except` и вызовом не должно быть ДРУГОГО `except`: иначе срез
    # начинается с вложенного `except Exception:` (тихая ветка вроде «не
    # проверили — пишем в лог и идём дальше») и судит его, а настоящий
    # `except Exception as exc:` перед вызовом остаётся вне счёта.
    for block in re.findall(r"except Exception[^\n]*:\n"
                            r"(?:(?![^\n]*\bexcept\b)[^\n]*\n){0,6}?"
                            r"[^\n]*_owner_reason\.response\(", src):
        head = block.splitlines()[0]
        assert " as " in head, (
            f"исключение не доходит до owner_reason: {head.strip()}")
