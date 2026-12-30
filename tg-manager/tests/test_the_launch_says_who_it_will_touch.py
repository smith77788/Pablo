"""Запуск рассылки говорит, кого он тронет, ДО запуска.

Кнопка «Запустить» уходила в движок вслепую: первое честное число получателей
владелец видел в отчёте, когда аккаунты уже писали. INTENT (п. 2) требует
предпросмотра у любого массового действия.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from services import dm_audience as da

ROOT = Path(__file__).resolve().parents[1]

CAMPAIGN = {"id": 5, "owner_id": 42, "name": "Зимняя", "target_type": "bot_users",
            "target_id": 9, "status": "draft", "params": {"pace": "slow"}}


class Pool:
    """Пул, у которого спрашивают кампанию, журнал и реестр."""

    def __init__(self, row=CAMPAIGN, done=0):
        self.row, self.done, self.queries = row, done, []

    async def fetchrow(self, q, *a):
        self.queries.append(q)
        return dict(self.row) if self.row else None

    async def fetchval(self, q, *a):
        self.queries.append(q)
        return self.done

    async def fetch(self, q, *a):
        self.queries.append(q)
        return []

    async def execute(self, q, *a):
        self.queries.append(q)
        return "OK"


def _targets(monkeypatch, items, opted=None):
    from services import contact_opt_out as coo
    from services import dm_engine as de

    async def fake_targets(pool, campaign):
        assert campaign["id"] == CAMPAIGN["id"], "чужую кампанию движку не дают"
        return list(items)

    async def fake_opted(pool, owner_id, *, strict=False):
        assert strict is True, (
            "непрочитанный реестр нельзя считать пустым: движок в этом случае "
            "рассылать отказывается")
        return set(opted or [])

    monkeypatch.setattr(de, "_get_targets", fake_targets)
    monkeypatch.setattr(coo, "load_opted_out", fake_opted)


@pytest.mark.asyncio
async def test_считает_получателей_отказы_и_срок(monkeypatch):
    _targets(monkeypatch, [{"user_id": i, "username": None} for i in range(1, 6)]
             + [{"user_id": 77, "username": "stop"}], opted=["@stop"])
    got = await da.preview(Pool(done=3), 42, 5)
    assert got["targets"] == 5, "отказ в получатели не попадает"
    assert got["opted_out"] == 1
    assert got["already"] == 3, "прошлые прогоны видно до запуска"
    assert got["eta_seconds"] > 0, "срок по темпу — это и есть цена запуска"


@pytest.mark.asyncio
async def test_пустая_аудитория_это_ноль_а_не_отсутствие_ответа(monkeypatch):
    _targets(monkeypatch, [])
    got = await da.preview(Pool(), 42, 5)
    assert got["targets"] == 0 and got["eta_seconds"] == 0


@pytest.mark.asyncio
async def test_чужую_кампанию_не_показывает(monkeypatch):
    _targets(monkeypatch, [{"user_id": 1, "username": None}])
    assert await da.preview(Pool(row=None), 42, 5) is None
    q = Pool(row=None)
    await da.preview(q, 42, 5)
    assert "owner_id=$2" in q.queries[0], "кампания читается со скоупом владельца"


@pytest.mark.asyncio
async def test_непрочитанный_реестр_отказов_отменяет_предпросмотр(monkeypatch):
    from services import contact_opt_out as coo
    from services import dm_engine as de

    async def fake_targets(pool, campaign):
        return [{"user_id": 1, "username": None}]

    async def boom(pool, owner_id, *, strict=False):
        raise RuntimeError("реестр недоступен")

    monkeypatch.setattr(de, "_get_targets", fake_targets)
    monkeypatch.setattr(coo, "load_opted_out", boom)
    assert await da.preview(Pool(), 42, 5) is None, (
        "«отказов нет» без реестра — ложь в нашу пользу")


@pytest.mark.asyncio
async def test_сбой_выборки_аудитории_не_ломает_экран(monkeypatch):
    from services import dm_engine as de

    async def boom(pool, campaign):
        raise RuntimeError("нет связи")

    monkeypatch.setattr(de, "_get_targets", boom)
    assert await da.preview(Pool(), 42, 5) is None


def test_ручка_отвечает_честно_и_не_выдаёт_ноль_за_подсчёт():
    src = (ROOT / "services" / "mini_app_dm.py").read_text("utf-8")
    assert 'add_get("/api/miniapp/dm_campaign/{campaign_id}/audience"' in src
    i = src.index("async def dm_campaign_audience")
    body = src[i:i + 1400]
    assert '"ok": False' in body, "неудачный подсчёт обязан отличаться от нуля"
    assert "Unauthorized" in body and "campaign_id" in body


def test_подтверждение_запуска_называет_число_людей():
    js = (ROOT / "mini_app" / "screens" / "app_campaigns.js").read_text("utf-8")
    assert "async function _dmAudienceNote(id)" in js
    assert "askConfirm(msg + await _dmAudienceNote(id))" in js, (
        "предпросмотр должен стоять в подтверждении, а не рядом с ним")
    note = js[js.index("async function _dmAudienceNote(id)"):]
    assert "Получит сообщение" in note
    assert "Получателей сейчас НЕТ" in note, "пустой запуск надо назвать словами"
    assert "реестру «не писать»" in note
    assert "посчитать не удалось" in note, "сбой подсчёта не выдаём за ноль"
