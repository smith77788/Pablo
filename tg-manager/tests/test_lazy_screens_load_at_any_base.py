"""Ленивые экраны грузятся при любом адресе приложения.

РАЗРЫВ. Путь к ленивому модулю был записан в коде абсолютом —
`import('/miniapp/bot_delivery.js')`. Он верен ровно для одного адреса
(в бою мини-апп отдаётся из /miniapp), а при любом другом корне такой
модуль не грузится вовсе: экран показывает «Не удалось открыть
диагностику». Это не умозрительно — собственный обход экранов
(deploy/scripts/eval_miniapp.py) отдаёт приложение из корня, и 31 ленивый
кусок там молча не открывался: ошибки на этих экранах наш визуальный
контроль не видел.

ВТОРОЙ РАЗРЫВ, найден тем же днём. Первая правка считала путь от папки
скрипта («../имя»). Для отдельного файла screens/*.js это верно, но в боевой
ленивой сборке (services/miniapp_lazy.py) часть кода экранов ВСТАВЛЕНА в саму
страницу: там «../имя» считается от /miniapp/ и уходит на уровень выше, за
пределы приложения. Поймала это браузерная проверка каталога ботов
(deploy/scripts/check_owned_bot_catalog_dom.mjs): список ботов переставал
рисоваться вовсе, и без единой ошибки в консоли.

Теперь путь в screens/*.js считается от базы документа
(`new URL('имя', document.baseURI)`) — он верен и в отдельном файле, и
вставленным в страницу, и при любом корне приложения. В самих ES-модулях —
от import.meta.url.

Замыслы 3, 8 и 11 docs/INTENT.md.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "mini_app"

_ABS = re.compile(r"""['"]/miniapp/""")


def _files():
    yield ROOT / "index.html"
    for p in sorted(ROOT.rglob("*.js")):
        if "vendor" not in p.parts:
            yield p


def test_ni_odnogo_absolyutnogo_puti_v_kode_ekranov():
    bad = {}
    for p in _files():
        hits = [line.strip()[:120] for line in p.read_text("utf-8").splitlines()
                if _ABS.search(line)]
        if hits:
            bad[str(p.relative_to(ROOT))] = hits
    assert not bad, (
        "путь, записанный абсолютом, верен ровно для одного адреса "
        "приложения:\n" + "\n".join(f"{k}: {v}" for k, v in bad.items()))


def test_ekrany_schitayut_put_ot_bazy_dokumenta():
    """Ни одного относительного пути в screens/*.js: код бывает вставлен в страницу."""
    bad = []
    for p in sorted((ROOT / "screens").glob("*.js")):
        src = p.read_text("utf-8")
        for m in re.finditer(r"import\((['\"])([^'\"]+)\1", src):
            if m.group(2).startswith("."):
                bad.append(f"{p.name}: {m.group(2)}")
        for m in re.finditer(r"(['\"])\.\./[^'\"]+\1", src):
            bad.append(f"{p.name}: {m.group(0)}")
    assert not bad, (
        "путь от папки скрипта неверен, когда код экрана вставлен в страницу "
        "ленивой сборкой: " + "; ".join(bad))


def test_kazhdyi_lenivyi_import_schitaetsya_ot_bazy():
    """Все динамические импорты экранов — через document.baseURI."""
    seen = 0
    for p in sorted((ROOT / "screens").glob("*.js")):
        src = p.read_text("utf-8")
        for m in re.finditer(r"import\(([^)]*)", src):
            arg = m.group(1)
            if "new URL(" in arg:
                assert "document.baseURI" in arg, f"{p.name}: {arg[:80]}"
                seen += 1
    assert seen >= 25, seen


def test_modul_znaet_svoi_adres_sam():
    src = (ROOT / "queue_notifications_view.js").read_text("utf-8")
    assert "new URL('compact_queue_views.css', import.meta.url)" in src, (
        "у ES-модуля есть import.meta.url — выдумывать корень не нужно")


def test_stranitsa_schitaet_ot_bazy_dokumenta():
    src = (ROOT / "index.html").read_text("utf-8")
    assert src.count("import(new URL('") == 4, (
        "встроенные скрипты страницы считают путь от document.baseURI")
    for name in ("queue_notifications_view.js", "geo_plan_counters_view.js",
                 "operation_review.js", "factory_confirm.js"):
        assert f"import(new URL('{name}', document.baseURI))" in src, name
