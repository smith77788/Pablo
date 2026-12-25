"""Ни одна ручка мини-аппа не отвечает «Внутренняя ошибка. Повторите позже».

РАЗРЫВ, который чинили пачками с осени. `_INTERNAL_ERROR` — это строка
«Внутренняя ошибка сервера. Повторите позже.», и она была ответом на ЛЮБУЮ
поломку: занятое имя, слишком длинный текст, удалённая связанная запись,
молчащая база, кончившееся место. Владелец повторял — причина не менялась,
потому что повтор её не лечит, а узнать её было негде: причина уходила в
журнал, которого у владельца нет.

ЧТО СТАЛО. `services/owner_reason.classify` разбирает исключение и отдаёт
русскую причину с кодом и верным статусом: 409 на «уже есть», 400 на «не
влезло», 503 на «сервис не ответил, повтор имеет смысл». Неизвестное
остаётся за фразой-подсказкой ручки («Кампания не запущена»), которая
говорит, ЧТО не получилось, даже когда неизвестно почему.

ПОЧЕМУ СТОРОЖ, А НЕ ПЕРЕЧЕНЬ. Пачками перевели 11 модулей из 30, и каждая
новая ручка писалась по соседней: шаблон немой пятисотки копировался
быстрее, чем исчезал. Сторож проверяет границу целиком — тогда следующая
ручка не сможет вернуть молчание, даже если её писали с оглядкой на старый
код.

ЧТО СТОРОЖ НЕ ТРЕБУЕТ. Отказ без исключения (движок вернул «не вышло»)
остаётся обычным `_err` — но со своей фразой: «Сценарий не создан», а не
«Повторите позже». Поэтому запрещена именно константа в паре с 500, а не
пятисотый код сам по себе.
"""
from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
SERVICES = ROOT / "services"
# Ручки мини-аппа живут и вне mini_app_*.py: ИИ-помощники регистрируют свои
# маршруты сами (ai_predict, ai_segment, ai_inbox_assist).
DOORS = sorted(
    p for p in SERVICES.glob("*.py")
    if "_err(" in p.read_text(encoding="utf-8")
    and "_INTERNAL_ERROR" in p.read_text(encoding="utf-8")
)
SILENT = re.compile(r"_err\(\s*_INTERNAL_ERROR\s*,\s*500\s*\)")


def test_the_measure_still_recognises_a_silent_five_hundred():
    """Сторож проверяется на заведомом образце: regexp, который перестал
    находить, молчит так же, как чистый репозиторий."""
    assert SILENT.search("            return _err(_INTERNAL_ERROR, 500)")
    assert SILENT.search("return _err( _INTERNAL_ERROR , 500 )")
    assert not SILENT.search('return _err("Сценарий не создан.", 500)')


def test_no_door_answers_with_the_generic_phrase():
    bad = []
    for path in SERVICES.glob("*.py"):
        src = path.read_text(encoding="utf-8")
        for num, line in enumerate(src.splitlines(), 1):
            if SILENT.search(line):
                bad.append(f"{path.name}:{num}")
    assert not bad, (
        "ручка отвечает «Внутренняя ошибка сервера. Повторите позже» вместо "
        "причины — переведите её на services/owner_reason.response(exc, "
        "fallback=\"что именно не получилось\"): " + ", ".join(bad))


def test_the_generic_phrase_is_still_the_one_we_mean():
    """Если константу переименуют или перепишут, сторож обязан сломаться
    громко, а не начать проверять пустоту."""
    # Источник берём через tests.miniapp_source: прибитый путь к монолиту
    # ослеп бы при первом же выносе ручки в отдельный модуль.
    from tests.miniapp_source import api_source

    assert '_INTERNAL_ERROR = "Внутренняя ошибка сервера. Повторите позже."' in api_source()


def test_owner_reason_is_the_shared_door():
    """Перевод — это один разборщик на всех, а не своя лесенка except в
    каждом модуле: иначе «уже есть» снова станет пятисоткой там, где про него
    забыли."""
    reason = (SERVICES / "owner_reason.py").read_text(encoding="utf-8")
    assert "def classify(" in reason and "def response(" in reason
    assert "fallback" in reason
