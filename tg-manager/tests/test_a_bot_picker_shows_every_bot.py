"""Выпадашки ботов берут весь парк, а не серверную сотню по умолчанию.

РАЗРЫВ. `/api/miniapp/bots` без `limit` отдаёт 500 строк — это умолчание
ручки, а не размер парка. Четырнадцать экранов звали её ровно так: аудитория
по ботам, рассылки, операции, присутствие, сеть ботов, приглашения,
клонирование, планировщик, виджеты, флуд-страж, продавец и другие. У
владельца с парком больше умолчания бот за этой границей не показывался в
выпадашке вовсе, и причина нигде не называлась — ровно та беда, которую в
этом продукте уже чинили выпадашкам прокси (PROXY_PICK_LIMIT).

Остальные расходились числами: кто 500, кто 5000.

ЧТО ТЕПЕРЬ. Один BOT_PICK_LIMIT, равный настоящему потолку ручки (5000), на
всех выпадашках. Список ботов (`bots_list.js`) живёт своими страницами с
«Загрузить ещё» и серверным поиском — он здесь ни при чём.
"""
from __future__ import annotations

import re

from tests.miniapp_source import miniapp_everything, miniapp_html

SRC = miniapp_everything()


def _calls() -> list[str]:
    """Каждое обращение к списку ботов — куском строки запроса."""
    return [m.group(0) for m in re.finditer(
        r"""api\(\s*['"]/api/miniapp/bots(?:\?|['"])[^)]{0,80}""", SRC)]


def test_the_picker_never_takes_the_server_default():
    bare = [c for c in _calls() if "limit" not in c]
    assert not bare, (
        "список ботов берётся без лимита — сервер отдаст свои 200 и выдаст их "
        f"за весь парк: {bare}")


def test_nobody_asks_for_more_than_the_handle_gives():
    cap = 5000
    asked = [int(m) for m in re.findall(
        r"/api/miniapp/bots\?limit=(\d+)", SRC)]
    over = [n for n in asked if n > cap]
    assert not over, (
        f"просят больше потолка ручки ({cap}): {over} — число обещает то, "
        "чего сервер не даёт")


def test_the_limit_has_one_name():
    assert "const BOT_PICK_LIMIT = 5000;" in miniapp_html(), (
        "потолок выпадашек ботов потерял единственное имя")
    used = [c for c in _calls() if "BOT_PICK_LIMIT" in c]
    assert len(used) >= 10, (
        f"через общее имя ходит лишь {len(used)} выпадашек — остальные снова "
        "разойдутся по своим числам")


def test_the_handle_really_caps_at_that_number():
    """Имя врёт, если ручка отдаёт другое. Читаем сам обработчик."""
    import pathlib
    src = (pathlib.Path(__file__).resolve().parents[1]
           / "services" / "mini_app_bots.py").read_text(encoding="utf-8")
    m = re.search(r"max_val=(\d+)\)[^)]*\|\|\s*\d+,\s*(\d+)\)", src)
    caps = set(re.findall(r"max_val=(\d+)", src))
    assert "5000" in caps, (
        f"потолок ручки ботов изменился ({caps or m}) — BOT_PICK_LIMIT стал "
        "неправдой")
