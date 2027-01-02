"""Дата регистрации показывалась одинаково — и точная, и оценка ±полгода.

РАЗРЫВ. `services/registration_checker` отвечает на вопрос «когда это
появилось» ЧЕТЫРЬМЯ разными по надёжности способами: точная дата канала по
первому сообщению (`first_message`, погрешность ноль), нижняя граница юзера
по самой старой аватарке (`oldest_photo`), оценка по Telegram ID с честной
погрешностью в днях (`id_interpolation`) и `after_verified` — ID выше
последнего проверенного якоря, где экстраполяция ЗАПРЕЩЕНА и движок отдаёт
только нижнюю границу. Движок эту разницу знает, складывает в
`reg_check_cache` границы диапазона, оценку уверенности, флаги и DC
(schema_v93, schema_v94) — а экран мини-аппа печатал ОДНУ строку:

    ${c.reg_date ? '📅 '+new Date(...) : '❓'} · ${c.method||''}

То есть, во-первых, `method` уходил СЫРЫМ: владелец, который по-английски не
читает, видел «id_interpolation» и «after_verified» машинными словами. А
во-вторых — и это дороже — оценка с погрешностью в полгода выглядела ровно
как точная дата канала. По этой дате решают, покупать ли канал и верить ли
незнакомому аккаунту: одинаковый вид у разных по надёжности ответов — ложь о
деньгах, а не неудобство. Богатые колонки кэша на экран не отдавались вовсе:
запрос их даже не выбирал.

ЧТО СТАЛО. Подпись метода, пометка «не раньше» и подпись типа считаются НА
СЕРВЕРЕ одним списком (`_REG_METHOD_RU`, `_REG_LOWER_BOUND`, `_REG_TYPE_RU`),
ручка отдаёт диапазон, флаги, участников и DC, а строка истории показывает
дату, метод и диапазон (`_regCheckRow`).

ЧЕГО ЗДЕСЬ НЕТ. Второй, синхронной ручки проверки не появилось: дверь к
движку уже есть — `POST /api/miniapp/reg_check` ставит ОПЕРАЦИЮ
(`operation_bus.submit`, тип `reg_check`), потому что проверке нужен
свободный доверенный аккаунт и до минуты времени. Телетон внутри HTTP-запроса
держал бы соединение, обходил бы лимиты тарифа и аренду аккаунтов — то есть
был бы дублем ХУЖЕ существующего пути.
"""
from __future__ import annotations

import ast

import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import (  # noqa: E402
    api_function, api_routes, api_source, miniapp_source,
)

HTML = miniapp_source()
ENGINE = (ROOT / "services" / "registration_checker.py").read_text(encoding="utf-8")
HISTORY = api_function("reg_check_history")


def _row() -> str:
    i = HTML.index("function _regCheckRow(")
    return HTML[i:HTML.index("// ── DM Campaigns", i)]


def test_the_single_door_is_still_the_operation():
    """Дубль-ручка с Telethon внутри запроса была бы ХУЖЕ этого пути."""
    routes = api_routes()
    assert "/api/miniapp/reg_check" in routes
    assert "/api/miniapp/reg_check/history" in routes
    submit = api_function("reg_check_submit")
    assert '"reg_check"' in submit and "submit(" in submit, (
        "проверка перестала быть операцией — у неё нет ни аренды аккаунта, "
        "ни лимита тарифа")
    assert "/api/miniapp/regcheck" not in routes, (
        "появилась вторая дверь к тому же движку — дубль, который ждёт, "
        "пока его выберут вместо живого пути")


def test_the_method_is_not_shown_raw():
    """`id_interpolation` — машинное слово, и владелец его не читает."""
    row = _row()
    assert "c.method_label" in row, "подпись метода не используется"
    assert "c.method" not in row.replace("c.method_label", ""), (
        "метод печатается сырым — владелец читает машинное слово "
        "по-английски")


def test_the_labels_come_from_the_server():
    assert "_REG_METHOD_RU" in api_source(), "списка подписей нет на сервере"
    assert "_REG_METHOD_RU.get(" in HISTORY, "ручка подпись не ставит"
    assert '"⚪ Метод неизвестен"' in HISTORY, (
        "неизвестный метод уйдёт машинным словом")
    for key in ("first_message", "oldest_photo", "id_interpolation",
                "after_verified"):
        assert key in api_source(), f"метод {key} неизвестен мини-аппу"
        assert key in ENGINE, f"метод {key} исчез из движка — списки разошлись"
    row = _row()
    for raw in ("'first_message'", "'id_interpolation'", "'after_verified'"):
        assert raw not in row, "экран сам переводит метод — разойдётся с ботом"


def test_a_lower_bound_is_not_shown_as_a_date():
    """«Не раньше такой-то» — другое утверждение, чем «тогда-то»."""
    assert "_REG_LOWER_BOUND" in api_source()
    assert '"lower_bound_only"' in HISTORY, "нижняя граница ничем не помечена"
    row = _row()
    assert "c.lower_bound_only" in row and "не раньше" in row, (
        "нижняя граница показана как точная дата — это ложь о дате")


def _lower_bound_decl() -> str:
    """Текст САМОГО объявления `_REG_LOWER_BOUND`, по границам узла ast."""
    src = api_source()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "_REG_LOWER_BOUND"
                for t in node.targets):
            return ast.get_source_segment(src, node) or ""
    raise AssertionError("_REG_LOWER_BOUND не объявлен — набор границ потерян")


def test_the_lower_bound_set_matches_the_engine():
    """Методы, которые дают только границу, перечислены в движке словами."""
    # Окно фиксированной длины рядом с отрицательной проверкой выключается
    # молча, стоит объявлению сдвинуться: границы берём у самого узла.
    decl = _lower_bound_decl()
    assert "oldest_photo" in decl, (
        "самая старая аватарка — это НИЖНЯЯ граница, а не дата регистрации")
    assert "after_verified" in decl, (
        "ID выше якоря: движок запрещает экстраполяцию и отдаёт границу")
    assert "first_message" not in decl, (
        "точная дата канала помечена как граница — экран занижает то, "
        "что знает точно")


def test_the_rich_columns_are_actually_selected():
    """Колонки лежали в кэше с schema_v93/v94 и не отдавались вовсе."""
    for col in ("confidence_lo", "confidence_hi", "participants_count",
                "verified", "scam", "dc_id"):
        assert col in HISTORY, f"колонка {col} не выбирается — экран её не увидит"
    row = _row()
    assert "c.confidence_lo" in row, "диапазон не показывается"
    assert "c.scam" in row, "метка scam не показывается — а она про доверие"


def test_the_decimal_score_is_not_a_string():
    assert 'float(d["confidence_score"])' in HISTORY, (
        "NUMERIC уедет на экран строкой — ни сравнить, ни умножить")


def test_the_history_is_still_scoped_and_paged():
    """`reg_check_cache` — таблица на всю платформу, ключ в ней без владельца.

    Поэтому история читается по личному журналу `reg_check_views` (schema_v428),
    а не по колонке `checked_by` кэша: её перезаписывает последний проверявший,
    и объект, проверенный кем-то после владельца, пропадал из его истории.
    """
    assert "v.owner_id=$1" in HISTORY, (
        "история читается без владельца — экран покажет чужие проверки")
    assert "LIMIT $2 OFFSET $3" in HISTORY, "история не листается"
    assert "moreBtn(checks.length, rcTotal" in HTML, "кнопки страниц нет"
