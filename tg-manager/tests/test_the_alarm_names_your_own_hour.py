"""Тревоги безопасности называют час владельца, а не UTC (круг 35, улучшение 6).

«Код входа пришёл в 03:12 UTC» владелец сверяет со своей ночью: в чужих часах
безобидный вечерний вход выглядит ночным взломом, а ночной — вечерним. Пояс
берётся через единственную дверь services/owner_time.py; пояса нет — печатаем
UTC с пометкой, а не выдаём чужой час за свой.
"""
from __future__ import annotations

import ast
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from services import account_alarm, owner_sessions, session_watch

ROOT = Path(__file__).resolve().parents[1]
KYIV = ZoneInfo("Europe/Kyiv")
TS = int(datetime(2026, 12, 21, 1, 12, tzinfo=timezone.utc).timestamp())


def _func(path: Path, name: str) -> str:
    src = path.read_text("utf-8")
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return "\n".join(src.splitlines()[node.lineno - 1:node.end_lineno])
    raise AssertionError(name + " исчезла из " + path.name)


def test_час_события_во_флоте_в_поясе_владельца():
    assert account_alarm._when(TS, KYIV) == "21.12.2026 03:12 по вашему времени (Kyiv)"
    assert account_alarm._when(TS) == "21.12.2026 01:12 UTC", "без пояса — честный UTC"
    assert account_alarm._when(0, KYIV) == "время неизвестно"


def test_час_чужого_сеанса_в_поясе_владельца():
    assert session_watch._when(TS, KYIV).endswith("03:12 по вашему времени (Kyiv)")
    assert session_watch._when(TS).endswith("01:12 UTC")
    assert session_watch._when(0, KYIV) == "дата неизвестна"


def test_час_входа_в_панель_в_поясе_владельца():
    at = datetime(2026, 12, 21, 1, 12, tzinfo=timezone.utc)
    assert owner_sessions._when(at, KYIV).endswith("03:12 по вашему времени (Kyiv)")
    assert owner_sessions._when(at).endswith("01:12 UTC")
    assert owner_sessions._when(None, KYIV) == ""


def test_тревога_о_входе_печатает_этот_же_час():
    text = owner_sessions.build_alert(
        {"label": "Chrome", "ip": "1.2.3.4"}, "telegram", "device",
        datetime(2026, 12, 21, 1, 12, tzinfo=timezone.utc), owner_id=7, zone=KYIV)
    assert "Когда: 21.12.2026 03:12 по вашему времени (Kyiv)" in text
    assert "UTC" not in text


def test_тревога_о_коде_входа_печатает_этот_же_час():
    text = account_alarm.build_alert(
        "@acc", {"kind": account_alarm.KIND_LOGIN_ATTEMPT, "at": TS},
        twofa_on=True, zone=KYIV)
    assert "03:12 по вашему времени" in text and "01:12 UTC" not in text


def test_пояс_читают_один_раз_на_список_а_не_на_строку():
    body = _func(ROOT / "services" / "account_alarm.py", "recent_events")
    assert body.index("owner_zone(pool, owner_id)") < body.index("for r in rows:")


def test_все_три_тревоги_ходят_в_одну_дверь():
    for name, fn in (("account_alarm.py", "_when"), ("session_watch.py", "_when"),
                     ("owner_sessions.py", "_when")):
        body = _func(ROOT / "services" / name, fn)
        assert "owner_time" in body, name
        assert "if zone is None:" in body, (
            name + ": без пояса обязан остаться честный UTC")


@pytest.mark.asyncio
async def test_отчёт_автозащиты_берёт_пояс_владельца():
    body = _func(ROOT / "services" / "session_watch.py", "send_guard_report")
    assert "owner_zone(pool, int(owner_id))" in body
    text = session_watch.build_guard_report(
        [("@a", {"closed": [{"device": "Chrome", "created": TS}]})], KYIV)
    assert "03:12 по вашему времени" in text


def test_обработчик_не_знает_про_пояса_а_зовёт_дверь():
    src = (ROOT / "bot" / "handlers" / "account_shield_hub.py").read_text("utf-8")
    assert "owner_sessions.details_for(pool, row" in src
    assert "owner_time" not in src, (
        "монолиту bot/handlers расти нельзя: пояс читает сам сервис")
