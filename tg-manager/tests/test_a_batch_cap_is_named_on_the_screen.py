"""Потолок пачки назван НА ЭКРАНЕ, а не только в отказе сервера.

Класс один и тот же у всех массовых окон: сервер держит потолок на размер
пачки и отбивает ВЕСЬ запрос, если он превышен («За раз — не больше N»).
Экран, который о потолке молчит, превращает это в худший из возможных
порядков: владелец собирает список (а иногда его подставляет кнопка
«Разведать все» или «Выбрать всё»), жмёт запуск и получает отказ целиком —
уже после работы, и без подсказки, сколько лишних убрать.

Сторож требует, чтобы у каждого серверного потолка пачки было ТО ЖЕ число во
фронте. Разойдутся — экран начнёт обещать прогон, который сервер отобьёт,
либо запрещать разрешённый.

Реестр ниже перечислен руками, поэтому рядом стоит пробник: он ищет в
обработчиках саму формулу отказа и требует, чтобы каждая найденная была в
реестре. Перечисление без такого пробника молча отстаёт от кода — этим
кончился не один измеритель в этом репозитории.
"""

from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
from tests.miniapp_source import miniapp_everything  # noqa: E402

# Весь исходник приложения: экраны вынесены в screens/*.js, и искать потолок
# в одном монолите значит ослепнуть после очередного выноса.
FRONT = miniapp_everything()

# серверная константа → имя константы во фронте, где то же число видно владельцу
CAPS = {
    "_CLEANER_MAX_ACCOUNTS": "CLEANER_MAX_ACCS",
    "_AD_INTEL_BATCH": "AD_INTEL_BATCH",
    "_EXPORT_SLICE_CAP": "UCH_EXPORT_CAP",
    "_WARMUP_MANY_MAX": "WARMUP_MANY_MAX",
    "_MAX_VERIFY": "LIFECYCLE_VERIFY_MAX",
}


def _server_caps() -> dict[str, int]:
    out: dict[str, int] = {}
    for f in sorted((ROOT / "services").glob("mini_app*.py")):
        for m in re.finditer(r"^\s*(_[A-Z_]+)\s*=\s*(\d+)\s*$", f.read_text(encoding="utf-8"), re.M):
            if m.group(1) in CAPS:
                out[m.group(1)] = int(m.group(2))
    return out


def test_every_known_cap_has_the_same_number_on_the_screen():
    srv = _server_caps()
    missing = [k for k in CAPS if k not in srv]
    assert not missing, f"потолок пропал с сервера: {missing} — проверь измеритель"
    for name, n in srv.items():
        front = re.search(CAPS[name] + r"\s*=\s*(\d+)", FRONT)
        assert front, f"экран не знает потолка {name}"
        assert int(front.group(1)) == n, (
            f"{name}: сервер {n}, экран {front.group(1)} — экран обещает не то, "
            "что проверит сервер")


def test_the_registry_does_not_lag_behind_the_code():
    """Пробник: каждая формула «За раз — не больше N» обязана быть в реестре."""
    found = set()
    for f in sorted((ROOT / "services").glob("mini_app*.py")):
        src = f.read_text(encoding="utf-8")
        for m in re.finditer(r"За раз[^\"']*?\{(_[A-Z_]+)\}", src):
            found.add(m.group(1))
    unknown = sorted(found - set(CAPS))
    assert not unknown, (
        "у этих потолков нет числа на экране (или их забыли внести в реестр): "
        + ", ".join(unknown))
    assert found, "формула отказа исчезла — пробник ослеп, проверь измеритель"
