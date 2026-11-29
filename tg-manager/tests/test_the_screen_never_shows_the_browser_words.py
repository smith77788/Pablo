"""Текст исключения на экран не попадает: его пишет браузер, и по-английски.

РАЗРЫВ. На сервере этот класс закрыт дважды — общей дверью `_err`/`_owner_ru`
и (29.11.2026) сторожем на отказы, которые ручка форвардит от движка. А во
фронте та же дыра осталась открытой с другой стороны: исключение рождается в
БРАУЗЕРЕ, и `e.message` у него — «Failed to fetch», «NetworkError when
attempting to fetch resource», «The operation was aborted». Сервер к такому
тексту не причастен, перевести его может только фронт.

Для этого есть `errRu(e, fallback)`: русское тело исключения он пропускает как
есть, английское заменяет понятной фразой, а само английское уводит в консоль,
чтобы разбор не потерялся. На экране «Массовый инвайт» — ядро продукта — шесть
мест обходили её и печатали слова браузера владельцу: аккаунты-инвайтеры,
история запусков, список каналов, чтение файла, отток и общий toast.

ЧТО МЕРКА СЧИТАЕТ НАХОДКОЙ. Только `.message` у переменной ИСКЛЮЧЕНИЯ (`e`,
`err`, `error`, `exc`, `reason`) в строке, которая что-то показывает. Поле
`message` в ОТВЕТЕ сервера (`r.message`, `d.message`) — не находка: его писали
по-русски на сервере, и показывать его правильно. Разница именно в источнике
текста, а не в имени поля, поэтому измеритель смотрит на имя переменной.

ПРОБНИКИ ниже проверяют обе стороны: заведомо больную строку мерка обязана
поймать, ответ сервера и вызов через `errRu` — пропустить.
"""
from __future__ import annotations

import glob
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]

# Переменная исключения — только эти имена. `r`, `d`, `res`, `j` — это ответ.
_EXC = re.compile(r"(?<![\w.])(?:e|err|error|exc|reason)(?:\?)?\.message\b")
# Строка показывает текст владельцу.
_SHOWS = re.compile(r"txt\(|toast\(|innerHTML|\bempty\(|SetNote\(|textContent|errHtml\(")


def _files() -> list[pathlib.Path]:
    return ([pathlib.Path(p) for p in sorted(
        glob.glob(str(ROOT / "mini_app" / "screens" / "*.js")))]
        + [ROOT / "mini_app" / "index.html"])


def _findings() -> list[str]:
    out = []
    for path in _files():
        for num, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if ".message" not in line:
                continue
            # Переброс исключения дальше — не показ: текст уйдёт в errRu выше.
            if "new Error(" in line:
                continue
            # Само тело errRu: там `.message` и читают.
            if "function errRu" in line or "const msg = (e && e.message)" in line:
                continue
            if _EXC.search(line) and _SHOWS.search(line):
                out.append(f"{path.name}:{num}: {line.strip()[:120]}")
    return out


def test_the_measure_sees_a_sick_line_and_spares_a_healthy_one():
    sick = "if (el) el.innerHTML = errHtml(e.message, 'loadInviteRetention()');"
    server = "toast(d && d.message ? ('⏸ '+d.message) : '⏸ Операция на паузе');"
    healthy = "txt('x', empty('⚠️', 'Не вышло', errRu(e, 'Повторите позже')));"
    rethrow = "} catch(e) { throw new Error((e && e.message) || 'Нет соединения'); }"
    assert _EXC.search(sick) and _SHOWS.search(sick), "мерка не видит больную строку"
    assert not _EXC.search(server), "ответ сервера принят за текст исключения"
    assert not _EXC.search(healthy), "вызов errRu принят за показ исключения"
    assert "new Error(" in rethrow, "переброс обязан оставаться разрешённым"


def test_the_measure_reads_the_whole_front():
    files = _files()
    assert len(files) > 50, f"файлов фронта прочитано {len(files)} — мало"
    whole = sum(len(p.read_text(encoding="utf-8")) for p in files)
    assert whole > 1_000_000, "фронт прочитан не целиком"


def test_no_screen_prints_the_exception_text():
    bad = _findings()
    assert not bad, (
        "эти строки показывают владельцу слова браузера («Failed to fetch»); "
        "оберните исключение в errRu(e, '<что делать>'):\n  " + "\n  ".join(bad))
