"""Каждый файл фронта разбирается целиком: сторож «съеденной скобки».

НАХОДКА (своя, дорогая). Правка экрана съела одну закрывающую скобку, и
`mini_app/screens/sales_manager.js` перестал разбираться ЦЕЛИКОМ: ни одного
обработчика из него в браузере больше не существовало. Питоновские сторожа
этого не видят — для них это текст, в котором все нужные строки на месте;
браузерная проверка показала сначала «ЗАКРЫТО» в шапке, потом «МЁРТВАЯ
КНОПКА openSalesManager()», и ни один симптом не назвал причину. Chromium в
CI нет, значит такая поломка доезжает до продакшена.

Проверяем настоящим разбором (`node --check`), а не похожестью строк: своего
парсера JavaScript у нас нет, а «баланс скобок на глаз» даёт ложные срабатывания
на шаблонных строках и регулярных выражениях. Если node в окружении нет, тест
ЧЕСТНО пропускается: выдавать непроверенное за проверенное нельзя.

Замысел 8 docs/INTENT.md: экран без работающего кода — это не «готово».
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FRONT = ROOT / "mini_app"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(
    not NODE, reason="нужен node: разбор фронта проверяется настоящим парсером")


def _files() -> list[Path]:
    return sorted(FRONT.rglob("*.js"))


def _parses(source: str, mode: str) -> tuple[bool, str]:
    done = subprocess.run([NODE, "--check", f"--input-type={mode}", "-"],
                          input=source, text=True, capture_output=True, timeout=60)
    return done.returncode == 0, (done.stderr or "").strip()


def _check(source: str, name: str) -> str:
    """Пусто, если файл разбирается. Часть фронта — модули, часть — скрипты.

    Какой именно файл чем является, решает загрузчик, а не этот тест, поэтому
    годится любой из двух разборов: иначе сторож ругался бы на `export`, а не
    на поломку.
    """
    ok, err = _parses(source, "commonjs")
    if ok:
        return ""
    ok_mod, err_mod = _parses(source, "module")
    if ok_mod:
        return ""
    tail = [ln for ln in (err or err_mod).splitlines()
            if ln.strip() and "Warning:" not in ln and "trace-warnings" not in ln]
    return f"{name}: " + " | ".join(tail[:4])


def test_все_файлы_фронта_разбираются() -> None:
    files = _files()
    assert len(files) > 50, "файлы фронта не нашлись — сторож проверял бы пустоту"
    broken = [m for m in (_check(p.read_text("utf-8"), str(p.relative_to(ROOT)))
                          for p in files) if m]
    assert not broken, "файлы фронта не разбираются:\n" + "\n".join(broken)


def test_встроенные_скрипты_index_html_разбираются() -> None:
    html = (FRONT / "index.html").read_text("utf-8")
    blocks = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html,
                        re.S | re.I)
    assert blocks, "во встроенных скриптах index.html ничего не нашлось"
    broken = [m for m in (_check(b, f"index.html, скрипт {i + 1}")
                          for i, b in enumerate(blocks)) if m]
    assert not broken, "встроенные скрипты не разбираются:\n" + "\n".join(broken)


def test_сторож_ловит_съеденную_скобку() -> None:
    """Регресс: без этой проверки поломка проходила молча."""
    good = "function a() {\n  if (1) {\n    return 2;\n  }\n}\n"
    assert _check(good, "ровный") == ""
    eaten = "function a() {\n  if (1) {\n    return 2;\n}\n"
    assert _check(eaten, "съеденная скобка"), "сторож обязан это заметить"
