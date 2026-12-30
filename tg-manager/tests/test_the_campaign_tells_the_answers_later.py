"""Итог по ответам приходит через несколько дней (круг 35, улучшение 13).

Сообщение о завершении кампании говорило «отправлено 2 000, ошибок 40» — про
работу, а не про результат. Ответили ли на рассылку, владелец узнавал, только
если сам вспоминал открыть отчёт.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from services import campaign_reply_digest as crd

ROOT = Path(__file__).resolve().parents[1]


def _func(path: Path, name: str) -> str:
    src = path.read_text("utf-8")
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return "\n".join(src.splitlines()[node.lineno - 1:node.end_lineno])
    raise AssertionError(name + " исчезла из " + path.name)


def test_нечего_мерить_значит_нет_сообщения():
    assert crd.digest_text("Весна", {"measured": 0, "replied": 0}) is None, (
        "«мы ничего не смогли измерить» занимает место и не несёт решения")


def test_итог_называет_и_измеренное_и_неизвестное():
    txt = crd.digest_text("Весна", {"measured": 40, "replied": 10, "share": 25.0,
                                    "unknown": 15})
    assert "Ответили: <b>10</b> из 40" in txt
    assert "Доля ответов: <b>25.0%</b>" in txt
    assert "Ещё 15 отправок" in txt and "неизвестен" in txt


def test_доли_может_не_быть_и_строки_тогда_нет():
    txt = crd.digest_text("Весна", {"measured": 25, "replied": 1, "share": None})
    assert "Доля ответов" not in txt and "Ответили: <b>1</b> из 25" in txt


def test_имя_кампании_экранируется():
    txt = crd.digest_text("<b>хак</b>", {"measured": 30, "replied": 1, "share": 3.3})
    assert "&lt;b&gt;хак&lt;/b&gt;" in txt and "<b>хак</b>" not in txt


def test_вердикт_по_вариантам_попадает_в_итог():
    from services import dm_variants

    variants = dm_variants.compare([
        {"variant": 0, "sent": 100, "measured": 100, "replied": 20},
        {"variant": 1, "sent": 100, "measured": 100, "replied": 10}])
    txt = crd.digest_text("Весна", {"measured": 200, "replied": 30, "share": 15.0},
                          variants)
    assert "вариант A" in txt


def test_отметка_ставится_одним_запросом_и_не_задваивает():
    assert "FOR UPDATE SKIP LOCKED" in crd._CLAIM_SQL
    assert "replies_reported_at IS NULL" in crd._CLAIM_SQL
    assert "UPDATE dm_campaigns c SET replies_reported_at = now()" in crd._CLAIM_SQL
    assert "RETURNING c.id, c.owner_id, c.name" in crd._CLAIM_SQL
    assert f"INTERVAL '{crd.REPORT_AFTER_DAYS} days'" in crd._CLAIM_SQL
    assert crd.REPORT_AFTER_DAYS >= 3, "сразу после рассылки отвечать ещё некому"
    assert f"sent_count >= {crd.MIN_SENT}" in crd._CLAIM_SQL


def test_очередь_не_взяла_значит_пробуем_снова():
    body = _func(ROOT / "services" / "campaign_reply_digest.py", "deliver_due")
    assert "notify_outbox.enqueue(pool, owner_id, PREF, text)" in body
    assert "SET replies_reported_at = NULL WHERE id = $1" in body
    assert "if text is None:" in body and "continue" in body


def test_колонка_и_цикл_подключены():
    sql = (ROOT / "schema_v701_campaign_reply_digest.sql").read_text("utf-8")
    assert "ADD COLUMN IF NOT EXISTS replies_reported_at" in sql
    main = (ROOT / "main.py").read_text("utf-8")
    assert "campaign_reply_digest" in main and "_reply_digest.run" in main


@pytest.mark.asyncio
async def test_сбой_расчёта_не_роняет_обход():
    class _Pool:
        async def fetch(self, *a, **k):
            return [{"id": 1, "owner_id": 7, "name": "Весна"}]

        async def fetchrow(self, *a, **k):
            raise RuntimeError("база недоступна")

        async def execute(self, *a, **k):
            return "UPDATE 1"

    assert await crd.deliver_due(_Pool()) == 0
