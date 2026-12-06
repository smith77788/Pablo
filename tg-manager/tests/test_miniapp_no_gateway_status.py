"""Регрессия: mini-app эндпоинты НЕ должны возвращать 502/503 для бизнес-ошибок.

Фронт (`api()`) показывает «Сервис временно недоступен — попробуйте позже» для
любого ответа 502/503/520+. Поэтому бизнес-ошибка с таким статусом (напр.
account_check_restriction возвращал 502 при мёртвой сессии) выглядит как «весь
сервис лежит» — пользователь не видит реальную причину и думает, что ничего не
исполняется. Бизнес-ошибки → 4xx.

Плюс: инлайн-эндпоинты, коннектящиеся к Telegram в обработчике, должны иметь
таймаут (иначе зависание → edge 502/520 для ВСЕХ).
"""
from __future__ import annotations

import inspect
import re

from services import mini_app_api
from tests.miniapp_source import api_source


def test_no_gateway_status_for_business_errors():
    """502/52x — только у платформы. 503 со СВОИМ текстом допустим.

    01.12.2026: десять ручек (входы владельца, права бота, настройки бота,
    событие Instagram) отвечают 503 с русской причиной намеренно — их
    тесты требуют именно его: 503 значит «временно, повторите», чтение
    мини-апп повторяет само (_readRetryDelay), а вебхук Instagram Meta
    переотправит. Фронт подставляет «Сервис временно недоступен» ТОЛЬКО когда
    сервер не прислал своего текста (`if (!msg) msg = …`), а пятисотку,
    наоборот, затирает общим текстом всегда. То есть 503 с причиной честнее
    500. Ловим 502/52x везде и проверяем, что фронт не затирает текст 503.
    """
    src = api_source()
    offenders = re.findall(r"_err\([^\n]*,\s*(502|52\d)\)", src)
    offenders += re.findall(r"_err\(\s*\)\s*,\s*503\)", src)
    import os
    html = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "mini_app", "index.html"), encoding="utf-8").read()
    # Фраза по коду подставляется ТОЛЬКО когда своего (русского) текста нет:
    # с 02.12.2026 это делает _httpRu, а русская причина 503 идёт как есть.
    assert "if (!msg) msg = _httpRu(r.status)" in html and "status === 503" in html, (
        "фронт больше не показывает причину 503 — тогда 503 снова прячет "
        "настоящую причину, и этот тест обязан ловить его везде")
    assert not offenders, (
        f"_err(..., {set(offenders)}) — бизнес-ошибка с gateway-статусом → фронт "
        "покажет «Сервис временно недоступен» вместо реальной причины. Используйте 4xx."
    )


def test_inline_account_telethon_has_timeout():
    src = api_source()
    for fn in ("account_check_restriction", "account_login_code"):
        m = re.search(rf"async def {fn}\(.*?\n(.*?)(?=\n    async def |\Z)", src, re.DOTALL)
        assert m, f"{fn} не найден"
        body = m.group(1)
        assert "wait_for" in body, (
            f"{fn}: инлайн-коннект к Telegram без asyncio.wait_for — зависание даст 502/520"
        )
