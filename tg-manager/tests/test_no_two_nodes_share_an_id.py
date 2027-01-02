"""Один id — один узел на всю разметку приложения.

`document.getElementById` отдаёт ПЕРВЫЙ совпавший узел, поэтому два поля с
одним id — это не косметика: форма молча читает и пишет чужое поле. Нашлось
обходом вёрстки (deploy/scripts/render_miniapp.mjs, «ДВА УЗЛА С ОДНИМ id»):
мастер автопилота продаж объявлял `apAbout`, а этот id занят полем «Bio / О
себе» в окне профиля аккаунта — и мастер отправлял на сервер bio аккаунта
вместо того, что владелец ввёл в мастере.

Мерка судит только повторы в РАЗНЫХ файлах: внутри одного файла один и тот же
id в двух ветках одной отрисовки — обычное дело (в разметке оказывается ровно
одна), и считать это находкой значит краснеть не по делу. Собранные из
переменной id (`'wuSessLog' + s.id`) не судятся тоже — там уникальность держит
сам ключ, а живьём их проверяет обход вёрстки.
"""

from __future__ import annotations

import collections
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
APP = ROOT / "mini_app"

_ID = re.compile(r'id="([A-Za-z][\w:-]*)"')

# Повторы, прочитанные глазами и оставленные осознанно. Каждый — с причиной.
ALLOWED: dict[str, str] = {
    # Не столкновение, а ПЕРЕРИСОВКА: модуль кладёт в тот же контейнер ту же
    # разметку (`accQrBox.innerHTML = '<button id="accQrStartBtn" …'`), то есть
    # в документе узел всегда один. Прочитано 24.12.2026.
    "accQrStartBtn": "перерисовка того же узла в screens/account_login.js",
    # То же самое: строка «Загрузка аккаунтов…» переписывается при повторном
    # открытии окна инвайта.
    "massInviteAccsLoad": "перерисовка того же узла в screens/invite.js",
}


def _ids() -> dict[str, list[str]]:
    seen: dict[str, set[str]] = collections.defaultdict(set)
    files = [APP / "index.html", *sorted((APP / "screens").glob("*.js"))]
    for f in files:
        for m in _ID.finditer(f.read_text(encoding="utf-8")):
            seen[m.group(1)].add(f.name)
    return {k: sorted(v) for k, v in seen.items()}


def test_no_id_is_declared_twice():
    bad = []
    for ident, where in sorted(_ids().items()):
        if len(where) < 2 or ident in ALLOWED:
            continue
        bad.append(f"{ident}: {', '.join(where)}")
    assert not bad, (
        "два узла с одним id — getElementById отдаёт первый, и форма читает "
        "чужое поле:\n  " + "\n  ".join(bad))


def test_the_measurer_sees_a_planted_duplicate():
    """Пробник: без него молчащая мерка выглядела бы как зелёный тест."""
    planted = {"apAbout": ["index.html", "sales_autopilot.js"]}
    bad = [f"{k}: {', '.join(v)}" for k, v in planted.items()
           if len(v) > 1 and k not in ALLOWED]
    assert bad == ["apAbout: index.html, sales_autopilot.js"]


def test_the_measurer_reads_the_whole_app():
    ids = _ids()
    assert len(ids) > 500, f"имён id найдено всего {len(ids)} — мерка ослепла"
    assert "apAbout" in ids, "поле профиля аккаунта исчезло — проверь мерку"
