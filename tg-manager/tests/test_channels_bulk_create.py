"""Регресс: массовое создание каналов доступно из мини-аппа (паритет с ботом).

Экран «Фабрика каналов» умел создавать РОВНО ОДИН канал, тогда как бот давно
ставит операцию `bulk_create_channels` пачкой. По продуктовому требованию
мини-апп обязан уметь всё то же самое.

Контракт параметров повторяет ботовый путь один-в-один (prefix/count/about/
username_pattern/acc_id, total_items=count) — второй источник правды не плодим.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

from tests.miniapp_source import api_function, api_source
from tests.miniapp_source import miniapp_source
ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "mini_app" / "index.html"


def _handler() -> str:
    # Границы ручки знает только парсер, и файл API-слоя уже не один:
    # «до следующего async def» ломалось на каждой правке выше, а путь к
    # монолиту — на выносе ручки в services/mini_app_channels.py.
    return api_function("channels_bulk_create")


def _fn(name: str) -> str:
    html = miniapp_source()
    m = re.search(r"(?:async\s+)?function " + re.escape(name) + r"\s*\([^)]*\)\s*\{", html)
    assert m, f"{name} не найдена"
    i, depth = m.end() - 1, 0
    while i < len(html):
        if html[i] == "{":
            depth += 1
        elif html[i] == "}":
            depth -= 1
            if depth == 0:
                return html[m.start(): i + 1]
        i += 1
    raise AssertionError("тело не закрыто")


def test_endpoint_submits_bulk_operation():
    h = _handler()
    assert 'operation_bus.submit' in h and '"bulk_create_channels"' in h
    for key in ("prefix", "count", "about", "username_pattern", "acc_id"):
        assert key in h, f"контракт должен совпадать с ботовым: нет {key}"
    assert "total_items=count" in h, "прогресс считается по числу каналов"


def test_route_registered():
    src = api_source()
    assert '"/api/miniapp/channels/bulk_create"' in src, "роут не зарегистрирован"


def test_account_validated_before_queueing():
    h = _handler()
    assert "FROM tg_accounts WHERE id=$1 AND owner_id=$2" in h, "owner-скоуп обязателен"
    assert "is_active" in h and "session_str" in h, (
        "аккаунт без сессии не создаст канал — операция провалилась бы в воркере"
    )


def test_plan_refusal_is_403():
    h = _handler()
    assert "except PermissionError" in h and "403" in h


def test_count_is_bounded():
    h = _handler()
    assert "max_val=20" in h, "верхняя граница защищает от случайной пачки в сотни каналов"


def test_frontend_submits_multi_account_bulk():
    """UI фабрики создаёт каналы/группы СРАЗУ на нескольких аккаунтах: шлёт
    account_ids в массовый эндпойнт, подтверждает необратимое действие и доводит
    итог фоновой операции."""
    # Экран собрали заново: отправку делает квитанция запуска
    # (`factory_receipt.js`), и адрес ручки живёт там, где её подключают —
    # в `openChannelFactory`, а не в теле отправки. Подтверждение теперь
    # `guardFactoryWrite(..., summary: …)`: он и спрашивает, и отбивает
    # устаревшую форму, то есть строго сильнее голого `askConfirm`.
    # Поэтому проверяем ПУТЬ, а не одну функцию: иначе сторож краснеет на
    # каждой пересборке экрана и ничего не говорит о его умениях.
    src = _fn("submitChannelFactory")
    wiring = _fn("openChannelFactory")
    assert "channels/bulk_create" in wiring, (
        "массовая ручка не подключена к квитанции запуска фабрики")
    assert "initFactoryReceipt('cfReceipt'" in wiring, (
        "отправка идёт мимо квитанции — повторный тап снова заведёт вторую "
        "пачку каналов")
    assert "receipt.submit(payload)" in src, "отправка не идёт через квитанцию"
    assert "account_ids" in src, "мультивыбор аккаунтов — суть массового создания"
    assert ".ca-acc-cb" in src, "аккаунты берутся из чекбоксов мультипикера"
    assert "guardFactoryWrite" in src and "summary:" in src, (
        "создание каналов/групп необратимо — нужно подтверждение")
    assert "отменить создание нельзя" in src, (
        "подтверждение не говорит, что действие необратимо")
    assert "pollOpResult" in src, "фоновая операция должна доводить итог до пользователя"


def test_ui_exposes_multi_account_and_params():
    """Экран даёт мультивыбор аккаунтов, количество на аккаунт, режим имени и
    выбор канал/группа."""
    html = miniapp_source()
    for el in ('id="cfAccts"', 'id="cfCount"', 'id="cfNameMode"', 'id="cfIsGroup"'):
        assert el in html, f"нет элемента {el}"


def test_no_unused_body_params():
    target = ast.parse(api_function("channels_bulk_create")).body[0]
    assigned = set()
    for n in ast.walk(target):
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            v = n.value
            if (isinstance(v, ast.Call) and isinstance(v.func, ast.Attribute)
                    and v.func.attr == "get" and isinstance(v.func.value, ast.Name)
                    and v.func.value.id in ("data", "body")):
                assigned.add(n.targets[0].id)
    used = {n.id for n in ast.walk(target)
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    dead = sorted(assigned - used)
    assert not dead, f"параметры приняты, но не используются: {dead}"
