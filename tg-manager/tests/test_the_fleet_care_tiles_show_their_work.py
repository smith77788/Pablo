"""Плитки «Прогрев» и «Восстановление» показывают, идёт ли работа.

Обе показывали одно название. Между тем прогрев либо идёт, либо не идёт, а в
восстановлении есть застрявшие — те, кем владельцу ещё предстоит заняться.
Числа взяты из тех же источников, что у экранов: плитка, говорящая одно,
когда экран говорит другое, хуже молчащей (docs/INTENT.md, пункт 8).
"""
import re
from pathlib import Path

from tests.miniapp_source import api_function

ROOT = Path(__file__).resolve().parents[1]
CATALOG = (ROOT / "services" / "mini_app_catalog.py").read_text(encoding="utf-8")
REHAB = (ROOT / "services" / "account_rehab.py").read_text(encoding="utf-8")
VIEW = (ROOT / "mini_app" / "screens" / "catalog_counters.js").read_text(encoding="utf-8")
HTML = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def _counter(key: str) -> str:
    i = CATALOG.index('("%s"' % key)
    return _norm(CATALOG[i:i + 700])


def test_прогрев_считает_планы_живых_аккаунтов():
    tile = _counter("warmup")
    screen = _norm(api_function("health_overview"))
    # Связка с живым аккаунтом обязательна: план прогрева переживает аккаунт,
    # и без неё выходило «на прогреве 49» при 34 аккаунтах.
    for part in ("FROM account_warmup_plans wp",
                 "JOIN tg_accounts ta ON ta.id = wp.account_id",
                 "AND ta.owner_id = wp.owner_id",
                 "WHERE wp.owner_id=$1 AND wp.status='active'"):
        assert part in tile, part
        assert part in screen, "экран и плитка обязаны считать одинаково: " + part


def test_восстановление_берёт_те_же_фазы_что_и_экран():
    tile = _counter("rehab")
    assert "phase IN ('appeal','warming','recheck')" in tile
    assert "FROM account_rehab_state WHERE owner_id=$1" in tile
    # Ровно эти фазы экран складывает в «в работе».
    assert 'for p in ("appeal", "warming", "recheck")' in REHAB
    assert '"stuck"' in tile.replace("'", '"') or "phase='stuck'" in tile


def test_застрявшие_важнее_вернувшихся():
    i = VIEW.index("rehab: (c) =>")
    body = VIEW[i:i + 420]
    assert body.index("c.in_progress") < body.index("c.stuck") < body.index("c.freed")
    assert "'никого не восстанавливаем'" in body
    j = VIEW.index("warmup: (c) =>")
    assert "'прогрев не идёт'" in VIEW[j:j + 200], "ноль называется словами, а не нулём"


def test_плитки_подписаны_и_наполняются():
    assert "warmup: 'm-warmup-val'" in VIEW and "rehab: 'm-rehab-val'" in VIEW
    assert 'id="m-warmup-val"' in HTML and 'id="m-rehab-val"' in HTML
