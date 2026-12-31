"""Сохранённый вид можно переименовать и переписать.

Вид списка ресурсов («Мёртвые RU», «Новые на прогреве») можно было только
создать и удалить. Переименовать — никак, а переписать — лишь набрав ПРЕЖНЕЕ
имя точь-в-точь: сохранение перетирает одноимённый (ON CONFLICT). Владелец с
десятком видов этого не помнит, и рядом с «Мёртвые RU» заводился второй
«Мёртвые ру». Замыслы 3, 8 и 10 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_saved_views.py").read_text(encoding="utf-8")
JS = (ROOT / "mini_app" / "screens" / "fleet_tools.js").read_text(encoding="utf-8")


def test_the_route_exists() -> None:
    assert 'app.router.add_post("/api/miniapp/views/{view_id}/update", views_update)' in API


def test_the_owner_scope_is_in_every_statement() -> None:
    """Чужой вид не читается, не меняется и не называется существующим."""
    body = API[API.index("async def views_update"):API.index("async def views_delete")]
    assert "WHERE id=$1 AND owner_id=$2" in body
    assert body.count("owner_id=$1") >= 1
    assert "AND id<>$4" in body          # занятое имя ищем среди ЧУЖИХ видов владельца


def test_a_busy_name_is_refused_not_merged() -> None:
    body = API[API.index("async def views_update"):API.index("async def views_delete")]
    assert '_err("Вид с таким именем уже есть", 409)' in body
    # Молчаливое слияние двух видов было бы потерей: имя занято — так и скажем.
    assert "DO UPDATE" not in body


def test_nothing_to_change_is_an_honest_refusal() -> None:
    body = API[API.index("async def views_update"):API.index("async def views_delete")]
    assert '"Нечего менять: ни имени, ни среза"' in body
    assert '"Вид не найден — возможно, он удалён"' in body


def test_the_same_lock_as_saving() -> None:
    """Проверка занятости имени и запись — под тем же замком, что и сохранение."""
    body = API[API.index("async def views_update"):API.index("async def views_delete")]
    assert 'f"saved_views:{uid}:{kind}"' in body
    assert "pg_advisory_xact_lock" in body


def test_the_chip_offers_both_ways() -> None:
    assert "fleetViewEdit" in JS
    assert "'/api/miniapp/views/' + id + '/update'" in JS
    assert "'✏️ Переименовать'" in JS and "'🔄 Переписать текущим срезом'" in JS
    # Переписывание необратимо — спрашиваем прямо.
    assert "Прежний срез не вернуть" in JS
    assert "aria-label=\"Изменить вид" in JS


def test_the_rename_does_not_send_an_unchanged_name() -> None:
    """Пустое и прежнее имя — не запрос к серверу, а ничего."""
    i = JS.index("async function fleetViewEdit")
    body = JS[i:JS.index("async function fleetViewDelete")]
    assert "name.trim() === v.name) return;" in body
