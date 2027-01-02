"""Плитка «Здоровье» говорит состояние флота — и то же, что экран.

«34 аккаунта» не говорит, работает ли флот сейчас, а именно за этим владелец
и открывает «Здоровье». Плитка теперь называет беду: потерянные, спамблок,
пауза. Порядок строгий: из бана, деактивации и протухшей сессии аккаунт сам
не вернётся, а пауза пройдёт.

Плитка, говорящая одно, когда экран говорит другое, хуже молчащей: условия
взяты ДОСЛОВНО из health_overview (docs/INTENT.md, пункт 8 — без фальши и
путаных подписей).
"""
import re
from pathlib import Path

from tests.miniapp_source import api_function

ROOT = Path(__file__).resolve().parents[1]
CATALOG = (ROOT / "services" / "mini_app_catalog.py").read_text(encoding="utf-8")
# Тело обработчика берётся из слоя API по имени, а не из пути монолита:
# ручка переедет в свой модуль — проверка переедет с ней.
API = api_function("health_overview")
VIEW = (ROOT / "mini_app" / "screens" / "catalog_counters.js").read_text(encoding="utf-8")
HTML = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")

DEAD = ("COALESCE(acc_status,'ok')", "IN ('banned','deactivated','session_expired')")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def test_числа_плитки_совпадают_с_экраном():
    tile = _norm(CATALOG[CATALOG.index('("health"'):][:900])
    screen = _norm(API)
    for part in DEAD:
        assert part in tile
    # Те же три условия стоят и в обработчике экрана «Здоровье».
    assert _norm(" ".join(DEAD)) in screen
    assert "COALESCE(acc_status,'ok') = 'spamblock'" in tile
    assert "COALESCE(acc_status,'ok') = 'spamblock'" in screen
    assert "cooldown_until IS NOT NULL AND cooldown_until > now()" in tile
    assert "cooldown_until IS NOT NULL AND cooldown_until > now()" in _norm(screen)
    assert "FROM tg_accounts WHERE owner_id=$1" in tile, "чужой флот сюда не попадает"


def test_беда_важнее_счёта():
    i = VIEW.index("health: (c) =>")
    body = VIEW[i:i + 420]
    # Порядок: потеряно → спамблок → пауза → всё в порядке.
    assert body.index("c.dead") < body.index("c.spamblock") < body.index("c.cooling") < body.index("c.total")
    assert "'аккаунтов нет'" in body, "пустой флот называется словами, а не нулём"
    assert "' в порядке'" in body


def test_плитка_подписана_и_наполняется():
    assert "health: 'm-health-val'" in VIEW
    assert 'id="m-health-val"' in HTML
