"""Время владельцу печатают в его часах, а не в UTC (круг 35, улучшение 5).

Владелец ставил напоминание на 09:00 у себя на экране, а в историю сделки
ложилось «21.12.2026 07:00 UTC»: два времени одного события. Дверь для этого в
продукте уже есть — services/owner_time.py; эти места просто мимо неё ходили.
Второй двери не заводим: одна дверь на пояс владельца (CLAUDE.md).
"""
from __future__ import annotations

import ast
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from services import owner_time as ot

ROOT = Path(__file__).resolve().parents[1]
WHEN = datetime(2026, 12, 21, 7, 0, tzinfo=timezone.utc)


def _func_src(path: Path, name: str) -> str:
    """Границы функции по ast: окно фиксированной длины промахивается молча."""
    src = path.read_text("utf-8")
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return "\n".join(src.splitlines()[node.lineno - 1:node.end_lineno])
    raise AssertionError("функция " + name + " исчезла из " + path.name)


def test_подпись_называет_город_а_не_просто_ваше_время():
    zone = ZoneInfo("Europe/Kyiv")
    assert ot.fmt_local(WHEN, zone) == "21.12.2026 09:00"
    assert ot.zone_hint(zone) == "по вашему времени (Kyiv)", (
        "без города подпись нечем проверить: владелец не узнает чужой пояс")


def test_журнал_напоминания_печатает_час_владельца():
    body = _func_src(ROOT / "services" / "mini_app_broadcast.py", "crm_deal_reminder")
    # Берём строки сборки записи целиком, а не окно фиксированной длины:
    # окно промахнулось бы молча, и отрицательная проверка выключилась бы сама
    # (tests/test_no_silently_disabled_guards.py).
    note = "\n".join(ln for ln in body.splitlines()
                     if not ln.strip().startswith("#"))
    assert "Напоминание на " in note
    assert 'strftime("%d.%m.%Y %H:%M")' not in note and " UTC" not in note, (
        "в журнале был UTC, хотя срок владелец выбирал в своих часах")
    assert "_ot.fmt_local(remind_dt, _zone)" in note and "_ot.zone_hint(_zone)" in note


def test_срок_выхода_из_блокировки_тоже_в_часах_владельца():
    src = (ROOT / "services" / "account_rehab.py").read_text("utf-8")
    assert '.strftime("%d.%m.%Y %H:%M UTC")' not in src
    assert src.count("await _ot.show(pool, owner_id,") == 3
    assert "from services import owner_time as _ot" in src


def test_второй_двери_на_пояс_владельца_нет():
    assert not (ROOT / "services" / "owner_clock.py").exists(), (
        "пояс владельца читает services/owner_time.py — одна дверь")


@pytest.mark.asyncio
async def test_без_настройки_пояса_берут_пояс_продукта_а_не_падают():
    class _Pool:
        async def fetchval(self, *a, **k):
            return None

    zone = await ot.owner_zone(_Pool(), 1)
    # Пояс продукта (Москва), и подпись его НАЗЫВАЕТ: владелец из другого
    # пояса увидит чужой город и поймёт, что пояс надо выставить.
    assert ot.fmt_local(WHEN, zone) == "21.12.2026 10:00"
    assert ot.zone_hint(zone) == "по вашему времени (Moscow)"


@pytest.mark.asyncio
async def test_сбой_чтения_пояса_не_теряет_строку():
    class _Pool:
        async def fetchval(self, *a, **k):
            raise RuntimeError("база недоступна")

    assert (await ot.show(_Pool(), 1, WHEN)).startswith("21.12.2026 ")
