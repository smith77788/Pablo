"""Удаление спрашивает раньше, чем удаляет.

Мини-апп владелец держит в телефоне, и корзина у него стоит в строке списка —
рядом с «открыть». Промах пальцем стоит клиентской карточки, воронки, рабочего
процесса или целой экосистемы: восстановления у этих записей нет, сервер
удаляет по-настоящему. Поэтому правило без исключений: функция, отправляющая
разрушающий запрос, сначала спрашивает.

Подтверждение в приложении своё — `confirmDelete(что, строка)` поверх
`askConfirm`, который зовёт `tg.showConfirm` и опускается на `window.confirm`
там, где клиент его не умеет. Первый обход этой проверки искал `confirm(` и
объявил 39 обработчиков беззащитными: имени приложения он не знал, а все 39
спрашивают. Отсюда здесь список имён, а не одна догадка.

Разрешён ровно один обход: функция может не спрашивать сама, если спрашивают
ВСЕ, кто её зовёт, — так устроены `deleteAr` и `doDeleteAr`. Но если она висит
прямо на нажатии в разметке, никакой звонящий её не прикроет.
"""
from __future__ import annotations

import pathlib
import re

MINI = pathlib.Path(__file__).resolve().parent.parent / "mini_app"
_FN = re.compile(r"^(?:async )?function ([A-Za-z_$][\w$]*)\s*\(", re.M)
# Имена подтверждений — именно приложения, а не обобщённый `confirm(`.
_ASKS = re.compile(r"(confirmDelete|askConfirm|showConfirm|\bconfirm\()")
# Разрушающий путь: удаление бывает и методом POST.
_PATH = re.compile(
    r"""['"`][^'"`]*/(?:delete|remove|clear|purge|reset|wipe|revoke|unlink|detach)[^'"`]*['"`]""",
    re.I,
)
_DELETE = re.compile(r"""method: *['"]DELETE['"]""")


def _files() -> list[pathlib.Path]:
    return sorted((MINI / "screens").glob("*.js")) + [MINI / "index.html"]


def _bodies() -> dict[str, tuple[str, str]]:
    """Имя функции → (файл, тело до следующего объявления)."""
    out: dict[str, tuple[str, str]] = {}
    for path in _files():
        src = path.read_text(encoding="utf-8")
        marks = list(_FN.finditer(src))
        for i, m in enumerate(marks):
            end = marks[i + 1].start() if i + 1 < len(marks) else len(src)
            out[m.group(1)] = (path.name, src[m.start():end])
    return out


def _destructive(body: str) -> bool:
    if _DELETE.search(body):
        return True
    return bool(_PATH.search(body) and re.search(r"method: *['\"]POST['\"]", body))


def _wired_to_a_tap(name: str) -> bool:
    """Висит ли имя прямо на нажатии в разметке."""
    pat = re.compile(r"on(?:click|change)=[\"'][^\"']*(?<![\w$.])" + re.escape(name) + r"\s*\(")
    return any(pat.search(p.read_text(encoding="utf-8")) for p in _files())


def _callers(name: str, bodies: dict[str, tuple[str, str]]) -> list[str]:
    pat = re.compile(r"(?<![\w$.])" + re.escape(name) + r"\s*\(")
    out = []
    for other, (_f, body) in bodies.items():
        if other == name:
            continue
        if pat.search(body):
            out.append(other)
    return out


def _unguarded() -> list[str]:
    bodies = _bodies()
    bad = []
    for name, (fname, body) in sorted(bodies.items()):
        if not _destructive(body) or _ASKS.search(body):
            continue
        callers = _callers(name, bodies)
        # Прикрыть может только звонящий — и только если он один такой на всех
        # и сам спрашивает. Кнопка в разметке звонящим не считается.
        covered = (
            callers
            and not _wired_to_a_tap(name)
            and all(_ASKS.search(bodies[c][1]) for c in callers)
        )
        if not covered:
            bad.append(f"{fname}:{name}")
    return bad


def test_the_scan_sees_the_deletes_at_all():
    """Пустой разбор прошёл бы молча и означал бы ровно ничего."""
    bodies = _bodies()
    found = [n for n, (_f, b) in bodies.items() if _destructive(b)]
    where = {bodies[n][0] for n in found}
    assert len(found) >= 50, f"разрушающих обработчиков найдено всего {len(found)}"
    assert len(where) >= 10, f"обработчики видны только в {len(where)} файлах"
    for must in ("deleteAccount", "deleteCrmClient", "deleteWorkflow"):
        assert must in found, f"{must} перестал опознаваться как удаление"


def test_every_delete_asks_before_it_deletes():
    bad = _unguarded()
    assert not bad, (
        "удаление без подтверждения — промах пальцем сотрёт запись без "
        "возврата: " + ", ".join(bad)
    )


def test_the_check_can_actually_fail():
    """Приговор проверяется в обе стороны, иначе он ничей."""
    assert _destructive("await api('/api/miniapp/x/1',{method:'DELETE'})")
    assert _destructive("await api('/api/miniapp/mesh/clear',{method:'POST'})")
    assert not _destructive("await api('/api/miniapp/list',{method:'POST'})")
    assert _ASKS.search("if (!await confirmDelete('Удалить', el)) return;")
    assert _ASKS.search("if (!await askConfirm('Удалить?')) return;")
    assert not _ASKS.search("toast('Удалено')")


def test_a_delete_hanging_on_a_tap_is_not_excused_by_its_caller():
    """Поблажка на звонящего не должна прикрывать кнопку в разметке.

    `deleteAccount` висит прямо на кнопке «🗑 Удалить аккаунт»: если однажды
    подтверждение из неё уберут, ни один звонящий её не прикроет, и проверка
    обязана это сказать.
    """
    assert _wired_to_a_tap("deleteAccount"), (
        "кнопка удаления аккаунта больше не опознаётся как нажатие в разметке "
        "— поблажка на звонящего станет дырой во всей проверке")
    assert not _wired_to_a_tap("doDeleteAr"), (
        "doDeleteAr оказался на нажатии напрямую: подтверждение в deleteAr "
        "его больше не прикрывает")
