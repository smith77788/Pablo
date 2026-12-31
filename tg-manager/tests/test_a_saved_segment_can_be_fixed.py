"""Сохранённый сегмент можно переименовать и переписать его отбор.

РАЗРЫВ. У сегмента было два конца жизни: создать и удалить. Опечатку в
названии массовой аудитории («Написать» по сегменту — это массовая
отправка) и отбор, который перестал подходить, владелец мог исправить
только «удалить и сохранить заново»: сегмент терялся везде, где на него
уже ссылались, а список обрастал одноимёнными копиями.

Замыслы 3, 8 и 10 docs/INTENT.md.
"""
from __future__ import annotations

import inspect

import pytest

from services.contacts_hub import repository as repo
from tests.miniapp_source import api_function, js_function


class _FakePool:
    """Пул, который помнит запись и отдаёт строку при чтении."""

    def __init__(self, row=None):
        self.sql: list[str] = []
        self.params: list[tuple] = []
        self.row = row

    async def execute(self, q, *a):
        self.sql.append(q)
        self.params.append(a)
        return "UPDATE 1"

    async def fetchrow(self, q, *a):
        self.sql.append(q)
        return self.row


def _run(coro):
    import asyncio
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_otvet_eto_to_chto_lezhit_v_baze():
    pool = _FakePool({"id": 7, "name": "Из базы", "filters": '{"city": "Киев"}'})
    saved = _run(repo.update_segment(pool, 1, 7, name="Что прислал экран"))
    assert saved == {"id": 7, "name": "Из базы", "filters": {"city": "Киев"}}
    assert any("SELECT id, name, filters" in q for q in pool.sql), (
        "без перечитывания ответ описывал бы не то, что сохранилось")


def test_propavshii_segment_eto_otkaz_a_ne_sokhraneno():
    pool = _FakePool(None)
    assert _run(repo.update_segment(pool, 1, 7, name="Новое")) is None
    fn = api_function("uch_segment_update")
    assert "Сегмент не найден — возможно, он удалён" in fn and "404" in fn


def test_chuzhoi_segment_ne_tronut():
    pool = _FakePool({"id": 7, "name": "x", "filters": {}})
    _run(repo.update_segment(pool, 42, 7, name="Новое"))
    assert all("owner_id=$2" in q for q in pool.sql), pool.sql


def test_pustoe_imya_i_pustoi_zapros_otkazyvayut():
    pool = _FakePool({"id": 7, "name": "x", "filters": {}})
    with pytest.raises(ValueError):
        _run(repo.update_segment(pool, 1, 7, name="   "))
    with pytest.raises(ValueError):
        _run(repo.update_segment(pool, 1, 7))
    assert not pool.sql, "отказ не должен ничего записывать"
    fn = api_function("uch_segment_update")
    assert "except ValueError as exc:" in fn and "400" in fn


def test_otbor_chistitsya_toi_zhe_dveryu_chto_i_pri_sokhranenii():
    src = inspect.getsource(repo.update_segment)
    assert "_clean_filters(filters or {})" in src, (
        "второй разбор фильтров означал бы два разных сегмента с одним id")
    fn = api_function("uch_segment_update")
    assert "_segment_filters(body.get(\"filters\"))" in fn


def test_ekran_umeet_pereimenovat_i_perepisat():
    ren = js_function("renameSavedSegment")
    assert "askPrompt('Новое название сегмента', {value: current || ''})" in ren
    assert "openSavedSegments()" in ren, "список обязан показать новое имя"
    save = js_function("saveCurrentSegment")
    assert "askChoice('Куда сохранить срез'" in save
    assert "Переписать отбор сегмента" in save, (
        "перезапись отбора — это согласие владельца, а не молчаливая замена")
    assert "Прежний отбор: " in save, "что именно заменяется, видно ДО тапа"
    assert "/update" in save and "/segments/save" in save
