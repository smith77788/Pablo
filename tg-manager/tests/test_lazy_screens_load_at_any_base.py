"""Ленивые экраны грузятся при любом адресе приложения.

РАЗРЫВ. Путь к ленивому модулю был записан в коде абсолютом —
`import('/miniapp/bot_delivery.js')`. Он верен ровно для одного адреса
(в бою мини-апп отдаётся из /miniapp), а при любом другом корне такой
модуль не грузится вовсе: экран показывает «Не удалось открыть
диагностику». Это не умозрительно — собственный обход экранов
(deploy/scripts/eval_miniapp.py) отдаёт приложение из корня, и 31 ленивый
кусок там молча не открывался: ошибки на этих экранах наш визуальный
контроль не видел.

Теперь путь считается от адреса самого скрипта (screens/*.js лежат в
подпапке, поэтому «../имя»), от адреса модуля (import.meta.url) или от
базы документа — так же, как уже грузятся сами screens/*.js
(<script src="screens/…">).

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


def test_ekrany_schitayut_put_ot_svoei_papki():
    """screens/*.js лежат в подпапке — значит «../имя», а не «./имя»."""
    for p in sorted((ROOT / "screens").glob("*.js")):
        for m in re.finditer(r"import\((['\"])([^'\"]+)\1", p.read_text("utf-8")):
            spec = m.group(2)
            if spec.startswith("."):
                assert spec.startswith("../"), f"{p.name}: {spec}"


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
