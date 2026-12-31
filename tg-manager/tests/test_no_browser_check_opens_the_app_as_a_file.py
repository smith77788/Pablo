"""Браузерные проверки открывают приложение по HTTP, а не файлом.

Под `file://` динамический `import()` отказывает по CORS: ленивый кусок
экрана не грузится, и проверка меряет пустоту, называя её чистой. Так и
вышло — смоук экранов и проверка скудных данных числили падающими
openPlanner и loadFactoryLaunchGuard, хотя в бою они работают, а остальные
ленивые куски у них не грузились вовсе и молча не измерялись.

Боевой сервер отдаёт приложение по HTTP, поэтому и стенд обязан.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_FILE_URL = re.compile(r"goto\(\s*'file://")


def _harnesses() -> list[Path]:
    out = [p for p in sorted((ROOT / "deploy" / "scripts").glob("*.mjs"))]
    out += [p for p in sorted((ROOT / "tests" / "js").glob("*.mjs"))]
    return out


def test_harnesses_are_found() -> None:
    files = _harnesses()
    assert len(files) > 100, len(files)


def test_the_whole_app_is_never_opened_as_a_file() -> None:
    bad = []
    for path in _harnesses():
        src = path.read_text(encoding="utf-8")
        for m in _FILE_URL.finditer(src):
            line = src[m.start():src.find("\n", m.start())]
            if "index.html" in line or "mini_app" in line:
                bad.append(f"{path.name}: {line.strip()[:100]}")
    assert not bad, (
        "страница приложения открыта файлом — ленивые куски не загрузятся, и "
        "замер по таким экранам ничего не значит: " + "; ".join(bad))


def test_the_two_harnesses_use_the_shared_server() -> None:
    for name in ("deploy/scripts/screens_smoke.mjs", "tests/js/miniapp_sparse_data.mjs"):
        src = (ROOT / name).read_text(encoding="utf-8")
        assert "startStaticServer" in src, name
        assert "site.origin + '/index.html'" in src, name
        assert "site.close()" in src, name
    server = (ROOT / "deploy" / "scripts" / "_static_server.mjs").read_text(encoding="utf-8")
    # Выход за пределы каталога закрыт: стенд не отдаёт чужие файлы.
    assert "res.writeHead(403)" in server
